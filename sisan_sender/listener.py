"""Headless Bot API client. Only a private allowlisted chat can enqueue work."""
import json
import os
import time
import requests

from feed import fetch, require
import ledger
from settings import HOME, require_sender
from worker import exclusive, reason

HELP = "/prepare_test · /prepare · /prepare_all · /confirm MÃ · /status · /pause · /resume · /stop · /report"


def credentials():
    if os.getenv("TELEGRAM_TOKEN"):
        return os.environ["TELEGRAM_TOKEN"], str(int(os.environ["TELEGRAM_CHAT_ID"]))
    import win32crypt

    cfg = json.loads((HOME / "telegram_sender_config.json").read_text("utf-8-sig"))
    token = win32crypt.CryptUnprotectData((HOME / "telegram_bot_secret.dat").read_bytes(), None, None, None, 0)[
        1
    ].decode()
    return token, str(int(cfg["allowed_chat_id"]))


def call(token, method, **params):
    r = requests.post("https://api.telegram.org/bot" + token + "/" + method, json=params, timeout=(7, 30))
    r.raise_for_status()
    result = r.json()
    require(result["ok"], "BOT_ERROR")
    return result["result"]


def process(c, update, chat, legacy):
    uid = int(update["update_id"])
    m = update.get("message", {})
    allowed = (
        m.get("chat", {}).get("type") == "private"
        and str(m["chat"]["id"]) == chat
        and str(m.get("from", {}).get("id")) == chat
        and not m.get("forward_origin")
    )
    command = m.get("text", "").strip() if allowed else ""
    rooms = None
    if command in ("/prepare_test", "/prepare", "/prepare_all"):
        try:
            rooms, _ = fetch()
        except Exception:
            command = "/feed_unavailable"
    with c:
        c.execute("begin immediate")
        if uid < offset(c):
            return
        if command:
            c.execute("savepoint cmd")
            try:
                if rooms is not None:
                    ledger.prepare(
                        c,
                        rooms,
                        "TEST" if command == "/prepare_test" else "LIVE",
                        legacy,
                        resend=command == "/prepare_all",
                    )
                elif command == "/feed_unavailable":
                    raise ValueError("SHEETS_UNAVAILABLE")
                elif command not in ("/start", "/status", "/progress", "/report"):
                    ledger.control(c, command)
                answer = HELP if command == "/start" else ledger.report(c, command == "/report")
            except (ValueError, ledger.sqlite3.IntegrityError) as exc:
                c.execute("rollback to cmd")
                answer = reason(exc) + "\n" + HELP
            for i in range(0, len(answer), 3000):
                c.execute("insert into outbox(body) values(?)", (answer[i : i + 3000],))
        c.execute("insert or replace into meta values('offset',?)", (str(uid + 1),))


def offset(c):
    row = c.execute("select v from meta where k='offset'").fetchone()
    return int(row[0]) if row else 0


def run():
    c = ledger.db()
    legacy = ledger.history()
    with c:
        c.execute("insert or ignore into meta values('start',?)", (str(int(time.time())),))
    start = int(c.execute("select v from meta where k='start'").fetchone()[0])
    delay = 2
    while not (ledger.DATA / "stop.flag").exists():
        try:
            token, chat = credentials()
            require(int(chat) > 0, "PRIVATE_CHAT_REQUIRED")
            for row in c.execute("select * from outbox order by id limit 4").fetchall():
                call(token, "sendMessage", chat_id=chat, text=row["body"])
                with c:
                    c.execute("delete from outbox where id=?", (row["id"],))
            updates = call(token, "getUpdates", offset=offset(c), timeout=12, allowed_updates=["message"])
            for u in updates:
                if u.get("message", {}).get("date", 0) < start:
                    u = {"update_id": u["update_id"]}
                process(c, u, chat, legacy)
            with c:
                c.execute("insert or replace into meta values('listener',?)", (str(int(time.time())),))
            delay = 2
        except Exception as exc:
            with c:
                c.execute("insert or replace into meta values('listener',?)", (reason(exc),))
            time.sleep(delay)
            delay = min(delay * 2, 60)


if __name__ == "__main__":
    require_sender()
    with exclusive("listener"):
        run()
