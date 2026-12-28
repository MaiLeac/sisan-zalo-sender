"""Local SQLite is authoritative. A Drive copy is a checkpoint, never a second runner."""
import json
from pathlib import Path
import secrets
import sqlite3
import time

from feed import fingerprint, plan, require, routes
from settings import DATA, HOME, TARGETS
from transaction import complete

DUMP = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
NEXT = {
    "PENDING": "UPLOAD_STARTED",
    "UPLOAD_STARTED": "ALBUM_PASS",
    "ALBUM_PASS": "DRAFT_STARTED",
    "DRAFT_STARTED": "CAPTION_STARTED",
    "CAPTION_STARTED": "PASS",
}


def key(group, r):
    return fingerprint([group, r["key"]])


def history(root=HOME):
    path = Path(root) / "legacy-keys.json"
    if path.is_file():
        return set(json.loads(path.read_text("utf-8-sig")))
    return set()


def db(directory=DATA):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    con = sqlite3.connect(directory / "queue.sqlite", timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("pragma synchronous=FULL")
    con.executescript(
        """
    create table if not exists jobs(id text primary key, mode text, state text, note text default '', created real);
    create unique index if not exists one_active on jobs((1)) where state not in ('DONE','STOPPED');
    create table if not exists tasks(id integer primary key, job text, dedupe text, phase text, data text);
    drop index if exists once_only;
    create unique index if not exists once_per_job on tasks(job, dedupe) where phase!='CANCELLED';
    create table if not exists events(id integer primary key, task integer, stamp real, phase text, data text);
    create table if not exists outbox(id integer primary key, body text);
    create table if not exists meta(k text primary key,v text);
    """
    )
    return con


def current(c):
    return c.execute("select * from jobs order by rowid desc limit 1").fetchone()


def tested(c):
    return any(
        complete(json.loads(t[0]))
        for t in c.execute(
            "select data from tasks join jobs on jobs.id=tasks.job where mode='TEST' and phase='PASS'"
        )
        if json.loads(t[0])["group"] == "Test"
    )


def prepare(c, rooms, mode, legacy, mapping=None, resend=False):
    require(mode in ("TEST", "LIVE"), "MODE")
    require(mode == "TEST" or tested(c), "TEST_REQUIRED")
    old = current(c)
    require(not old or old["state"] in ("DONE", "STOPPED"), "ACTIVE_JOB")
    if resend:
        # Never re-enqueue tasks stuck in an unverified in-flight phase.
        used = {
            r[0]
            for r in c.execute(
                "select dedupe from tasks where phase in ('UPLOAD_STARTED','ALBUM_PASS','DRAFT_STARTED','CAPTION_STARTED')"
            )
        }
    else:
        used = legacy | {r[0] for r in c.execute("select dedupe from tasks where phase!='CANCELLED'")}
    if mode == "TEST":
        candidates = (("Test", r) for r in rooms.values())
    else:
        candidates = plan(rooms, mapping or routes())
    todo = []
    for group, r in candidates:
        require(group in TARGETS, "UNBOUND_ROUTE")
        k = key(group, r)
        if k in used:
            continue
        used.add(k)
        tx = dict(**r, group=group, source=fingerprint(r))
        if resend:
            tx["resend"] = True
        todo.append((k, tx))
        if mode == "TEST":
            break
    require(todo, "NO_NEW_ROOMS")
    job = mode + "-" + secrets.token_hex(4)
    c.execute("insert into jobs(id,mode,state,created) values(?,?,'PREPARED',?)", (job, mode, time.time()))
    for k, tx in todo:
        task = c.execute(
            "insert into tasks(job,dedupe,phase,data) values(?,?,'PENDING',?)",
            (job, k, DUMP(tx)),
        ).lastrowid
        c.execute("insert into events(task,stamp,phase,data) values(?,?,'PENDING',?)", (task, time.time(), DUMP(tx)))
    return job


def report(c, detail=False):
    j = current(c)
    if not j:
        return "Chưa có đợt gửi."
    rows = c.execute("select * from tasks where job=? order by id", (j["id"],)).fetchall()
    done = sum(r["phase"] == "PASS" for r in rows)
    lines = [f"{j['id']} · {j['state']} · {done}/{len(rows)} {j['note']}"]
    groups = {}
    for row in rows:
        tx = json.loads(row["data"])
        counts = groups.setdefault(tx["group"], [0, 0])
        counts[0] += row["phase"] == "PASS"
        counts[1] += 1
        if detail or j["mode"] == "TEST":
            lines.append(f"{tx['group']} · {tx['address']} · P{tx['room']} · {len(tx['ids'])} ảnh · {row['phase']}")
            if row["phase"] == "PASS":
                lines.append(f"{tx['album']['id']} → {tx['receipt']['id']}")
    if not detail:
        lines.extend(f"{g} {a}/{b}" for g, (a, b) in groups.items())
    if j["state"] == "PREPARED":
        lines.append("/confirm " + j["id"])
    return "\n".join(lines)


def control(c, command):
    j = current(c)
    require(j is not None, "NO_JOB")
    state = j["state"]
    if command == "/confirm " + j["id"]:
        require(state == "PREPARED", "NOT_PREPARED")
        require(j["mode"] == "TEST" or tested(c), "TEST_REQUIRED")
        new = "RUNNING"
    elif command == "/pause" and state == "RUNNING":
        new = "PAUSED"
    elif command == "/stop" and state in {"PREPARED", "PAUSED", "RUNNING", "BLOCKED"}:
        new = "STOPPED"
        c.execute("update tasks set phase='CANCELLED' where job=? and phase='PENDING'", (j["id"],))
    elif command == "/resume" and state in {"PAUSED", "BLOCKED"}:
        new = "RUNNING"
    else:
        raise ValueError("INVALID_COMMAND_OR_STATE")
    c.execute("update jobs set state=?,note='' where id=?", (new, j["id"]))


def advance(c, task, phase, tx):
    with c:
        c.execute("begin immediate")
        row = c.execute("select phase,job,dedupe from tasks where id=?", (task,)).fetchone()
        require(row and NEXT.get(row["phase"]) == phase and row["dedupe"] == key(tx["group"], tx), "BAD_TRANSITION")
        j = current(c)
        if phase in ("UPLOAD_STARTED", "DRAFT_STARTED", "CAPTION_STARTED"):
            require(j["id"] == row["job"] and j["state"] == "RUNNING", "CONTROL_HOLD")
        if phase == "PASS":
            require(complete(tx), "MISSING_EVIDENCE")
        data = DUMP(tx)
        c.execute("update tasks set phase=?,data=? where id=?", (phase, data, task))
        c.execute("insert into events(task,stamp,phase,data) values(?,?,?,?)", (task, time.time(), phase, data))
