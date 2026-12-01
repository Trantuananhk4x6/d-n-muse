"""Claude writer: settings file, SSE parsing, error mapping, routing of MuseClient.chat."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from muse_factory.claude import ClaudeWriter
from muse_factory.client import ApiError, MuseClient
from muse_factory.errors import FactoryError, is_transient

KEY = "sk-ant-test-0123456789abcdefghijklmnop"


def _sse(*events: dict) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _text(t: str) -> dict:
    return {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": t}}


class _Handler(BaseHTTPRequestHandler):
    reply: tuple[int, bytes] = (200, b"")
    seen: list[dict] = []

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append({"body": body, "key": self.headers.get("x-api-key"),
                                "beta": self.headers.get("anthropic-beta")})
        code, data = type(self).reply
        self.send_response(code)
        self.send_header("Content-Type", "text/event-stream" if code == 200 else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: object) -> None:
        pass


class ClaudeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        _Handler.seen = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.writer = ClaudeWriter(Path(self.tmp.name) / "claude.json", timeout=10,
                                   url=f"http://127.0.0.1:{self.httpd.server_address[1]}/v1/messages")

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def test_settings_mask_the_key_and_validate(self) -> None:
        self.assertFalse(self.writer.ready())
        with self.assertRaises(FactoryError):
            self.writer.save("not-a-key")
        view = self.writer.save(f"  {KEY}\n", "claude-sonnet-5-5")
        self.assertTrue(view["configured"])
        self.assertNotIn(KEY, json.dumps(view))
        self.assertEqual(view["model"], "claude-sonnet-5-5")
        self.assertFalse(self.writer.save(clear=True)["configured"])
        self.assertEqual(self.writer.model(), "claude-sonnet-5-5")   # clearing keeps the model

    def test_stream_text_and_routing_through_muse_client(self) -> None:
        self.writer.save(KEY)
        _Handler.reply = (200, _sse({"type": "message_start", "message": {}}, _text("Xin "), _text("chào"),
                                    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}))
        muse = MuseClient("http://127.0.0.1:9", "k")   # Muse is down: must not be called
        muse.writer = self.writer
        self.assertEqual(muse.chat("viết đi", "hệ thống"), "Xin chào")
        sent = _Handler.seen[0]
        self.assertEqual(sent["key"], KEY)
        self.assertEqual(sent["body"]["model"], "claude-opus-5-5")
        self.assertEqual(sent["body"]["system"], "hệ thống")
        self.assertTrue(sent["body"]["stream"])
        self.assertEqual(sent["body"]["fallbacks"], "default")
        self.assertEqual(sent["beta"], "server-side-fallback-2026-07-01")

    def test_without_key_muse_client_uses_muse(self) -> None:
        muse = MuseClient("http://127.0.0.1:9", "k", timeout=2)
        muse.writer = self.writer
        with self.assertRaises(ApiError) as ctx:
            muse.chat("x")
        self.assertIn("127.0.0.1:9", str(ctx.exception))
        self.assertEqual(_Handler.seen, [])

    def test_fallback_drops_declined_text_and_refusal_is_explained(self) -> None:
        self.writer.save(KEY)
        _Handler.reply = (200, _sse(_text("bỏ"), {"type": "content_block_start", "index": 1,
                                                  "content_block": {"type": "fallback"}}, _text("giữ")))
        self.assertEqual(self.writer.chat("x"), "giữ")
        _Handler.reply = (200, _sse({"type": "message_delta", "delta": {"stop_reason": "refusal"}}))
        with self.assertRaisesRegex(FactoryError, "từ chối"):
            self.writer.chat("x")

    def test_errors_map_to_retry_or_clear_message(self) -> None:
        self.writer.save(KEY)
        _Handler.reply = (401, json.dumps({"error": {"type": "authentication_error", "message": "bad"}}).encode())
        with self.assertRaisesRegex(FactoryError, "API key Claude"):
            self.writer.chat("x")
        _Handler.reply = (529, json.dumps({"error": {"type": "overloaded_error", "message": "busy"}}).encode())
        with self.assertRaises(ApiError) as ctx:
            self.writer.chat("x")
        self.assertTrue(is_transient(ctx.exception))
        _Handler.reply = (200, _sse({"type": "error", "error": {"type": "overloaded_error", "message": "x"}}))
        with self.assertRaises(ApiError) as ctx:
            self.writer.chat("x")
        self.assertTrue(is_transient(ctx.exception))
        self.assertFalse(self.writer.test()["ok"])


if __name__ == "__main__":
    unittest.main()
