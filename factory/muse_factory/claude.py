"""Optional Claude writer. With a Claude API key saved, every text job (scripts, outlines,
identity analysis, captions, long-video plans) goes to Claude and Muse only renders images
and video. Raw HTTP on purpose: the factory is stdlib only."""

from __future__ import annotations

import base64
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from .client import ApiError
from .errors import FactoryError
from .jsonfile import read_json, write_json

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2026-10-21"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MODELS = [
    ("claude-opus-5-5", "Claude Opus 5.5 (viết hay nhất)"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5 (nhanh, rẻ hơn)"),
    ("claude-haiku-5-5", "Claude Haiku 5.5 (rẻ nhất)"),
]
DEFAULT_MODEL = MODELS[0][0]
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}   # server-side refusal fallback


class ClaudeWriter:
    """Key + model live in output/claude.json; the key never goes back to the browser."""

    def __init__(self, path: Path, timeout: float = 600.0, url: str = API_URL):
        self.path = path
        self.timeout = timeout
        self.url = url
        self.lock = threading.Lock()

    # ---- settings ----------------------------------------------------------
    def _load(self) -> dict:
        try:
            data = read_json(self.path)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def ready(self) -> bool:
        return bool(self._load().get("api_key"))

    def model(self) -> str:
        model = self._load().get("model")
        return model if model in dict(MODELS) else DEFAULT_MODEL

    def save(self, api_key: str | None = None, model: str | None = None, clear: bool = False) -> dict:
        with self.lock:
            data = self._load()
            if clear:
                data.pop("api_key", None)
            elif api_key is not None:
                key = "".join(api_key.split())
                if not key.startswith("sk-ant-") or len(key) < 30:
                    raise FactoryError("API key Claude phải bắt đầu bằng sk-ant-")
                data["api_key"] = key
            if model is not None:
                if model not in dict(MODELS):
                    raise FactoryError("Mô hình Claude không hợp lệ")
                data["model"] = model
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.path, data)
        return self.view()

    def view(self) -> dict:
        key = self._load().get("api_key") or ""
        return {"configured": bool(key), "masked": f"{key[:10]}…{key[-4:]}" if key else "",
                "model": self.model(), "models": [{"id": m, "label": label} for m, label in MODELS]}

    # ---- calls -------------------------------------------------------------
    def chat(self, prompt: str, system: str = "", max_tokens: int = 32000,
             images: list[tuple[str, bytes]] | None = None) -> str:
        """One streamed Messages call; returns the text. Same contract as MuseClient.chat.
        images = [(media_type, bytes)] shown before the prompt (vision)."""
        key = self._load().get("api_key")
        if not key:
            raise FactoryError("Chưa có API key Claude")
        model = self.model()
        body: dict = {"model": model, "max_tokens": max_tokens, "stream": True,
                      "output_config": {"effort": "medium"},
                      "messages": [{"role": "user", "content": _content(prompt, images)}]}
        if system:
            body["system"] = system
        if model in _FALLBACK_MODELS:
            body["fallbacks"] = "default"
        req = urllib.request.Request(self.url, data=json.dumps(body, ensure_ascii=False).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("x-api-key", key)
        req.add_header("anthropic-version", API_VERSION)
        if model in _FALLBACK_MODELS:
            req.add_header("anthropic-beta", FALLBACK_BETA)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return _read_stream(resp)
        except urllib.error.HTTPError as exc:
            with exc:
                raise _http_error(exc.code, exc.read()) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise ApiError(0, f"không kết nối được Claude ({exc})") from None

    def test(self) -> dict:
        try:
            self.chat("Trả lời đúng một chữ: OK", max_tokens=2000)
        except (ApiError, FactoryError) as exc:
            return {"ok": False, "message": str(exc).removeprefix("HTTP 0: ")}
        return {"ok": True, "message": "Claude đã sẵn sàng viết kịch bản"}


def _content(prompt: str, images: list[tuple[str, bytes]] | None) -> str | list[dict]:
    if not images:
        return prompt
    return [*({"type": "image", "source": {"type": "base64", "media_type": mime,
                                           "data": base64.b64encode(data).decode("ascii")}}
              for mime, data in images), {"type": "text", "text": prompt}]


def _read_stream(resp) -> str:
    """Collect text deltas from the SSE stream. A server-side fallback starts the answer
    over on another model, so text from the declined attempt is dropped."""
    parts: list[str] = []
    stop = None
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        try:
            event = json.loads(line[5:].strip())
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "content_block_start" and (event.get("content_block") or {}).get("type") == "fallback":
            parts.clear()
        elif kind == "content_block_delta" and (event.get("delta") or {}).get("type") == "text_delta":
            parts.append(event["delta"].get("text", ""))
        elif kind == "message_delta":
            stop = (event.get("delta") or {}).get("stop_reason") or stop
        elif kind == "error":
            err = event.get("error") or {}
            raise _api_error(err.get("type", ""), str(err.get("message", "lỗi không rõ")))
    if stop == "refusal":
        raise FactoryError("Claude từ chối viết nội dung này. Viết lại ý tưởng nhẹ nhàng hơn.")
    text = "".join(parts).strip()
    if not text:
        raise ApiError(502, "Claude không trả lời")
    return text


def _http_error(code: int, raw: bytes) -> Exception:
    try:
        err = json.loads(raw).get("error") or {}
        kind, message = str(err.get("type", "")), str(err.get("message", ""))
    except (ValueError, AttributeError):
        kind, message = "", raw.decode("utf-8", "replace")[:300]
    if code in (401, 403):
        return FactoryError("API key Claude không đúng hoặc đã bị thu hồi. Vào Tài khoản để dán key mới.")
    if code == 400 and "credit" in message.lower():
        return FactoryError("Tài khoản Claude hết tiền (credit). Nạp thêm ở console.anthropic.com.")
    return _api_error(kind, message, code)


def _api_error(kind: str, message: str, code: int = 500) -> ApiError:
    # overloaded / rate limited: report as 503 so errors.is_transient waits and retries
    if kind in ("overloaded_error", "rate_limit_error", "api_error") or code in (429, 500, 529):
        return ApiError(503, f"Claude đang quá tải, thử lại sau ({message[:200]})")
    return ApiError(code, f"Claude: {message[:300]}")
