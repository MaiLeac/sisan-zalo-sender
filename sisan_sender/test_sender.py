import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import browser
import feed
import ledger
import settings
import transaction
import worker

ROOM = dict(key="only", room="101", address="test", ids=["a" * 16, "b" * 16], caption="canonical", price=4200000, district="Example")
GID = "g10001"
VALID_OPTIONS = {
    "sheet_id": "A" * 24,
    "targets": {"Test": [GID], "Example CTV": ["g10002"], "Example District": ["g10003"]},
    "routes": [
        {"label": "CTV", "group": "Example CTV"},
        {"district": "Example", "group": "Example District"},
    ],
}
A = dict(id="album_" + GID, q=["q1", "q2"], loading=0, status="Đã gửi", album=True)
C = dict(id="text_" + GID, caption=True, q=[], album=False, loading=0, status="Đã nhận")
TX = dict(**ROOM, before=dict(ids=["old"], q=["prior"], last="old"), group="Test", gid=GID, hashes=["1", "2"])


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tpatch = patch.dict(settings.TARGETS, VALID_OPTIONS["targets"], clear=True)
        tpatch.start()
        self.addCleanup(tpatch.stop)
        opatch = patch.dict(settings.OPTIONS, VALID_OPTIONS, clear=True)
        opatch.start()
        self.addCleanup(opatch.stop)
        self.c = ledger.db(Path(self.tmp.name))
        self.addCleanup(self.c.close)
        with self.c:
            self.job = ledger.prepare(self.c, {"only": ROOM}, "TEST", set())
            ledger.control(self.c, "/confirm " + self.job)

    def test_private_control(self):
        import listener

        u = {"update_id": 51, "message": {"text": "/pause", "from": {"id": 22}, "chat": {"id": 22, "type": "private"}}}
        listener.process(self.c, u, "44", set())
        self.assertEqual(ledger.current(self.c)["state"], "RUNNING")
        u["update_id"] = 52
        listener.process(self.c, u, "22", set())
        self.assertEqual(ledger.current(self.c)["state"], "PAUSED")
        u["message"]["text"] = "/resume"
        listener.process(self.c, u, "22", set())
        self.assertEqual(ledger.current(self.c)["state"], "PAUSED")
        self.assertEqual(listener.offset(self.c), 53)

    def test_changed_price(self):
        with patch("feed.fetch", return_value=({"only": dict(ROOM, price=99)}, {})), patch("browser.bind") as bind:
            worker.step(self.c)
            bind.assert_not_called()
            self.assertIn("SHEET_CHANGED", ledger.current(self.c)["note"])

    def test_binding(self):
        valid = dict(visible=True, ready=True, group="Test", target="good")
        hidden = dict(valid, visible=False, target="bad")
        other = dict(valid, group="Else", target="other")
        for order in ([hidden, valid, other], [other, valid, hidden], [valid, other]):
            self.assertEqual(browser.select(order, "Test"), "good")
        for order in ([valid, dict(valid, target="duplicate")], [hidden], []):
            with self.assertRaises(ValueError):
                browser.select(order, "Test")

    def test_gate(self):
        with self.assertRaises(ValueError):
            ledger.prepare(self.c, {}, "LIVE", set())
        with self.assertRaises(ValueError):
            ledger.advance(self.c, 1, "PASS", TX)
        with self.assertRaises(ValueError):
            ledger.control(self.c, "/confirm wrong")

    def test_restart(self):
        ledger.advance(self.c, 1, "UPLOAD_STARTED", TX)
        c = ledger.db(Path(self.tmp.name))
        with patch("transaction.picker") as upload:
            worker.step(c)
            self.assertEqual(ledger.current(c)["state"], "BLOCKED")
            with c:
                ledger.control(c, "/resume")
            worker.step(c)
            upload.assert_not_called()
        with c:
            ledger.control(c, "/stop")
        with self.assertRaises(ValueError):
            ledger.prepare(c, {"only": ROOM}, "TEST", set())
        c.close()

    def test_pause(self):
        with self.c:
            ledger.control(self.c, "/pause")
        self.assertFalse(worker.step(self.c))
        with self.assertRaises(ValueError):
            ledger.advance(self.c, 1, "UPLOAD_STARTED", TX)

    def test_network(self):
        with patch("feed.fetch", side_effect=ConnectionError()), patch("worker.time.sleep"):
            worker.step(self.c)
            self.assertEqual(ledger.current(self.c)["state"], "RUNNING")
            self.assertEqual(self.c.execute("select phase from tasks").fetchone()[0], "PENDING")

    def test_bad_album(self):
        for x in [
            dict(q=["q", "q"]),
            dict(q=["prior", "other"]),
            dict(loading=1),
            dict(status=""),
            dict(q=["1"]),
            dict(album=False),
        ]:
            self.assertFalse(transaction.proof(dict(rows=[dict(id="old"), dict(A, **x)]), TX))
        self.assertFalse(transaction.proof(dict(rows=[A]), TX))
        with self.assertRaises(ValueError):
            transaction.proof(dict(rows=[dict(id="old"), A, A]), TX)

    def test_evidence(self):
        s = dict(rows=[dict(id="old"), A], draft="")
        tx = TX.copy()
        ledger.advance(self.c, 1, "UPLOAD_STARTED", tx)
        tx["album"] = transaction.proof(s, tx)
        for phase in ("ALBUM_PASS", "DRAFT_STARTED", "CAPTION_STARTED"):
            ledger.advance(self.c, 1, phase, tx)
        self.assertFalse(transaction.proof(s, tx, True))
        self.assertFalse(transaction.proof(dict(rows=[s["rows"][0], C, A], draft=""), tx, True))
        s["rows"].append(C)
        tx["receipt"] = transaction.proof(s, tx, True)
        ledger.advance(self.c, 1, "PASS", tx)
        worker.step(self.c)
        self.assertTrue(ledger.tested(self.c))
        with self.assertRaises(ValueError):
            ledger.prepare(self.c, {"only": ROOM}, "TEST", set())

    def test_settings_validation_and_env_guard(self):
        root = Path(__file__).resolve().parent.parent
        example = json.loads((root / "config.example.json").read_text("utf-8"))
        with self.assertRaisesRegex(ValueError, "CHECK_SHEET_ID"):
            settings.validate(example)

        settings.validate(VALID_OPTIONS)

        bad_gid = json.loads(json.dumps(VALID_OPTIONS))
        bad_gid["targets"]["Test"] = ["invalid"]
        with self.assertRaisesRegex(ValueError, "CHECK_GROUP_ID"):
            settings.validate(bad_gid)

        dup_gid = json.loads(json.dumps(VALID_OPTIONS))
        dup_gid["targets"]["Example CTV"] = [GID]
        with self.assertRaisesRegex(ValueError, "CHECK_GROUP_ID"):
            settings.validate(dup_gid)

        ambiguous = json.loads(json.dumps(VALID_OPTIONS))
        ambiguous["routes"][0]["district"] = "Example"
        with self.assertRaisesRegex(ValueError, "AMBIGUOUS_ROUTE"):
            settings.validate(ambiguous)

        with patch.dict(os.environ, {"CODESPACES": "true"}, clear=False):
            with self.assertRaisesRegex(ValueError, "DEVELOPMENT_ONLY"):
                settings.require_sender()
        with patch.dict(os.environ, {"CI": "true"}, clear=False):
            with self.assertRaisesRegex(ValueError, "DEVELOPMENT_ONLY"):
                settings.require_sender()

    def test_zalo_image_error_and_hidden_wait(self):
        class FakePage:
            def __init__(self, states):
                self.states = list(states)

            def js(self, _expr):
                return self.states.pop(0)

        base_state = dict(
            fallback=False,
            visible=True,
            editable=True,
            online=True,
            group="Test",
            active=True,
            draft="",
            raw="",
            preview=False,
            rows=[dict(id="old_" + GID, q=["prior"], album=False, loading=0, status="Đã gửi", caption=False), A],
        )
        tx = dict(TX, before=dict(ids=["old_" + GID], q=["prior"], last="old_" + GID))

        err_page = FakePage([dict(base_state, fallback=True)])
        with self.assertRaisesRegex(ValueError, "ZALO_IMAGE_ERROR"):
            transaction.wait_proof(err_page, tx, seconds=5)

        hidden_then_ok = FakePage([dict(base_state, visible=False), base_state, base_state])
        with patch("transaction.sleep"):
            got = transaction.wait_proof(hidden_then_ok, tx, seconds=5)
        self.assertEqual(got["id"], A["id"])

    def test_staging_retention(self):
        def fake_download(pair, directory):
            idx, fid = pair
            p = directory / f"{idx:03d}.jpg"
            p.write_bytes(f"img-{fid}".encode())
            return str(p), f"hash-{fid}"

        with patch.object(feed, "DATA", Path(self.tmp.name)), patch.object(feed, "download", side_effect=fake_download):
            # Interrupted after UPLOAD_STARTED -> staging directory must be retained
            room_interrupted = dict(ROOM)
            staged_dir = None
            with self.assertRaises(RuntimeError):
                with feed.photos(room_interrupted) as files:
                    staged_dir = Path(files[0][0]).parent
                    room_interrupted["staging"] = staged_dir.name
                    raise RuntimeError("interrupted")
            self.assertIsNotNone(staged_dir)
            self.assertTrue(staged_dir.exists())

            # Completed with album proof -> staging directory must be cleaned up
            room_done = dict(ROOM)
            cleaned_dir = None
            with feed.photos(room_done) as files:
                cleaned_dir = Path(files[0][0]).parent
                room_done["staging"] = cleaned_dir.name
                room_done["album"] = {"id": A["id"]}
            self.assertFalse(cleaned_dir.exists())

    def test_duplicate_photo_dedup(self):
        def fake_download_dup(pair, directory):
            idx, _fid = pair
            p = directory / f"{idx:03d}.jpg"
            p.write_bytes(b"same-image" if idx in (1, 3) else b"other-image")
            return str(p), "same-hash" if idx in (1, 3) else "other-hash"

        room_dup = dict(ROOM, ids=["a" * 16, "b" * 16, "c" * 16])
        with patch.object(feed, "DATA", Path(self.tmp.name)), patch.object(feed, "download", side_effect=fake_download_dup):
            with feed.photos(room_dup) as files:
                self.assertEqual(len(files), 2)
                self.assertEqual(len(room_dup["ids"]), 2)

        def fake_download_all_same(pair, directory):
            idx, _fid = pair
            p = directory / f"{idx:03d}.jpg"
            p.write_bytes(b"identical")
            return str(p), "identical-hash"

        room_all_same = dict(ROOM, ids=["a" * 16, "b" * 16])
        with patch.object(feed, "DATA", Path(self.tmp.name)), patch.object(feed, "download", side_effect=fake_download_all_same):
            with self.assertRaisesRegex(ValueError, "DUPLICATE_PHOTO"):
                with feed.photos(room_all_same):
                    pass

    def test_empty_chat_baseline_and_gid_fallback(self):
        class FakePage:
            def __init__(self, gid, state):
                self.gid = gid
                self.state = state

            def js(self, _expr):
                return self.state

        empty_state = dict(
            fallback=False,
            visible=True,
            editable=True,
            online=True,
            group="Test",
            active=True,
            draft="",
            raw="",
            preview=False,
            rows=[],
        )
        tx_empty = dict(TX, before=dict(ids=[], q=[], last=""))
        _, got_gid = transaction.snapshot(FakePage(GID, empty_state), tx_empty)
        self.assertEqual(got_gid, GID)
        self.assertEqual(transaction.baseline(empty_state), dict(last="", ids=[], q=[]))
        self.assertEqual(transaction.proof(dict(rows=[A], draft=""), tx_empty)["id"], A["id"])
        self.assertEqual(transaction.proof(dict(rows=[A, C], draft=""), tx_empty, True)["id"], C["id"])

        with self.assertRaisesRegex(ValueError, "GROUP_ID_UNVERIFIED"):
            transaction.snapshot(FakePage("g99999", empty_state), tx_empty)

    def test_drive_temporary_html_is_retried_not_blocked(self):
        class FakeResp:
            def __init__(self, status_code, ct):
                self.status_code = status_code
                self.headers = {"Content-Type": ct}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                pass

        with patch("feed.requests.get", return_value=FakeResp(200, "text/html; charset=utf-8")):
            with self.assertRaises(feed.requests.exceptions.ConnectionError):
                feed.download((1, "A" * 20), Path(self.tmp.name))

        with patch("feed.requests.get", return_value=FakeResp(429, "text/plain")):
            with self.assertRaises(feed.requests.exceptions.ConnectionError):
                feed.download((1, "A" * 20), Path(self.tmp.name))

        with patch("feed.requests.get", return_value=FakeResp(200, "application/pdf")):
            with self.assertRaisesRegex(ValueError, "NOT_IMAGE"):
                feed.download((1, "A" * 20), Path(self.tmp.name))

    def test_feed_parse_and_plan(self):
        header = "QUẬN,ĐỊA CHỈ,PHÒNG,GIÁ THUÊ,ĐẶC ĐIỂM PHÒNG,PHÍ DỊCH VỤ,Tình Trạng,Media Folder ID,Media Status,Media Image IDs\n"
        ok_row = (
            f"Example,123 Demo St,201,3.500.000,Full đồ,Điện 4k,Trống,{'F'*20},Đã link,"
            f"\"{'I'*20},{'J'*20}\"\n"
        )
        rented_row = f"Example,123 Demo St,202,3.500.000,Full đồ,Điện 4k,Đã thuê,{'F'*20},Đã link,\"{'K'*20},{'L'*20}\"\n"
        rooms, excluded = feed.parse(header + ok_row + rented_row)
        self.assertEqual(len(rooms), 1)
        self.assertEqual(excluded["not_vacant"], 1)
        planned = list(feed.plan(rooms, VALID_OPTIONS["routes"]))
        self.assertEqual([g for g, _ in planned], ["Example CTV", "Example District"])

        with self.assertRaisesRegex(ValueError, "FEED_SCHEMA"):
            feed.parse("BAD,HEADER\n1,2\n")

    def test_repo_hygiene(self):
        root = Path(__file__).resolve().parent.parent
        secret_patterns = [
            re.compile(r"\b\d{8,11}:[A-Za-z0-9_-]{30,}\b"),  # Telegram bot token
            re.compile(r"spreadsheets/d/[A-Za-z0-9_-]{20,}"),  # Real sheet ID in URL
            re.compile(r"\bg\d{12,}\b"),  # Real Zalo group ID
        ]
        for path in root.rglob("*"):
            if not path.is_file() or ".git" in path.parts or "__pycache__" in path.parts:
                continue
            text = path.read_text("utf-8", errors="ignore")
            for pattern in secret_patterns:
                self.assertIsNone(pattern.search(text), f"Sensitive pattern {pattern.pattern} found in {path}")


if __name__ == "__main__":
    unittest.main()
