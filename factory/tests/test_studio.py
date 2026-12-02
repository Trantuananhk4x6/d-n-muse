from __future__ import annotations

import base64
import subprocess
import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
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


class ServerTest(unittest.TestCase):
    def test_a_second_studio_cannot_take_the_same_port(self) -> None:
        from http.server import BaseHTTPRequestHandler
        from muse_factory.studio import StudioServer
        first = StudioServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        try:
            with self.assertRaises(OSError):   # two Studios would both send every job to Muse
                StudioServer(("127.0.0.1", first.server_address[1]), BaseHTTPRequestHandler)
        finally:
            first.server_close()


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

    def test_redo_one_clip_shows_face_score_and_starts_face_check_over(self) -> None:
        code, body, _ = self.call("/api/quick", {"prompt": "ly cà phê"})
        self.assertEqual(code, 200, body)
        deadline = time.time() + 10
        while time.time() < deadline:
            data = json.loads(self.call("/api/batches/nhanh")[1])
            if data["counts"]["done"] == 1:
                break
            time.sleep(0.05)
        job = data["jobs"][0]
        self.assertIsNone(job["face"])
        clip = self.settings.output_dir / "nhanh" / "clips" / f"{job['id']}.mp4"
        clip.with_suffix(".face.json").write_text('{"median": 0.123, "rejected": 1}', encoding="utf-8")
        self.assertEqual(json.loads(self.call("/api/batches/nhanh")[1])["jobs"][0]["face"], 0.123)
        for run in self.studio.runs.values():
            run.thread.join(5)
        code, body, _ = self.call("/api/batches/nhanh/redo", {"job": job["id"]})
        self.assertEqual(code, 200, body)
        self.assertFalse(clip.with_suffix(".face.json").exists())          # fresh face check
        deadline = time.time() + 10
        while time.time() < deadline and len(self.fake.created) < 2:
            time.sleep(0.05)
        self.assertEqual(len(self.fake.created), 2)                        # rendered again
        self.assertEqual(self.call("/api/batches/nhanh/redo", {"job": "khong-co"})[0], 404)
        self.assertEqual(self.call("/api/batches/phim-x/redo", {"job": "a"})[0], 400)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_song_then_music_video_renders_and_is_cut_on_the_beat(self) -> None:
        from muse_factory import beatvideo
        from muse_factory.characters import new_character
        lan = new_character(self.studio.lib, "Lan", "", [(base64.b64decode("iVBORw0KGgo="), ".png")])
        code, body, _ = self.call("/api/music/compose", {"brief": "nhạc pop tươi sáng", "style": "pop", "seconds": 20})
        self.assertEqual(code, 200, body)
        tid = json.loads(body)["id"]
        deadline = time.time() + 60
        while time.time() < deadline:
            track = next(t for t in json.loads(self.call("/api/music")[1])["tracks"] if t["id"] == tid)
            if track["status"] != "working":
                break
            time.sleep(0.2)
        self.assertEqual(track["status"], "ready", track)
        self.assertTrue(track["url"].endswith("nhac.m4a"))
        code, body, _ = self.call("/api/beatvideos/preview", {"track": tid, "pace": "nhanh"})
        shots = json.loads(body)["shots"]
        self.assertGreater(shots, 2)
        made = []

        def still(client, body, people, mode, aspect, dest, **kw):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"webp")
            return dest, 0.5
        with mock.patch.object(beatvideo, "assemble", lambda clips, spans, sound, dest, aspect, **kw: made.append(
                (len(clips), spans[0][0], sound.name, kw))), mock.patch.object(beatvideo, "draw_keyframe", still):
            code, body, _ = self.call("/api/beatvideos", {"kind": "mv", "track": tid, "pace": "nhanh",
                                                          "brief": "Lan thay mặt cô gái nhảy trên phố", "cast": []})
            self.assertEqual(code, 200, body)
            batch = json.loads(body)["batch"]
            deadline = time.time() + 30
            while time.time() < deadline and not made:
                time.sleep(0.1)
        self.assertEqual(made[0][:3], (shots, 0.0, "nhac.m4a"))
        self.assertTrue(made[0][3]["skip_head"])
        sent = self.fake.created[0]
        self.assertTrue(sent["images"][0].startswith("data:audio/"))          # the song slice for the rhythm
        self.assertIn("NHỊP NHẠC: [音频1]", sent["prompt"])
        self.assertIn("CHỈ lấy khuôn mặt", sent["prompt"])                      # "thay mặt" -> face swap only
        self.assertIn("KHUNG MỞ ĐẦU", sent["prompt"])                           # khoá mặt: starts from a still
        self.assertEqual(len(sent["images"]), 3)                                 # song slice, still, face
        cast = json.loads((self.settings.output_dir / batch / "cast.json").read_text(encoding="utf-8"))
        self.assertEqual(set(map(tuple, cast.values())), {(lan["id"],)})
        project = json.loads(self.call("/api/music")[1])["projects"][0]
        self.assertEqual((project["status"], project["label"]), ("done", "Video theo nhạc"))
        self.assertEqual(self.call(f"/api/beatvideos/{batch}/delete", {})[0], 200)
        self.assertFalse((self.settings.output_dir / batch).exists())

    def wait_track(self, tid: str, until) -> dict:
        deadline = time.time() + 90
        while time.time() < deadline:
            track = next(t for t in json.loads(self.call("/api/music")[1])["tracks"] if t["id"] == tid)
            if until(track):
                return track
            time.sleep(0.2)
        self.fail(f"track never reached the state: {track}")

    def test_song_with_singer_booth_take_and_ai_singer_music_video(self) -> None:
        from muse_factory import beatvideo
        from muse_factory.characters import new_character
        lan = new_character(self.studio.lib, "Lan", "", [(base64.b64decode("iVBORw0KGgo="), ".png")])
        lyrics_text = "Sân trường chiều nay nắng vàng rơi\nBạn bè ngồi đây kể chuyện đời\n\nHè ơi xin đừng vội qua"
        code, body, _ = self.call("/api/music/compose", {"brief": "chia tay cuối cấp", "style": "pop", "seconds": 60,
                                                         "sing": True, "voice": "nu", "lyrics": lyrics_text})
        self.assertEqual(code, 200, body)
        tid = json.loads(body)["id"]
        track = self.wait_track(tid, lambda t: t["status"] != "working")
        self.assertEqual(track["status"], "ready", track)
        self.assertTrue(track["sing"] and track["lines"] and track["guide_url"].endswith("giai-dieu.m4a"))
        self.assertIn("Hè ơi xin đừng vội qua", track["lyrics"])
        self.assertEqual(len(track["lines"][0]["notes"][0]), 3)                  # [time, length, syllable]
        # a take from the booth (raw body, offset + tuning in the query)
        take = Path(self.tmp.name) / "take.wav"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=262:d=6", "-ac", "1", str(take)],
                       check=True)
        req = urllib.request.Request(self.base + f"/api/music/{tid}/vocal?offset=0.25&strength=chuan&name=thu-am.wav",
                                     data=take.read_bytes(), headers={"X-Studio": "1"}, method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual(r.status, 200)
        track = self.wait_track(tid, lambda t: (t["vocal"] or {}).get("status") in ("ready", "failed"))
        self.assertEqual(track["vocal"]["status"], "ready", track["vocal"])
        self.assertTrue(track["vocal"]["url"].endswith("bai-hat.m4a"))
        self.assertEqual((track["vocal"]["strength"], track["vocal"]["offset"]), ("chuan", 0.25))
        # the AI singer sings the lyrics in the music video
        made = []
        with mock.patch.object(beatvideo, "assemble", lambda clips, spans, sound, dest, aspect, **kw: made.append(
                (sound.name, kw))), mock.patch.object(beatvideo, "muse_vocal", lambda *a, **kw: None):
            code, body, _ = self.call("/api/beatvideos", {"kind": "mv", "track": tid, "pace": "vua", "brief": "",
                                                          "cast": [lan["id"]], "singer": "muse", "lyric_subs": True})
            self.assertEqual(code, 200, body)
            batch = json.loads(body)["batch"]
            deadline = time.time() + 30
            while time.time() < deadline and not made:
                time.sleep(0.1)
        prompts = [c["prompt"] for c in self.fake.created]
        self.assertTrue(any("CA SĨ HÁT: Lan" in p and "Sân trường chiều nay" in p for p in prompts), prompts[:3])
        self.assertTrue(any("NHẠC DẠO" in p for p in prompts))
        self.assertTrue(made[0][1]["burn"] and made[0][1]["cues"])                # karaoke lines on the video
        self.assertEqual(json.loads(self.call("/api/music")[1])["projects"][0]["singer"], "muse")
        code, body, _ = self.call("/api/beatvideos", {"kind": "mv", "track": tid, "brief": "x", "singer": "hat"})
        self.assertEqual(code, 400, body)
        self.assertEqual(self.call(f"/api/beatvideos/{batch}/delete", {})[0], 200)
        self.assertEqual(self.call(f"/api/music/{tid}/unvocal", {})[0], 200)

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
