from __future__ import annotations

import base64
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from muse_factory import studio as studio_mod
from muse_factory.config import Settings
from muse_factory.media import VideoInfo
from muse_factory.studio import Studio, _vi_date, _vi_plan, make_handler

from fake_server import FakeMuse

PNG = "data:image/png;base64,iVBORw0KGgo="


class HelpersTest(unittest.TestCase):
    def test_vietnamese_plan_and_date(self) -> None:
        self.assertEqual(_vi_plan("Free plan"), "Gói Free")
        self.assertEqual(_vi_date("Dec 7"), "7/12")
        self.assertEqual(_vi_date("September 30"), "30/9")
        self.assertEqual(_vi_date("ngày mai"), "ngày mai")
        self.assertIsNone(_vi_plan(None))


class StudioHttpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fake = FakeMuse(polls_to_finish=1).__enter__()
        self.settings = Settings(server=self.fake.url, api_key="k", poll_interval=0.05,
                                 output_dir=root / "out", db_path=root / "out" / "f.db")
        self.studio = Studio(self.settings)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.studio))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.studio.verify = lambda _path: VideoInfo(10.0, 720, 1280, True)

    def tearDown(self) -> None:
        for run in self.studio.runs.values():
            run.stop.set()
            run.thread.join(5)
        self.httpd.shutdown()
        self.httpd.server_close()
        self.fake.__exit__()
        self.tmp.cleanup()

    def call(self, path: str, body: dict | None = None, headers: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data else "GET")
        hdrs = {"Content-Type": "application/json"}
        if data:
            hdrs["X-Studio"] = "1"
        hdrs.update(headers or {})
        for k, v in hdrs.items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read(), dict(e.headers)

    def test_post_needs_custom_header_and_local_host(self) -> None:
        code, _, _ = self.call("/api/quick", {"prompt": "x"}, {"X-Studio": "0"})
        self.assertEqual(code, 403)
        code, _, _ = self.call("/api/overview", headers={"Host": "evil.example"})
        self.assertEqual(code, 403)

    def test_lan_guests_need_the_access_key(self) -> None:
        self.assertEqual(studio_mod.lan_key(self.settings), studio_mod.lan_key(self.settings))  # stable
        lan = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.studio, "khoa-bi-mat"))
        threading.Thread(target=lan.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{lan.server_address[1]}"
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())

        def get(path: str, headers: dict | None = None, data: bytes | None = None) -> int:
            req = urllib.request.Request(base + path, data=data, headers=headers or {})
            try:
                with opener.open(req, timeout=10) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                with e:
                    return e.code
        try:
            self.assertEqual(get("/api/overview"), 200)                       # this machine: no key needed
            with mock.patch.object(studio_mod, "_LOOPBACK", set()):           # now act as a wifi guest
                self.assertEqual(get("/"), 403)
                self.assertEqual(get("/?key=sai"), 403)
                self.assertEqual(get("/api/overview", {"Cookie": "studio_key=sai"}), 403)
                self.assertEqual(get("/?key=khoa-bi-mat", {"Host": "192.168.1.5"}), 200)  # cookie set, redirected
                self.assertEqual(get("/api/overview", {"Host": "192.168.1.5"}), 200)
                self.assertEqual(get("/api/claude/x", {"Host": "192.168.1.5"}, b"{}"), 403)  # still needs X-Studio
        finally:
            lan.shutdown()
            lan.server_close()

    def test_static_cannot_escape_web_dir(self) -> None:
        self.assertEqual(self.call("/static/../studio.py")[0], 404)
        self.assertEqual(self.call("/files/../../.env")[0], 404)
        self.assertEqual(self.call("/static/app.css")[0], 200)

    def test_quick_video_runs_to_done_and_streams_with_range(self) -> None:
        code, body, _ = self.call("/api/quick", {"prompt": "ly cà phê", "aspect": "9:16",
                                                 "duration": 10, "images": [PNG]})
        self.assertEqual(code, 200, body)
        deadline = time.time() + 10
        while time.time() < deadline:
            data = json.loads(self.call("/api/batches/nhanh")[1])
            if data["counts"]["done"] == 1:
                break
            time.sleep(0.05)
        job = data["jobs"][0]
        self.assertEqual(job["status"], "done")
        self.assertTrue(self.fake.created[0]["images"][0].startswith("data:image/png;base64,"))

        code, chunk, headers = self.call(job["url"], headers={"Range": "bytes=0-3"})
        self.assertEqual(code, 206)
        self.assertEqual(len(chunk), 4)
        self.assertTrue(headers["Content-Range"].startswith("bytes 0-3/"))
        lib = json.loads(self.call("/api/library")[1])["items"]
        self.assertEqual(len(lib), 1)

    def test_quick_and_batch_recognise_library_characters(self) -> None:
        from muse_factory.characters import new_character
        lan = new_character(self.studio.lib, "Lan", "áo dài trắng", [(base64.b64decode("iVBORw0KGgo="), ".png")])
        code, body, _ = self.call("/api/quick", {"prompt": "Lan uống cà phê", "images": [PNG]})
        self.assertEqual(code, 200, body)
        self.assertEqual(json.loads(body)["cast"], ["Lan"])            # named in the prompt: recognised
        deadline = time.time() + 10
        while time.time() < deadline and not self.fake.created:
            time.sleep(0.05)
        sent = self.fake.created[0]
        self.assertEqual(len(sent["images"]), 2)                       # user image, then Lan's face
        self.assertIn("KHOÁ NHÂN VẬT Lan: giống hệt chủ thể trong [图2],", sent["prompt"])
        cast = json.loads((self.settings.output_dir / "nhanh" / "cast.json").read_text(encoding="utf-8"))
        self.assertEqual(list(cast.values()), [[lan["id"]]])           # face QC knows whom to expect

        rows = [{"prompt": "Cô gái đi dạo"}, {"prompt": "Bầu trời"}]
        with mock.patch.object(studio_mod, "JOBS_DIR", Path(self.tmp.name) / "jobs"):
            code, body, _ = self.call("/api/batches/build", {"name": "lo-nv", "rows": rows, "start": False,
                                                             "cast": [lan["id"], "khong-co"]})
        self.assertEqual(code, 200, body)
        cast = json.loads((self.settings.output_dir / "lo-nv" / "cast.json").read_text(encoding="utf-8"))
        self.assertEqual(cast, {"d001": [lan["id"]], "d002": [lan["id"]]})   # picked cast on every row

    def test_upload_batch_reports_csv_errors(self) -> None:
        with mock.patch.object(studio_mod, "JOBS_DIR", Path(self.tmp.name) / "jobs"):
            code, body, _ = self.call("/api/batches", {"name": "lo-1", "csv": "id,prompt\na,\n"})
            self.assertEqual(code, 400)
            self.assertIn("thiếu prompt", json.loads(body)["error"])
            code, body, _ = self.call("/api/batches", {"name": "lo-1", "csv": "prompt\nmèo\n",
                                                       "start": False})
            self.assertEqual(code, 200, body)
            self.assertTrue((Path(self.tmp.name) / "jobs" / "lo-1.csv").is_file())

    def test_quick_long_video_is_planned_as_chained_parts(self) -> None:
        code, body, _ = self.call("/api/quick", {"prompt": "ly cà phê", "duration": 25})
        self.assertEqual(code, 200, body)
        res = json.loads(body)
        self.assertEqual(res["parts"], 3)
        deadline = time.time() + 10
        while time.time() < deadline:
            data = json.loads(self.call("/api/batches/nhanh")[1])
            if len(data["jobs"]) == 3 and not data["long"][res["ids"][0]]["planning"]:
                break
            time.sleep(0.05)
        jobs = sorted(data["jobs"], key=lambda j: j["order"])
        self.assertEqual([j["duration"] for j in jobs], [10, 10, 5])
        self.assertEqual({j["group"] for j in jobs}, {res["ids"][0]})
        self.assertEqual(data["long"][res["ids"][0]]["seconds"], 25)
        self.assertEqual(self.call("/api/quick", {"prompt": "x", "duration": 301})[0], 400)

    def test_batch_builder_uploads_media_and_renders_rows(self) -> None:
        raw = base64.b64decode(PNG.split(",", 1)[1])
        req = urllib.request.Request(self.base + "/api/media?name=san-pham.png", data=raw, method="POST",
                                     headers={"X-Studio": "1", "Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=10) as r:
            item = json.loads(r.read())
        self.assertEqual(item["kind"], "image")
        code, served, _ = self.call(item["url"])
        self.assertEqual((code, served), (200, raw))          # previews are reachable through /files/
        self.assertEqual(json.loads(self.call("/api/media")[1])["items"][0]["id"], item["id"])
        rows = [{"prompt": "Xoay [Ảnh 1]", "media": [item["id"]], "duration": 5}, {"prompt": "Cảnh 2"}]
        with mock.patch.object(studio_mod, "JOBS_DIR", Path(self.tmp.name) / "jobs"):
            code, body, _ = self.call("/api/batches/build", {"name": "lo-anh", "rows": rows})
            self.assertEqual(code, 200, body)
            deadline = time.time() + 10
            while time.time() < deadline:
                data = json.loads(self.call("/api/batches/lo-anh")[1])
                if data["counts"]["done"] == 2:
                    break
                time.sleep(0.05)
        self.assertEqual(data["counts"]["done"], 2)
        self.assertEqual(data["draft"]["rows"][0]["prompt"], "Xoay [Ảnh 1]")
        sent = next(c for c in self.fake.created if "[图1]" in c["prompt"])
        self.assertTrue(sent["images"][0].startswith("data:image/png;base64,"))
        self.assertEqual(self.call("/api/batches/build", {"name": "nhanh", "rows": rows})[0], 400)

    def test_quick_with_document_reads_it_then_renders_without_dumping_it(self) -> None:
        req = urllib.request.Request(self.base + "/api/doc?name=brief.txt", method="POST",
                                     data="Serum C: da căng mọng sau 7 ngày.".encode(),
                                     headers={"X-Studio": "1", "Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=10) as r:
            doc = json.loads(r.read())
        self.assertIn("căng mọng", doc["text"])
        code, body, _ = self.call("/api/quick", {"prompt": "", "duration": 10, "docs": [doc]})
        self.assertEqual(code, 200, body)
        base = json.loads(body)["ids"][0]
        deadline = time.time() + 10
        while time.time() < deadline:
            data = json.loads(self.call("/api/batches/nhanh")[1])
            if data["counts"]["done"] == 1:
                break
            time.sleep(0.05)
        self.assertEqual(data["counts"]["done"], 1)
        self.assertTrue(data["long"][base]["docs"])
        self.assertNotIn("căng mọng", self.fake.created[0]["prompt"])   # fake has no chat: idea only

    def test_quick_rejects_bad_input(self) -> None:
        self.assertEqual(self.call("/api/quick", {"prompt": "x", "media": ["khong-co"]})[0], 400)
        self.assertEqual(self.call("/api/quick", {"prompt": "x", "images": [PNG] * 11})[0], 400)
        code, body, _ = self.call("/api/doc?name=cu.doc", {"x": 1})
        self.assertEqual(code, 400)
        self.assertIn(".docx", json.loads(body)["error"])
        self.assertEqual(self.call("/api/quick", {"prompt": ""})[0], 400)
        self.assertEqual(self.call("/api/quick", {"prompt": "x", "aspect": "4:5"})[0], 400)
        self.assertEqual(self.call("/api/quick", {"prompt": "x", "images": ["data:text/html;base64,AA=="]})[0], 400)


if __name__ == "__main__":
    unittest.main()
