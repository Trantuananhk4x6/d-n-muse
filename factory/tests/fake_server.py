"""In-process fake of the muse2api video endpoints, scripted by keywords in the prompt.

  REFUSE  -> task fails with a model refusal (permanent)
  TWIN    -> first try downloads task t1's file again (duplicate guard)
  CHATTY  -> Muse answers with a question until the prompt carries heal.INSIST
  SHY     -> refused until the prompt was softened (carries the "lành mạnh" guard)
  FLAKY   -> first task fails with a timeout, next one succeeds
  QUOTA   -> first task fails with "out of quota", next one succeeds
  LOST    -> first poll returns 404 (server forgot the task)
  STUCK   -> stays "queued" (no free account) for `queued_polls` polls, then renders
  BUSY    -> first task fails with "no free account" (server busy), next one succeeds
  anything else -> completes after `polls_to_finish` polls
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MP4 = b"\x00\x00\x00\x18ftypmp42fake-video-bytes"


class FakeMuse:
    def __init__(self, polls_to_finish: int = 2, api_key: str = "k", queued_polls: int = 0):
        self.polls_to_finish = polls_to_finish
        self.queued_polls = queued_polls
        self.api_key = api_key
        self.tasks: dict[str, dict] = {}
        self.created: list[dict] = []
        self.seen_keywords: set[str] = set()
        self.lock = threading.Lock()
        handler = self._handler()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "FakeMuse":
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def _first(self, keyword: str, prompt: str) -> bool:
        if keyword in prompt and keyword not in self.seen_keywords:
            self.seen_keywords.add(keyword)
            return True
        return False

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:  # keep test output clean
                pass

            def _send(self, code: int, obj: object = None, raw: bytes | None = None) -> None:
                body = raw if raw is not None else json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "video/mp4" if raw else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _authed(self) -> bool:
                if self.headers.get("Authorization") != f"Bearer {fake.api_key}":
                    self._send(401, {"detail": "API key 无效"})
                    return False
                return True

            def do_GET(self) -> None:
                if self.path == "/readyz":
                    return self._send(200, {"status": "ready", "accounts": 1})
                if self.path.startswith("/v1/media/"):
                    return self._send(200, raw=MP4 + self.path.encode())   # one file per task
                if not self._authed():
                    return
                if self.path.startswith("/v1/videos/"):
                    tid = self.path.rsplit("/", 1)[1]
                    with fake.lock:
                        task = fake.tasks.get(tid)
                        if task is None:
                            return self._send(404, {"detail": "task 不存在"})
                        if fake._first("LOST", task["prompt"]):
                            del fake.tasks[tid]
                            return self._send(404, {"detail": "task 不存在"})
                        task["polls"] += 1
                        if "STUCK" in task["prompt"] and task["polls"] <= fake.queued_polls:
                            return self._send(200, {"id": tid, "status": "queued", "progress": 10,
                                                    "queue_elapsed": task["polls"] * 600.0})
                        if task["polls"] >= fake.polls_to_finish + (fake.queued_polls if "STUCK" in task["prompt"] else 0):
                            task.update(task.pop("final"))
                        return self._send(200, {k: v for k, v in task.items() if k != "final"})
                return self._send(404, {"detail": "not found"})

            def do_POST(self) -> None:
                if not self._authed():
                    return
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path != "/v1/videos":  # no chat/images here: callers must fall back
                    return self._send(404, {"detail": "not found"})
                with fake.lock:
                    fake.created.append(body)
                    tid = f"t{len(fake.created)}"
                    prompt = body["prompt"]
                    if "REFUSE" in prompt:
                        final = {"status": "failed", "error": "模型未生成媒体，仅返回文本: I can't make that"}
                    elif "CHATTY" in prompt and "TẠO VIDEO NGAY" not in prompt and "lành mạnh" not in prompt:
                        final = {"status": "failed", "error": "模型未生成媒体，仅返回文本: Bạn muốn video dài bao lâu?"}
                    elif "SHY" in prompt and "lành mạnh" not in prompt:
                        final = {"status": "failed", "error": "模型未生成媒体，仅返回文本: không làm được"}
                    elif fake._first("FLAKY", prompt):
                        final = {"status": "failed", "error": "等待生成超时，未出现新的生成结果"}
                    elif fake._first("BUSY", prompt):
                        final = {"status": "failed", "error": "等待空闲账号超时，当前所有账号均处于繁忙中"}
                    elif fake._first("QUOTA", prompt):
                        final = {"status": "failed", "error": "账号额度不足"}
                    else:
                        # TWIN: a busy account hands this task the first task's file
                        twin = fake._first("TWIN", prompt)
                        final = {"status": "completed", "url": f"/v1/media/{'t1' if twin else tid}.mp4"}
                    fake.tasks[tid] = {"id": tid, "status": "processing", "prompt": prompt,
                                       "polls": 0, "final": final}
                return self._send(200, {"id": tid, "task_id": tid, "status": "queued"})

        return Handler
