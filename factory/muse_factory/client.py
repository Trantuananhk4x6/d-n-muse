"""Small stdlib HTTP client for the muse2api endpoints the factory uses."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

MAX_REF_BYTES = 40 * 1024 * 1024   # muse2api MAX_REFERENCE_IMAGE_BYTES


class ApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


class MuseClient:
    def __init__(self, server: str, api_key: str, timeout: float = 60.0):
        self.server = server.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.writer: Any = None   # claude.ClaudeWriter: when it has a key, text jobs go to Claude

    # ---- low level -------------------------------------------------------
    def _request(self, method: str, path: str, body: dict | None = None,
                 headers: dict[str, str] | None = None) -> Any:
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = urllib.request.Request(self.server + path, data=data, method=method, headers=headers or {})
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json; charset=utf-8")
        if self.api_key:
            req.add_header("Authorization", f"Bearer {self.api_key}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            with exc:
                raise ApiError(exc.code, _error_text(exc.read())) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise ApiError(0, f"không kết nối được {self.server} ({exc})") from None
        return json.loads(raw) if raw else {}

    # ---- endpoints -------------------------------------------------------
    def ready(self) -> dict:
        return self._request("GET", "/readyz")

    def accounts(self) -> dict:
        return self._request("GET", "/admin/accounts")

    def add_account(self, cookie_header: str, label: str = "") -> dict:
        return self._request("POST", "/admin/accounts",
                             {"cookie_header": cookie_header, "label": label})

    def import_cookies(self, cookies: dict[str, str], expires: dict[str, int], label: str = "") -> dict:
        """A logged-in browser's muse.ai cookies (with real expiry times) as a new pool account."""
        return self._request("POST", "/admin/accounts", {"cookies": cookies, "expires": expires, "label": label})

    def update_cookies(self, account_id: str, cookies: dict[str, str], expires: dict[str, int]) -> dict:
        """Fresh session cookies for an account that was logged out (keeps its id, label and proxy)."""
        return self._request("POST", f"/admin/accounts/{urllib.parse.quote(account_id, safe='')}/cookies",
                             {"cookies": cookies, "expires": expires})

    def chat_on(self, account_id: str, prompt: str, timeout: int = 300) -> str:
        """One chat turn on a chosen account (route added by backend/boot_multi.py)."""
        res = self._request("POST", f"/x/accounts/{urllib.parse.quote(account_id, safe='')}/chat",
                            {"prompt": prompt, "timeout": timeout})
        return str(res.get("text") or "")

    def no_video(self) -> set[str]:
        """Accounts muse2api learned cannot make video where they are (boot_multi route)."""
        return set(self._request("GET", "/x/no-video").get("accounts") or [])

    def video_ok(self, account_id: str) -> dict:
        return self._request("POST", f"/x/accounts/{urllib.parse.quote(account_id, safe='')}/video-ok")

    def test_proxy(self, account_id: str, server: str) -> dict:
        """Reach the internet through `server` and check the Muse session there (no generation, no quota)."""
        return self._request("POST", f"/admin/accounts/{urllib.parse.quote(account_id, safe='')}/proxy/test",
                             {"proxy": {"server": server}})

    def set_proxy(self, account_id: str, server: str | None) -> dict:
        """Route one account through an http(s)/socks5 proxy (None = direct again)."""
        return self._request("PATCH", f"/admin/accounts/{urllib.parse.quote(account_id, safe='')}",
                             {"proxy": {"server": server} if server else None})

    def set_account_enabled(self, account_id: str, enabled: bool) -> dict:
        return self._request("PATCH", f"/admin/accounts/{urllib.parse.quote(account_id, safe='')}",
                             {"enabled": enabled})

    def delete_account(self, account_id: str) -> dict:
        return self._request("DELETE", f"/admin/accounts/{urllib.parse.quote(account_id, safe='')}")

    def test_account(self, account_id: str) -> dict:
        return self._request("POST", f"/admin/accounts/{urllib.parse.quote(account_id, safe='')}/test")

    def chat(self, prompt: str, system: str = "", images: list[tuple[str, bytes]] | None = None) -> str:
        """One-shot chat (scripts, analysis, captions): Claude when a key is saved, else the Muse agent.
        images = [(media_type, bytes)] the model looks at before answering."""
        if self.writer is not None and self.writer.ready():
            return self.writer.chat(prompt, system, images=images) if images else self.writer.chat(prompt, system)
        content: str | list[dict] = prompt
        if images:
            content = [*({"type": "image_url", "image_url": {
                "url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"}} for mime, data in images),
                {"type": "text", "text": prompt}]
        messages = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": content}]
        res = self._request("POST", "/v1/chat/completions",
                            {"model": "muse-spark", "messages": messages, "stream": False})
        try:
            return str(res["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, TypeError):
            raise ApiError(502, f"Muse không trả lời: {str(res)[:200]}") from None

    def create_image(self, prompt: str, images: list[str], aspect: str = "3:4", idempotency: str = "") -> str:
        """Queue a picture. With `idempotency`, sending the same request again (after a timeout) returns
        the task already queued instead of drawing the picture twice."""
        res = self._request("POST", "/v1/images/tasks",
                            {"prompt": prompt, "images": images, "aspect_ratio": aspect},
                            {"Idempotency-Key": idempotency} if idempotency else None)
        task_id = res.get("task_id") or res.get("id")
        if not task_id:
            raise ApiError(502, f"server không trả task_id: {res}")
        return str(task_id)

    def get_image(self, task_id: str) -> dict:
        return self._request("GET", "/v1/images/tasks/" + urllib.parse.quote(task_id, safe=""))

    def create_video(self, payload: dict) -> str:
        res = self._request("POST", "/v1/videos", payload)
        task_id = res.get("task_id") or res.get("id")
        if not task_id:
            raise ApiError(502, f"server không trả task_id: {res}")
        return str(task_id)

    def get_video(self, task_id: str) -> dict:
        return self._request("GET", "/v1/videos/" + urllib.parse.quote(task_id, safe=""))

    def download(self, url: str, dest: Path) -> int:
        """Stream a media URL to dest atomically. Returns bytes written."""
        if url.startswith("/"):
            url = self.server + url
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        req = urllib.request.Request(url)
        if self.api_key:
            req.add_header("Authorization", f"Bearer {self.api_key}")
        size = 0
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp, part.open("wb") as fh:
                while chunk := resp.read(1 << 20):
                    fh.write(chunk)
                    size += len(chunk)
        except urllib.error.HTTPError as exc:
            part.unlink(missing_ok=True)
            with exc:
                raise ApiError(exc.code, f"tải file lỗi: {_error_text(exc.read())}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            part.unlink(missing_ok=True)
            raise ApiError(0, f"tải file lỗi: {exc}") from None
        os.replace(part, dest)
        return size


def reference_for_api(ref: str, base_dir: Path) -> str:
    """URLs pass through; local files become data URLs (server blocks local paths)."""
    if ref.startswith(("http://", "https://", "data:")):
        return ref
    path = Path(ref)
    if not path.is_absolute():
        path = base_dir / path
    if not path.is_file():
        raise FileNotFoundError(f"không thấy file tham chiếu: {path}")
    if path.stat().st_size > MAX_REF_BYTES:
        raise ValueError(f"file tham chiếu quá 40 MB: {path}")
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def _error_text(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace").strip()
    try:
        obj = json.loads(text)
    except ValueError:
        return text[:500]
    detail = obj.get("detail") if isinstance(obj, dict) else None
    if isinstance(detail, str):
        return detail
    if isinstance(obj, dict) and isinstance(obj.get("error"), (str, dict)):
        err = obj["error"]
        return err if isinstance(err, str) else str(err.get("message", err))
    return text[:500]
