"""One dedicated Edge/Chromium profile. Select by DOM, never by /json/list order."""
import json
import os
from pathlib import Path
import time
import requests
import psutil
from websockets.sync.client import connect
from feed import require
from settings import TARGETS, PROFILE, require_sender

PORT = 9223
PROBE = """(()=>{const visible=e=>!!e&&e.checkVisibility({checkVisibilityCSS:true})&&e.getClientRects().length>0;
const editor=document.querySelector('#richInput'), search=document.querySelector('#contact-search-input');
return {visible:location.origin==='https://chat.zalo.me' && document.visibilityState==='visible' && innerWidth>0 && innerHeight>0,
ready:visible(editor)||visible(search),group:visible(editor)?editor.dataset.trailer||'':'',
focus:document.hasFocus(),login:!!document.querySelector('iframe[src*="id.zalo.me"]')}})()"""


def profile_check():
    require_sender()
    owners = [c for c in psutil.net_connections("tcp") if c.status == "LISTEN" and c.laddr.port == PORT]
    require(len(owners) == 1 and owners[0].laddr.ip == "127.0.0.1" and owners[0].pid, "CDP_NOT_LOCAL")
    process = psutil.Process(owners[0].pid)
    profiles = [Path(x.partition("=")[2]).resolve() for x in process.cmdline() if x.startswith("--user-data-dir=")]
    require(
        process.name().lower() in {"msedge.exe", "chrome.exe", "chromium", "chrome", "chromium-browser"}
        and profiles == [PROFILE.resolve()],
        "WRONG_BROWSER_PROFILE",
    )


def select(probes, group):
    valid = [t for t in probes if t["visible"] and t["ready"]]
    exact = [t for t in valid if t["group"] == group]
    choices = exact or valid
    require(len(choices) == 1, "AMBIGUOUS_TAB" if choices else "NO_VISIBLE_ZALO")
    return choices[0]["target"]


class Page:
    def __init__(self, target):
        self.target = target
        self.ws = connect(
            f"ws://127.0.0.1:{PORT}/devtools/page/{target}",
            open_timeout=5,
            close_timeout=1,
            proxy=None,
            max_size=4 * 1024 * 1024,
        )
        self.seq = 0
        self.choosers = []
        self.gid = None

    def close(self):
        self.ws.close()

    def receive(self, deadline):
        packet = json.loads(self.ws.recv(timeout=max(0.001, deadline - time.monotonic())))
        if packet.get("method") == "Page.fileChooserOpened":
            self.choosers.append(packet["params"])
        return packet

    def call(self, method, **params):
        self.seq += 1
        self.ws.send(json.dumps(dict(id=self.seq, method=method, params=params)))
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            msg = self.receive(deadline)
            if msg.get("id") == self.seq:
                require("error" not in msg, "CDP_" + method)
                return msg["result"]
        raise TimeoutError("CDP_TIMEOUT")

    def js(self, expression, **params):
        reply = self.call("Runtime.evaluate", expression=expression, returnByValue=True, **params)
        require(not reply.get("exceptionDetails"), "DOM_EVALUATION")
        return reply["result"].get("value")

    def navigate(self, group):
        require(group in TARGETS, "UNKNOWN_GROUP")
        probe = self.js(PROBE)
        require(probe["visible"] and probe["ready"], "TAB_HIDDEN")
        if probe["group"] == group:
            if len(TARGETS[group]) == 1:
                self.gid = TARGETS[group][0]
            return
        # Only write to the search box. Never press Enter or pick a fuzzy result.
        arg = json.dumps(group)
        require(
            self.js(
                """(()=>{const s=document.querySelector('#contact-search-input');
        if(document.hidden||!s?.getClientRects().length||s.value)return false;
        s.click();s.focus();return document.activeElement===s})()"""
            ),
            "SEARCH_UNAVAILABLE",
        )
        require(
            self.js(
                """(()=>{const s=document.querySelector('#contact-search-input');
        if(document.hidden||!s||s!==document.activeElement||s.value)return false;
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(s,"""
                + arg
                + """);
        s.dispatchEvent(new Event('input',{bubbles:true}));return true})()"""
            ),
            "SEARCH_FOCUS",
        )
        expr = (
            """(click=>{if(document.hidden)return [];
          const g="""
            + arg
            + """,nodes=[...document.querySelectorAll('[id^=group-item-],.msg-item')].filter(x=>{
            const name=x.querySelector('.conv-item-title__name,.truncate')?.innerText||x.innerText.split('\\n')[0];
            return x.getClientRects().length && name?.trim().normalize('NFC')===g});
          const ids=nodes.map(x=>x.getAttribute('anim-data-id')||x.id.replace(/^group-item-/, ""));
          if(click&&nodes.length===1&&"""
            + json.dumps(TARGETS[group])
            + """.includes(ids[0])){
            (nodes[0].querySelector('.conv-item')||nodes[0]).click();return true}
          return ids})"""
        )
        last = None
        selected_gid = None
        for _ in range(32):
            time.sleep(0.25)
            ids = self.js(expr + "(false)")
            if ids == last and len(ids) == 1 and ids[0] in TARGETS[group]:
                require(self.js(expr + "(true)") is True, "GROUP_CHANGED")
                selected_gid = ids[0]
                break
            last = ids
        else:
            raise ValueError("GROUP_NOT_UNIQUE_OR_UNKNOWN")
        for _ in range(40):
            time.sleep(0.25)
            if self.js(PROBE)["group"] == group:
                self.gid = selected_gid
                return
        raise ValueError("NAVIGATION_FAILED")


def bind(group):
    profile_check()
    session = requests.Session()
    session.trust_env = False
    pages = session.get(f"http://127.0.0.1:{PORT}/json/list", timeout=4).json()
    probes, login = [], False
    for t in pages:
        if t.get("type") != "page":
            continue
        if t["url"].startswith("https://id.zalo.me/"):
            login = True
        if not t["url"].startswith("https://chat.zalo.me/"):
            continue
        page = Page(t["id"])
        try:
            probe = page.js(PROBE)
            login |= probe["login"]
            probes.append(dict(probe, target=t["id"]))
        finally:
            page.close()
    if login and not any(p["ready"] for p in probes):
        raise ValueError("ZALO_LOGIN_REQUIRED")
    page = Page(select(probes, group))
    try:
        page.navigate(group)
        return page
    except Exception:
        page.close()
        raise


def ensure_window():
    """Wake only the dedicated desktop browser. Re-probe visible DOM in bind()."""
    require_sender()
    import subprocess

    if os.name != "nt":
        return
    import win32con
    import win32gui
    import win32process

    def owners():
        return {c.pid for c in psutil.net_connections("tcp") if c.status == "LISTEN" and c.laddr.port == PORT}

    if not owners():
        PROFILE.mkdir(mode=0o700, parents=True, exist_ok=True)
        candidates = [
            Path(os.environ["ProgramFiles(x86)"]) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ["ProgramFiles(x86)"]) / "Google/Chrome/Application/chrome.exe",
        ]
        exe = next((p for p in candidates if p.is_file()), candidates[0])
        subprocess.Popen(
            [
                str(exe),
                "--user-data-dir=" + str(PROFILE),
                "--remote-debugging-port=9223",
                "--no-first-run",
                "--window-size=1120,780",
                "https://chat.zalo.me/",
            ]
        )
        for _ in range(24):
            time.sleep(0.5)
            if owners():
                break
        time.sleep(4)
    profile_check()
    pids = owners()
    handles = []

    def find(hwnd, _):
        if (
            win32process.GetWindowThreadProcessId(hwnd)[1] in pids
            and win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_1"
            and win32gui.GetWindowText(hwnd).startswith("Zalo")
        ):
            handles.append(hwnd)

    win32gui.EnumWindows(find, None)
    if len(handles) != 1:
        return
    h = handles[0]
    if win32gui.GetForegroundWindow() != h or win32gui.IsIconic(h):
        win32gui.ShowWindow(h, win32con.SW_MINIMIZE)
        time.sleep(0.4)
        win32gui.ShowWindow(h, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(h)
        except Exception:
            pass
        time.sleep(1)
