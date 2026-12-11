"""One-click Muse login: a fresh browser window per account, cookies captured over CDP, sent to muse2api.

muse.ai keeps its session in httpOnly cookies (hatch_sess, __Host-hatch_*), which page JavaScript cannot
read, so the Studio opens Chrome/Edge with its own empty profile and a DevTools port, optionally types the
email into the login form, and polls `Storage.getCookies` until the session cookie appears. The person only
does the part a machine must not: the emailed code or the Google/Facebook consent. Nothing is typed into
a password box and no password is stored; the profile folder is deleted afterwards.

Several windows can run at once (one per email), each on its own port and profile.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

SITE = "https://muse.ai/"
SESSION = "hatch_sess"
WAIT_SECONDS = 600          # the person has 10 minutes to finish logging in
SETTLE_SECONDS = 3.0        # after hatch_sess appears, let the other session cookies land too
BROWSERS = (
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
)
# types the email into muse.ai's login form when one is on screen (React needs the native setter + input event)
FILL_EMAIL_JS = """(function(email){
  var el = document.querySelector('input[type=email], input[name=email], input[autocomplete=email]');
  if (!el || el.value) return !!el;
  var set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  set.call(el, email); el.dispatchEvent(new Event('input', {bubbles: true})); el.focus();
  return true;
})(%s)"""


# muse.ai answers {"status": "assigned"} once the account is really in (the check muse4ai's login window uses)
SESSION_JS = """fetch('/api/session', {credentials: 'include', headers: {'x-app-id': 'hatch-web'}})
  .then(function(r){ return r.ok ? r.json().then(function(b){ return b.status || 'ok'; }) : 'http-' + r.status; })
  .catch(function(){ return ''; })"""


def find_browser() -> str | None:
    for raw in BROWSERS:
        path = os.path.expandvars(raw)
        if os.path.isfile(path):
            return path
    return shutil.which("chrome") or shutil.which("msedge") or shutil.which("google-chrome") or shutil.which("chromium")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CDP:
    """The smallest DevTools websocket client: text frames, one call at a time, events skipped."""

    def __init__(self, ws_url: str, timeout: float = 15.0):
        rest = ws_url.split("://", 1)[1]
        hostport, path = rest.split("/", 1)
        host, port = hostport.rsplit(":", 1)
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise ConnectionError("DevTools closed the connection")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError("DevTools refused the websocket")
        self.buf = head.split(b"\r\n\r\n", 1)[1]
        self.next_id = 0

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("DevTools connection closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _recv(self) -> str:
        parts = b""
        while True:
            b1, b2 = self._read(2)
            size = b2 & 0x7F
            if size == 126:
                size = struct.unpack(">H", self._read(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._read(8))[0]
            parts += self._read(size)
            if b1 & 0x0F == 8:
                raise ConnectionError("DevTools closed the connection")
            if b1 & 0x80:
                return parts.decode("utf-8", "replace")

    def call(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        data = json.dumps({"id": self.next_id, "method": method, "params": params or {}}).encode()
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else
                                bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else
                                bytes([0x80 | 127]) + struct.pack(">Q", n))
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
        while True:
            msg = json.loads(self._recv())
            if msg.get("id") == self.next_id:
                if "error" in msg:
                    raise ConnectionError(str(msg["error"].get("message")))
                return msg.get("result") or {}

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def _json(port: int, path: str) -> object:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as r:
        return json.load(r)


def muse_cookies(browser: CDP) -> tuple[dict[str, str], dict[str, int]]:
    """muse.ai cookies of the whole browser (httpOnly included) -> (values, expiry timestamps)."""
    values: dict[str, str] = {}
    expires: dict[str, int] = {}
    for c in browser.call("Storage.getCookies").get("cookies", []):
        if "muse.ai" not in (c.get("domain") or "") or not c.get("name"):
            continue
        values[c["name"]] = c.get("value", "")
        if (exp := int(float(c.get("expires") or -1))) > 0:
            expires[c["name"]] = exp
    return values, expires


class Login(threading.Thread):
    """One login window. `state`: mo | cho | luu | xong | loi; `message` is shown to the person."""

    def __init__(self, login_id: str, work_dir: Path, save: Callable[[dict[str, str], dict[str, int], str], str],
                 email: str = "", label: str = "", browser: str | None = None):
        super().__init__(daemon=True, name=f"login-{login_id}")
        self.id, self.email, self.label = login_id, email.strip(), (label or email or "").strip()
        self.profile = work_dir / login_id
        self.save = save          # (cookies, expires, label) -> Vietnamese result text; raises on failure
        self.browser = browser or find_browser()
        self.state, self.message = "mo", "Đang mở cửa sổ đăng nhập…"
        self.started = time.time()
        self.cancelled = threading.Event()

    def view(self) -> dict:
        return {"id": self.id, "email": self.email, "label": self.label, "state": self.state,
                "message": self.message, "seconds": int(time.time() - self.started)}

    def run(self) -> None:
        proc = None
        try:
            if not self.browser:
                raise RuntimeError("Không tìm thấy Chrome hoặc Edge trên máy. Cài Chrome rồi thử lại.")
            port = free_port()
            shutil.rmtree(self.profile, ignore_errors=True)
            self.profile.mkdir(parents=True, exist_ok=True)
            proc = subprocess.Popen([self.browser, f"--remote-debugging-port={port}", f"--user-data-dir={self.profile}",
                                     "--no-first-run", "--no-default-browser-check", "--new-window", SITE],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            browser = self._attach(port)
            self.state = "cho"
            self.message = ("Đã điền email. Nhập mã Muse gửi về hộp thư (hoặc chọn Google/Facebook) trong cửa sổ vừa mở."
                            if self.email else "Đăng nhập muse.ai trong cửa sổ vừa mở. Xong là Studio tự lấy cookie.")
            cookies, expires = self._wait_session(browser, port)
            self.state, self.message = "luu", "Đã đăng nhập, đang lưu tài khoản vào muse2api…"
            self.message = self.save(cookies, expires, self.label)
            self.state = "xong"
            try:
                browser.call("Browser.close")
            except (OSError, ConnectionError):
                pass
            browser.close()
        except Exception as exc:  # noqa: BLE001 - every failure ends as a message on screen
            self.state, self.message = "loi", str(exc) or exc.__class__.__name__
        finally:
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
            time.sleep(1.0)   # Chrome lets go of its profile files a moment after exiting
            shutil.rmtree(self.profile, ignore_errors=True)

    def _attach(self, port: int) -> CDP:
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                return CDP(str(_json(port, "/json/version")["webSocketDebuggerUrl"]))  # type: ignore[index]
            except (OSError, ValueError, KeyError, ConnectionError):
                time.sleep(0.5)
        raise RuntimeError("Trình duyệt không mở được cổng điều khiển. Đóng hết cửa sổ Chrome đang treo rồi thử lại.")

    def _eval(self, port: int, expression: str) -> object:
        """Run JavaScript in the open muse.ai tab; None when there is no such tab or it fails."""
        try:
            pages = [p for p in _json(port, "/json/list") if p.get("type") == "page" and "muse.ai" in p.get("url", "")]  # type: ignore[union-attr]
            if not pages:
                return None
            page = CDP(pages[0]["webSocketDebuggerUrl"])
            try:
                res = page.call("Runtime.evaluate", {"expression": expression, "returnByValue": True,
                                                     "awaitPromise": True})
                return (res.get("result") or {}).get("value")
            finally:
                page.close()
        except (OSError, ValueError, KeyError, ConnectionError):
            return None

    def _fill_email(self, port: int) -> bool:
        return bool(self._eval(port, FILL_EMAIL_JS % json.dumps(self.email)))

    def _wait_session(self, browser: CDP, port: int) -> tuple[dict[str, str], dict[str, int]]:
        deadline = time.time() + WAIT_SECONDS
        filled = not self.email
        while time.time() < deadline:
            if self.cancelled.is_set():
                raise RuntimeError("Đã huỷ.")
            cookies, expires = muse_cookies(browser)
            if cookies.get(SESSION):
                state = self._eval(port, SESSION_JS)
                if state in ("assigned", "ok", None, ""):   # None/"": tab not readable, the cookie is the proof
                    time.sleep(SETTLE_SECONDS)
                    return muse_cookies(browser)
                if state == "http-403":
                    raise RuntimeError("Meta đang yêu cầu xác minh tài khoản này (checkpoint). Mở muse.ai xác minh xong rồi thử lại.")
            if not filled:
                filled = self._fill_email(port)
            time.sleep(1.5)
        raise RuntimeError("Hết 10 phút mà chưa đăng nhập xong. Bấm đăng nhập lại khi sẵn sàng.")


def parse_emails(text: str) -> list[tuple[str, str]]:
    """Lines pasted by the person -> [(email, label)]. "email | nhãn" sets a label; anything after a second
    separator (a password, a 2FA secret) is ignored on purpose and never kept."""
    out: list[tuple[str, str]] = []
    for line in (text or "").splitlines():
        cells = [c.strip() for c in line.replace("\t", "|").replace(",", "|").split("|")]
        email = next((c for c in cells if "@" in c and " " not in c), "")
        if not email:
            continue
        # a label reads like words ("Kênh bán hàng", "Shop 2"); a lone token may be a password: never kept
        label = next((c for c in cells[1:2] if c and "@" not in c and len(c) <= 40
                      and (" " in c or any(ord(ch) > 127 for ch in c))), "")
        if email.lower() not in {e.lower() for e, _l in out}:
            out.append((email, label))
    return out
