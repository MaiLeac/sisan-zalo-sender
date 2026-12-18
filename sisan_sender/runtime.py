"""Supervise two independent loops. Keep browser and desktop data off the bot channel."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread
import time

from ledger import DATA, db
from settings import require_sender
from worker import exclusive, reason

BASE = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"


def mirror():
    target = os.environ.get("SISAN_CHECKPOINT_DIR")
    if not target:
        return
    folder = Path(target)
    c = db()
    previous = None
    while True:
        try:
            current = (
                c.execute("select max(id) from events").fetchone()[0],
                tuple(c.execute("select id,state,note from jobs order by rowid desc limit 1").fetchone() or ()),
            )
            if current != previous:
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                temp = DATA / "snapshot.tmp"
                dest = sqlite3.connect(temp)
                try:
                    c.backup(dest)
                    if dest.execute("pragma integrity_check").fetchone()[0] != "ok":
                        raise ValueError("BACKUP_FAILED")
                finally:
                    dest.close()
                data = temp.read_bytes()
                remote = folder / "checkpoint.part"
                remote.write_bytes(data)
                remote.replace(folder / "checkpoint.sqlite")
                if (folder / "checkpoint.sqlite").read_bytes() != data:
                    raise ValueError("DRIVE_MISMATCH")
                previous = current
                (DATA / "mirror.status").write_text(str(int(time.time())))
        except Exception as exc:
            (DATA / "mirror.status").write_text(reason(exc))
        time.sleep(5)


def supervise():
    Thread(target=mirror, daemon=True).start()
    children = {}
    apps = {"worker": ["worker.py", "serve"], "listener": ["listener.py"]}
    stop = DATA / "stop.flag"
    stop.unlink(missing_ok=True)
    while True:
        stopping = stop.exists()
        for name, command in apps.items():
            proc = children.get(name)
            if proc is not None and proc.poll() is None:
                continue
            if not stopping:
                children[name] = subprocess.Popen(
                    [sys.executable, "-X", "utf8", "-B", *command],
                    cwd=BASE,
                    creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0,
                )
        if stopping and all(p.poll() is not None for p in children.values()):
            return
        (DATA / "runtime.json").write_text(
            json.dumps(
                dict(
                    supervisor=os.getpid(),
                    at=int(time.time()),
                    processes={k: v.pid for k, v in children.items()},
                )
            )
        )
        time.sleep(5)


if __name__ == "__main__":
    require_sender()
    with exclusive("supervisor"):
        supervise()
