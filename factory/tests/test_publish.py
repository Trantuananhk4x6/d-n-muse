"""Publish package: cover from the best frame + caption (Muse or template), and the Studio verb."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from muse_factory import publish
from muse_factory.client import ApiError, MuseClient
from muse_factory.config import Settings
from muse_factory.films import new_film
from muse_factory.media import join_clips, probe
from muse_factory.studio import Studio, make_handler
from muse_factory.writer import save_episodes

from fake_server import FakeMuse

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def make_clip(path: Path, seconds: float, color: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc2=size=720x1280:rate=24:duration={seconds}", "-f", "lavfi", "-i",
                    f"sine=f=330:d={seconds}", "-vf", f"colorbalance=rs={0.3 if color == 'red' else -0.3}",
                    "-pix_fmt", "yuv420p", "-shortest", str(path)], check=True, capture_output=True)


def episode_final(root: Path) -> Path:
    clips = root / "phim-x" / "clips"
    clips.mkdir(parents=True)
    a, b = clips / "a.mp4", clips / "b.mp4"
    make_clip(a, 2, "red")
    make_clip(b, 2, "blue")
    final = root / "phim-x" / "final"
    join_clips([a, b], final / "tap01.mp4", "9:16")
    return final


def film_dict(**extra: object) -> dict:
    return {"title": "Chàng IT trùng sinh", "genre": "xuyen-khong", "aspect": "9:16", **extra,
            "episodes": [{"title": "Tỉnh dậy năm 2016", "summary": "Khang tỉnh dậy ở quá khứ.",
                          "scenes": [{"speaker": "Khang", "dialogue": "Đây là năm nào?"}]}]}


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class CoverTest(unittest.TestCase):
    def test_cover_is_full_size_jpeg_from_the_episode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            final = episode_final(Path(tmp))
            t = publish.best_frame_time(final / "tap01.mp4")
            self.assertGreaterEqual(t, 0.0)
            cover = publish.make_cover(final, 1, "Một tiêu đề rất dài để thử việc xuống dòng tự động trên ảnh bìa",
                                       "9:16")
            info = probe(cover)
            self.assertEqual(cover.name, "tap01-cover.jpg")
            self.assertEqual((info.width, info.height), (1080, 1920))
            self.assertEqual(cover.read_bytes()[:2], b"\xff\xd8")
            wide = publish.make_cover(final, 1, "Ngang", "16:9")
            self.assertEqual((probe(wide).width, probe(wide).height), (1920, 1080))

    def test_missing_episode_is_a_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(publish.FactoryError):
                publish.make_cover(Path(tmp), 3, "x", "9:16")


class CaptionTest(unittest.TestCase):
    def test_muse_caption_is_cleaned_and_labelled(self) -> None:
        client = mock.Mock(spec=MuseClient)
        client.chat.return_value = json.dumps({
            "title": "Tỉnh dậy ở năm 2016, anh làm điều không ai ngờ" + "!" * 60,
            "description": ["Khang có cơ hội làm lại.", "Lần này anh chọn gì?"],
            "hashtags": ["trùng sinh", "#PhimNgan", "xuyên không", "drama", "IT", "phim hay", "tâm lý", "gia đình", "a"],
            "cta": "Xem tập 2 ngay!"})
        with tempfile.TemporaryDirectory() as tmp:
            post = publish.write_caption(client, film_dict(), 1, Path(tmp))
            saved = json.loads((Path(tmp) / "tap01-post.json").read_text(encoding="utf-8"))
        self.assertLessEqual(len(post["title"]), 70)
        self.assertIn("Lần này anh chọn gì?", post["description"])
        self.assertTrue(post["description"].endswith(publish.AI_NOTE))
        self.assertIn("#trùngsinh", post["hashtags"])
        self.assertTrue(all(t.startswith("#") and " " not in t for t in post["hashtags"]))
        self.assertLessEqual(len(post["hashtags"]), 12)
        self.assertEqual(saved, post)
        self.assertIn("Chàng IT trùng sinh", client.chat.call_args.args[0])
        self.assertIn("Đây là năm nào?", client.chat.call_args.args[0])

    def test_muse_failure_falls_back_to_template(self) -> None:
        client = mock.Mock(spec=MuseClient)
        client.chat.side_effect = ApiError(401, "no")
        post = publish.write_caption(client, film_dict(), 1)
        self.assertIn("Tập 1", post["title"])
        self.assertIn("Khang tỉnh dậy ở quá khứ.", post["description"])
        self.assertIn(publish.AI_NOTE, post["description"])
        self.assertGreaterEqual(len(post["hashtags"]), 6)
        self.assertTrue(post["cta"])


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class PublishVerbTest(unittest.TestCase):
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

    def tearDown(self) -> None:
        for chore in self.studio.chores.values():
            chore.join(30)
        self.httpd.shutdown()
        self.httpd.server_close()
        self.fake.__exit__()
        self.tmp.cleanup()

    def call(self, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data else "GET")
        req.add_header("Content-Type", "application/json")
        if data:
            req.add_header("X-Studio", "1")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def test_publish_verb_builds_package_shown_in_detail(self) -> None:
        lib = self.studio.lib
        film = new_film(lib, {"title": "Phim thử", "episodes": 1, "scenes": 2, "chain": False})
        save_episodes(lib, film["id"], [{"title": "Mở màn", "summary": "Mọi chuyện bắt đầu.",
                                         "scenes": [{"shot": "a"}, {"shot": "b"}]}])
        code, body = self.call(f"/api/films/{film['id']}/publish", {"episode": 1})
        self.assertEqual(code, 400, body)                      # no finished episode yet
        self.assertIn("chưa xuất xong", body["error"])

        built = episode_final(Path(self.tmp.name) / "tmpclips")
        final = self.settings.output_dir / f"phim-{film['id']}" / "final"
        final.mkdir(parents=True)
        shutil.copyfile(built / "tap01.mp4", final / "tap01.mp4")
        code, body = self.call(f"/api/films/{film['id']}/publish", {"episode": 1})
        self.assertEqual(code, 200, body)
        deadline = time.time() + 60
        pkg = None
        while time.time() < deadline:
            pkg = self.call(f"/api/films/{film['id']}")[1].get("publish", {}).get("tap01")
            if pkg:
                break
            time.sleep(0.2)
        self.assertIsNotNone(pkg)
        self.assertTrue(pkg["cover_url"].endswith("tap01-cover.jpg"))
        self.assertIn(publish.AI_NOTE, pkg["description"])     # FakeMuse 404s chat -> template
        with urllib.request.urlopen(self.base + pkg["cover_url"], timeout=15) as r:
            self.assertEqual(r.headers["Content-Type"], "image/jpeg")
            self.assertEqual(r.read(2), b"\xff\xd8")


if __name__ == "__main__":
    unittest.main()
