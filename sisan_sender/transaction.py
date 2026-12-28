"""One native chooser action, one Enter. Interrupted writes become read-only."""
import json
from pathlib import Path
from time import monotonic, sleep, time
from feed import fingerprint, require
from settings import TARGETS

STATE = r"""(cap=>{
const e=document.querySelector('#richInput'), norm=s=>s.replace(/\r/g,'').replace(/👇\n\n\n📍/g,'👇\n\n📍').trim();
const rows=[...document.querySelectorAll('.chat-item.me')].map(x=>{
 const id=x.querySelector('[id^=bb_msg_id_]')?.id||'';
 return {id, q:[...x.querySelectorAll('[data-qid]')].map(y=>y.dataset.qid),
 album:!!x.querySelector('.card--group-photo,[data-id*=GrpPhoto],#album-container'),
 loading:x.querySelectorAll('[class*=loader],[class*=progress],[class*=sending]').length,
 status:(x.innerText.match(/Đã gửi|Đã nhận/)||[])[0]||'',
 caption:[...x.querySelectorAll('div,span,p')].some(y=>norm(y.innerText||'')===cap)}});
const fallback=[...document.querySelectorAll('[role=dialog],.modal,[class*=modal],[class*=dialog]')]
 .some(x=>x.getClientRects().length && /Gửi dưới dạng file|lỗi xảy ra trong quá trình xử lý ảnh|send as (a )?file/i.test(x.innerText||''));
return {fallback,visible:document.visibilityState==='visible'&&location.origin==='https://chat.zalo.me'
 &&!!e?.getClientRects().length ,editable:e?.isContentEditable,
online:navigator.onLine,group:e?.dataset.trailer?.normalize('NFC'),active:e===document.activeElement,
draft:norm(e?.innerText||''),raw:norm(e?.getAttribute('alt')||''),preview:[...document.querySelectorAll('.chat-input-container [class*=preview], [class*=thumb-preview]:not(.content-message-thumb-preview)')].some(x=>!x.closest('.chat-group-topic__item,.chat-item')&&x.getClientRects().length),
rows}})"""
SENT = {"Đã gửi", "Đã nhận"}


def snapshot(page, tx):
    s = page.js(STATE + "(" + json.dumps(tx["caption"]) + ")")
    require(not s.get("fallback"), "ZALO_IMAGE_ERROR")
    require(s["visible"], "TAB_OR_EDITOR_HIDDEN")
    require(s["group"] == tx["group"], "GROUP_CHANGED")
    require(not s["preview"], "DRAFT_MEDIA_PRESENT")
    require(s["online"], "OFFLINE")
    ids = [x["id"] for x in s["rows"] if x["id"]]
    gids = {i.split("_")[-1] for i in ids if "_g" in i}
    if gids:
        require(len(gids) == 1 and gids.issubset(TARGETS[tx["group"]]), "GROUP_ID_UNVERIFIED")
        (gid,) = gids
    else:
        gid = getattr(page, "gid", None)
        require(gid in TARGETS[tx["group"]], "GROUP_ID_UNVERIFIED")
    require(tx.get("gid", gid) == gid, "GROUP_SWITCH")
    return s, gid


def baseline(s):
    rows = s["rows"]
    require(not s["draft"], "UNSAFE_BASELINE")
    if not rows:
        return dict(last="", ids=[], q=[])
    require(rows[-1]["id"] and not rows[-1]["loading"], "UNSAFE_BASELINE")
    return dict(
        last=rows[-1]["id"],
        ids=[r["id"] for r in rows if r["id"]],
        q=[q for r in rows for q in r["q"]],
    )


def proof(s, tx, after=False):
    before, rows = tx["before"], s["rows"]
    if before["last"] == "":
        fresh = rows
    else:
        indices = [i for i, r in enumerate(rows) if r["id"] == before["last"]]
        if len(indices) != 1:
            return
        fresh = rows[indices[0] + 1 :]
    require(len(fresh) <= 1 + int(after), "OTHER_OUTGOING")
    if len(fresh) != 1 + int(after):
        return
    a = fresh[0]
    q = a["q"]
    if not (
        a["id"].endswith("_" + tx["gid"])
        and a["album"]
        and not a["loading"]
        and len(q) == len(tx["ids"])
        and a["id"] not in before["ids"]
        and len(set(q)) == len(q)
        and all(q)
        and not set(q).intersection(before["q"])
    ):
        return
    if tx.get("album"):
        require(tx["album"]["id"] == a["id"] and tx["album"]["q"] == q, "ALBUM_CHANGED")
    if not after:
        if a["status"] in SENT:
            return dict(id=a["id"], q=q, status=a["status"], loading=0, verified=time())
        return
    c = fresh[1]
    if (
        c["caption"]
        and c["id"]
        and c["id"] != a["id"]
        and c["id"] not in before["ids"]
        and c["status"] in SENT
        and not c["loading"]
        and not s["draft"]
    ):
        return dict(id=c["id"], status=c["status"], after=a["id"], verified=time(), hash=fingerprint(tx["caption"]))


def wait_proof(page, tx, after=False, seconds=90):
    end = monotonic() + seconds
    prev = None
    while monotonic() < end:
        try:
            s, _ = snapshot(page, tx)
        except ValueError as exc:
            if str(exc) != "TAB_OR_EDITOR_HIDDEN":
                raise
            # Wait only for a read, never click or type while hidden.
            prev = None
            sleep(0.5)
            continue
        result = proof(s, tx, after)
        if result and prev and prev["id"] == result["id"] and prev.get("q") == result.get("q"):
            return result
        prev = result
        sleep(0.4)
    raise ValueError("CAPTION_UNCERTAIN" if after else "ALBUM_UNCERTAIN")


def focus(page, tx):
    for event in ("mousePressed", "mouseReleased"):
        pos = page.js(
            """(()=>{const e=document.querySelector('#richInput'),r=e.getBoundingClientRect();
        const x=r.x+r.width/2,y=r.y+r.height/2;return {x,y,hit:e.contains(document.elementFromPoint(x,y))}})()"""
        )
        require(pos["hit"] and not snapshot(page, tx)[0]["draft"], "EDITOR_OBSCURED")
        page.call("Input.dispatchMouseEvent", type=event, x=pos["x"], y=pos["y"], button="left", clickCount=1)
    for _ in range(10):
        s, _ = snapshot(page, tx)
        if s["active"] and s["editable"] and not s["draft"]:
            return
        sleep(0.15)
    raise ValueError("EDITOR_NOT_READY")


def picker(page, tx, files, checkpoint):
    focus(page, tx)
    for domain in ("Runtime", "DOM", "Page"):
        page.call(domain + ".enable")
    page.call("Page.setInterceptFileChooserDialog", enabled=True)
    try:
        before, gid = snapshot(page, tx)
        base = baseline(before)
        require(tx.get("resend") or not any(r["caption"] for r in before["rows"]), "CAPTION_ALREADY_VISIBLE")
        tx.update(before=base, gid=gid, hashes=[h for _, h in files])
        require(len(files) == len(tx["ids"]) == len(set(tx["hashes"])), "FILES_CHANGED")
        page.choosers.clear()
        require(
            page.js(
                """(()=>{const b=[...document.querySelectorAll('[data-translate-title=STR_SEND_PHOTO]')].filter(x=>x.getClientRects().length);
        if(document.hidden||document.querySelector('#richInput')?.dataset.trailer?.normalize('NFC')!=="""
                + json.dumps(tx["group"])
                + """||b.length!==1)return false;b[0].click();return true})()""",
                userGesture=True,
            ),
            "PICKER_UNAVAILABLE",
        )
        deadline = monotonic() + 6
        while not page.choosers and monotonic() < deadline:
            page.receive(deadline)
        require(len(page.choosers) == 1 and page.choosers[0].get("mode") == "selectMultiple", "NO_MULTI_PICKER")
        event = page.choosers[0]
        node = event["backendNodeId"]
        require(node and event["frameId"] == page.call("Page.getFrameTree")["frameTree"]["frame"]["id"], "PICKER_FRAME")
        require(baseline(snapshot(page, tx)[0]) == base, "BASELINE_CHANGED")
        tx["staging"] = Path(files[0][0]).parent.name
        checkpoint("UPLOAD_STARTED", tx)
        require(baseline(snapshot(page, tx)[0]) == base, "BASELINE_CHANGED")
        page.call("DOM.setFileInputFiles", files=[p for p, _ in files], backendNodeId=node)
    finally:
        page.call("Page.setInterceptFileChooserDialog", enabled=False)
    tx["album"] = wait_proof(page, tx)
    checkpoint("ALBUM_PASS", tx)


def caption(page, tx, checkpoint, retained=False):
    cap = tx["caption"]

    def guard(draft, active=True):
        s, _ = snapshot(page, tx)
        require(
            s["draft"] == draft
            and (not draft or s["raw"] == draft)
            and (not active or (s["active"] and s["editable"]))
            and proof(s, tx),
            "CAPTION_PRECONDITION",
        )

    if not retained:
        guard("", False)
        focus(page, tx)
        guard("")
        checkpoint("DRAFT_STARTED", tx)
        guard("")
        page.call("Input.insertText", text=cap)
        sleep(0.35)
    guard(cap)
    checkpoint("CAPTION_STARTED", tx)
    guard(cap)
    page.call("Input.dispatchKeyEvent", type="keyDown", key="Enter", code="Enter", windowsVirtualKeyCode=13)
    snapshot(page, tx)
    page.call("Input.dispatchKeyEvent", type="keyUp", key="Enter", code="Enter", windowsVirtualKeyCode=13)
    verify_caption(page, tx, checkpoint)


def verify_caption(page, tx, checkpoint):
    tx["receipt"] = wait_proof(page, tx, True, 30)
    require(complete(tx), "MISSING_EVIDENCE")
    checkpoint("PASS", tx)


def complete(tx):
    a, c = tx.get("album", {}), tx.get("receipt", {})
    return bool(
        a.get("id")
        and c.get("id")
        and c["id"] != a["id"]
        and c.get("after") == a["id"]
        and a.get("loading") == 0
        and a.get("status") in SENT
        and c.get("status") in SENT
        and len(set(a["q"])) == len(a["q"]) == len(tx["ids"]) == len(set(tx["hashes"])) >= 2
        and c["hash"] == fingerprint(tx["caption"])
        and tx["gid"] in TARGETS[tx["group"]]
        and a["id"].endswith("_" + tx["gid"])
        and ("_g" not in c["id"] or c["id"].endswith("_" + tx["gid"]))
    )
