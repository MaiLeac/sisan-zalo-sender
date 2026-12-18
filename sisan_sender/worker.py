"""Single sender. Never retries a write. No Telegram dependency."""
from contextlib import contextmanager
import json
import os
import sys
import time
import requests
import websockets.exceptions

import browser
import feed
import ledger
import transaction
from feed import require
from ledger import DATA, current, report
from settings import require_sender


@contextmanager
def exclusive(name):
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (DATA / (name + ".lock")).open("a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def reason(exc):
    if isinstance(exc, ValueError) and str(exc).replace("_", "").isalnum() and len(str(exc)) < 50:
        return str(exc)
    return type(exc).__name__


def notify(c):
    c.execute("insert into outbox(body) values(?)", (report(c),))


def execute(c, row):
    tx = json.loads(row["data"])
    phase = row["phase"]
    checkpoint = lambda stage, data: ledger.advance(c, row["id"], stage, data)
    if phase == "UPLOAD_STARTED":
        raise ValueError("MANUAL_REVIEW_NO_RETRY")
    if phase != "CAPTION_STARTED":
        rooms, _ = feed.fetch()
        require(tx["key"] in rooms and feed.fingerprint(rooms[tx["key"]]) == tx["source"], "SHEET_CHANGED")
    browser.ensure_window()
    page = browser.bind(tx["group"])
    try:
        if phase == "CAPTION_STARTED":
            transaction.verify_caption(page, tx, checkpoint)
            return
        if phase == "PENDING":
            s, gid = transaction.snapshot(page, tx)
            transaction.baseline(s)
            time.sleep(0.5)
            require(transaction.snapshot(page, tx)[1] == gid, "UNSTABLE_GROUP")
            with feed.photos(tx) as files:
                transaction.picker(page, tx, files, checkpoint)
        elif phase not in ("ALBUM_PASS", "DRAFT_STARTED"):
            raise ValueError("UNKNOWN_PHASE")
        transaction.caption(page, tx, checkpoint, retained=phase == "DRAFT_STARTED")
    finally:
        page.close()


def step(c):
    j = current(c)
    if not j or j["state"] != "RUNNING":
        return False
    row = c.execute("select * from tasks where job=? and phase!='PASS' order by id limit 1", (j["id"],)).fetchone()
    if not row:
        with c:
            c.execute("update jobs set state='DONE',note='' where id=? and state='RUNNING'", (j["id"],))
            notify(c)
        return False
    try:
        tx = json.loads(row["data"])
        if j["mode"] == "TEST":
            require(
                tx["group"] == "Test"
                and c.execute("select count(*) from tasks where job=?", (j["id"],)).fetchone()[0] == 1,
                "TEST_BOUNDARY",
            )
        else:
            require(j["mode"] == "LIVE" and ledger.tested(c) and tx["group"] != "Test", "TEST_REQUIRED")
        execute(c, row)
        with c:
            c.execute("update jobs set note='' where id=?", (j["id"],))
    except Exception as e:
        phase = c.execute("select phase from tasks where id=?", (row["id"],)).fetchone()[0]
        error = reason(e)
        transient = isinstance(
            e,
            (
                requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
                TimeoutError,
                ConnectionError,
                websockets.exceptions.ConnectionClosed,
            ),
        ) or error in {"OFFLINE", "CDP_NOT_LOCAL"}
        retry = transient and phase in ("PENDING", "ALBUM_PASS", "CAPTION_STARTED")
        state = "RUNNING" if retry else "BLOCKED"
        note = ("WAIT_NETWORK " if retry else "") + phase + " " + error
        with c:
            changed = c.execute(
                "update jobs set state=?,note=? where id=? and state='RUNNING' and note!=?",
                (state, note, j["id"], note),
            ).rowcount
            if changed:
                notify(c)
        if retry:
            time.sleep(15)
        return False
    return True


def test_one(c):
    require(not current(c), "EXISTING_QUEUE")
    rooms, _ = feed.fetch()
    legacy = ledger.history()
    with c:
        job = ledger.prepare(c, rooms, "TEST", legacy)
        ledger.control(c, "/confirm " + job)
    print(report(c), flush=True)
    if step(c):
        step(c)
    print(report(c, True), flush=True)
    if ledger.tested(c):
        print(c.execute("select json_extract(data,'$.album'),json_extract(data,'$.receipt') from tasks").fetchone()[:])
    return ledger.tested(c)


if __name__ == "__main__":
    if sys.argv[1:] != ["status"]:
        require_sender()
    c = ledger.db()
    if sys.argv[1:] == ["status"]:
        print(report(c, True))
    elif sys.argv[1:] == ["test-one"]:
        with exclusive("worker"):
            sys.exit(0 if test_one(c) else 1)
    elif sys.argv[1:] == ["serve"]:
        with exclusive("worker"):
            while not (DATA / "stop.flag").exists():
                time.sleep(0.25 if step(c) else 2)
    else:
        sys.exit("worker.py status | test-one | serve")
