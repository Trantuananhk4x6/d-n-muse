from __future__ import annotations

import io
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from muse_factory import remix
from muse_factory.batch import save_media
from muse_factory.client import ApiError
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.media import VideoInfo, probe, require
from muse_factory.studio import Studio

import fake_server
from fake_server import FakeMuse


def make_video(path: Path, seconds: float, size: str = "320x568", tone: int = 440) -> Path:
    subprocess.run([require("ffmpeg"), "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=s={size}:r=30:d={seconds}", "-f", "lavfi", "-i", f"sine=f={tone}:d={seconds}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(path)], check=True)
    return path


def make_image(path: Path) -> Path:
    subprocess.run([require("ffmpeg"), "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=640x640",
                    "-frames:v", "1", str(path)], check=True)
    return path


def project(seconds: float = 60.0, **kw: object) -> dict:
    return {"id": "0000000000", "source": {"file": "source.mp4", "seconds": seconds, "width": 1080, "height": 1920,
                                           "fps": 30.0, "has_audio": True},
            "aspect": "goc", "density": "vua", "script": "", "refs": [], "items": [], "pauses": [], "cuts": [], **kw}


class PlanTest(unittest.TestCase):
    def test_items_are_snapped_sorted_and_never_overlap(self) -> None:
        p = project(refs=[{"tag": "TL1", "id": "m", "kind": "image", "name": "Nồi"}])
        items = remix.clean_items(p, [
            {"at": 10.013, "seconds": 5, "prompt": "b"},
            {"at": 3, "seconds": 4, "prompt": "a TL1"},
            {"at": 12, "seconds": 6, "prompt": "c"},                    # overlaps b: pushed and shortened
            {"at": 14.2, "seconds": 1.0, "prompt": "d"},                # nothing left of it: dropped
            {"at": 58, "seconds": 9, "kind": "asset", "asset": "TL1"},  # cut at the end of the source
            {"at": 30, "seconds": 3, "kind": "asset", "asset": "TL9", "prompt": ""},   # unknown material
            {"at": 20, "seconds": 99, "mode": "insert", "prompt": "intro"},
        ])
        self.assertEqual([i["prompt"] or i["asset"] for i in items], ["a TL1", "b", "c", "intro", "TL1"])
        self.assertEqual(items[0]["refs"], ["TL1"])
        b, c = items[1], items[2]
        self.assertAlmostEqual(b["at"] * 30, round(b["at"] * 30), places=3)       # on the frame grid
        self.assertAlmostEqual(c["at"], b["at"] + b["seconds"], places=3)
        self.assertAlmostEqual(c["seconds"], 18 - c["at"], places=2)
        self.assertEqual(items[3]["seconds"], 10.0)
        self.assertAlmostEqual(items[4]["seconds"], 2.0, places=2)

    def test_timeline_keeps_original_where_a_clip_is_missing(self) -> None:
        p = project(20.0)
        p["items"] = remix.clean_items(p, [{"at": 2, "seconds": 3, "prompt": "a"}, {"at": 8, "seconds": 3, "prompt": "b"},
                                           {"at": 15, "seconds": 5, "mode": "insert", "prompt": "c"}])
        a, b, c = (i["key"] for i in p["items"])
        full = remix.timeline(p, {a, b, c})
        self.assertEqual([x["type"] for x in full], ["source", "cover", "source", "cover", "source", "insert", "source"])
        self.assertAlmostEqual(sum(x["seconds"] for x in full), 25.0, places=2)
        partial = remix.timeline(p, {a})
        self.assertEqual([x["type"] for x in partial], ["source", "cover", "source"])
        self.assertAlmostEqual(sum(x["seconds"] for x in partial), 20.0, places=2)

    def test_plan_answer_and_fallback(self) -> None:
        p = project(40.0, pauses=[(9.6, 10.2), (19.5, 20.1)], script="Câu một. Câu hai. Câu ba.")
        items, title = remix.parse_plan('```json\n{"title": "Nồi inox", "items": [{"at": 10.2, "seconds": 4, '
                                        '"mode": "cover", "kind": "ai", "prompt": "Cận cảnh nồi"}]}\n```', p)
        self.assertEqual((title, items[0]["at"]), ("Nồi inox", 10.2))
        with self.assertRaises(ValueError):
            remix.parse_plan('{"items": []}', p)
        fallback = remix.fallback_plan(p)
        self.assertGreaterEqual(len(fallback), 2)
        self.assertTrue(all(i["at"] >= 3 and i["mode"] == "cover" for i in fallback))
        self.assertIn("pauses lie between", remix.plan_request(p, [0.0, 2.0]))
        self.assertEqual(remix.speech_spans(p), [(0.0, 9.6), (10.2, 19.5), (20.1, 40.0)])

    def test_geometry(self) -> None:
        self.assertEqual(remix.out_size(project()), (1080, 1920))
        p = project()
        p["source"].update(width=3840, height=2160, fps=59.94)
        self.assertEqual((remix.out_size(p), remix.out_fps(p), remix.muse_aspect(p)), ((1920, 1080), 30, "16:9"))
        self.assertEqual(remix.out_size({**p, "aspect": "1:1"}), (1080, 1080))


class AssembleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.s = Settings(api_key="k", output_dir=self.root / "out", db_path=self.root / "out" / "f.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def upload(self, path: Path) -> dict:
        with path.open("rb") as fh:
            return remix.save_source(self.s, path.name, fh, path.stat().st_size)

    def test_source_with_cover_picture_and_inserted_clip(self) -> None:
        p = self.upload(make_video(self.root / "goc.mp4", 12))
        pid = p["id"]
        p = remix.analyse(self.s, pid)
        self.assertEqual(p["status"], "ready")
        self.assertTrue(p["frames"] and (remix.folder(self.s, pid) / "preview.mp4").is_file())
        img = make_image(self.root / "sp.png")
        clip = make_video(self.root / "them.mp4", 4, tone=880)
        with img.open("rb") as fh:
            image_id = save_media(self.s, "sp.png", fh, img.stat().st_size)["id"]
        with clip.open("rb") as fh:
            clip_id = save_media(self.s, "them.mp4", fh, clip.stat().st_size)["id"]
        p = remix.update(self.s, pid, **remix.clean_brief(self.s, {"refs": [{"id": image_id, "name": "Nồi"}, {"id": clip_id}]}))
        self.assertEqual([r["tag"] for r in p["refs"]], ["TL1", "TL2"])
        p = remix.update(self.s, pid, items=remix.clean_items(p, [
            {"at": 2, "seconds": 3, "prompt": "Nồi TL1 trên bếp, TL2", "refs": ["TL1"]},
            {"at": 6, "seconds": 2, "kind": "asset", "asset": "TL1"},
            {"at": 10, "seconds": 3, "kind": "asset", "asset": "TL2", "mode": "insert"},
            {"at": 11, "seconds": 1, "prompt": "chưa dựng được"}]))
        ai = p["items"][0]
        prompt, files = remix.item_prompt(self.s, p, ai)
        self.assertIn("Nồi [图1]", prompt)
        self.assertIn("[视频1]", prompt)
        self.assertEqual(len(files), 2)
        specs = remix.video_specs(self.s, p)
        self.assertEqual([(sp.duration, sp.aspect) for sp in specs], [(5, "9:16"), (5, "9:16")])
        steps: list[str] = []
        done = remix.assemble(self.s, pid, {ai["key"]: make_video(self.root / "ai.mp4", 5, "720x1280")}, steps.append)
        final = remix.folder(self.s, pid) / done["final"]
        info = probe(final)
        self.assertAlmostEqual(info.seconds, 15.0, delta=0.25)       # 12 s source + 3 s inserted
        self.assertTrue(info.has_audio)
        self.assertEqual((info.width, info.height), (320, 568))
        self.assertEqual(remix._dims(img), (640, 640))                # square picture on a tall video: blur-fit path
        self.assertIn("1 cảnh chèn chưa dựng được", done["note"])
        self.assertEqual(done["status"], "done")
        self.assertTrue(steps[-1].startswith("Nối"))
        cached = {f.name: f.stat().st_mtime_ns for f in (remix.folder(self.s, pid) / "pieces").glob("*.mov")}
        time.sleep(1.1)
        again = remix.assemble(self.s, pid, {ai["key"]: self.root / "ai.mp4"})
        self.assertNotEqual(again["final"], done["final"])
        self.assertFalse(final.exists())                              # the previous cut is replaced
        self.assertEqual(cached, {f.name: f.stat().st_mtime_ns for f in (remix.folder(self.s, pid) / "pieces").glob("*.mov")})

    def test_bad_upload_is_refused_and_leaves_nothing(self) -> None:
        with self.assertRaises(FactoryError):
            remix.save_source(self.s, "a.txt", io.BytesIO(b"x"), 1)
        with self.assertRaises(FactoryError):
            remix.save_source(self.s, "a.mp4", io.BytesIO(b"not a video"), 11)
        self.assertEqual(remix.all_projects(self.s), [])


class StudioRemixTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        clip = make_video(self.root / "muse.mp4", 5, "720x1280").read_bytes()
        self.patch = mock.patch.object(fake_server, "MP4", clip)     # Muse "renders" a real, playable clip
        self.patch.start()
        self.fake = FakeMuse()
        self.fake.__enter__()
        self.s = Settings(api_key="k", server=self.fake.url, poll_interval=0.05, output_dir=self.root / "out",
                          db_path=self.root / "out" / "f.db")
        self.studio = Studio(self.s)
        self.studio.verify = lambda _p: VideoInfo(5.0, 720, 1280, True)
        self.studio._capacity = (time.time(), 2)

    def tearDown(self) -> None:
        for run in self.studio.runs.values():
            run.stop.set()
            run.thread.join(10)
        self.fake.__exit__(None, None, None)
        self.patch.stop()
        self.tmp.cleanup()

    def wait(self, pid: str, *statuses: str) -> dict:
        deadline = time.time() + 90
        while time.time() < deadline:
            view = self.studio.remix(pid)
            if view["status"] in statuses:
                return view
            time.sleep(0.2)
        self.fail(f"still {view['status']}: {view.get('step')} {view.get('error')}")

    def test_upload_plan_render_gives_a_final_video(self) -> None:
        src = make_video(self.root / "goc.mp4", 10)
        with src.open("rb") as fh:
            view = self.studio.remix_upload("Bài nói.mp4", fh, src.stat().st_size)
        pid = view["id"]
        view = self.wait(pid, "ready", "failed")
        self.assertEqual(view["status"], "ready")
        self.assertTrue(view["preview_url"].startswith(f"/files/dung-lai/{pid}/"))
        seen: list[int] = []

        def chat(prompt: str, system: str = "", images: list | None = None) -> str:
            seen.append(len(images or []))
            return json.dumps({"title": "Bài nói về nồi", "items": [
                {"at": 3, "seconds": 3, "mode": "cover", "kind": "ai", "title": "Cận nồi", "prompt": "Cận cảnh nồi inox"}]})
        self.studio.slow.chat = chat  # type: ignore[method-assign]
        self.studio.remix_action(pid, "plan", {"script": "Nồi này giữ nhiệt rất lâu.", "density": "it"})
        view = self.wait(pid, "planned")
        self.assertGreater(seen[0], 0)                                # the writer saw frames of the source
        self.assertEqual((view["title"], len(view["items"]), view["items"][0]["status"]), ("Bài nói về nồi", 1, "draft"))
        self.studio.remix_action(pid, "render", {"items": view["items"]})
        view = self.wait(pid, "done", "failed")
        self.assertEqual((view["status"], view["error"]), ("done", None))
        self.assertEqual(view["items"][0]["status"], "done")
        self.assertAlmostEqual(probe(remix.folder(self.s, pid) / view["final"]).seconds, 10.0, delta=0.25)
        self.assertIn("không lời thoại", self.fake.created[0]["prompt"])
        self.assertEqual(self.studio.remixes()["items"][0]["id"], pid)
        self.studio.remix_action(pid, "delete", {})
        self.assertEqual(self.studio.remixes()["items"], [])

    def test_writer_down_still_gives_an_editable_plan(self) -> None:
        src = make_video(self.root / "goc.mp4", 24)
        with src.open("rb") as fh:
            pid = self.studio.remix_upload("goc.mp4", fh, src.stat().st_size)["id"]
        self.wait(pid, "ready")

        def down(prompt: str, system: str = "", images: list | None = None) -> str:
            raise ApiError(0, "down")
        self.studio.slow.chat = down  # type: ignore[method-assign]
        self.studio.remix_action(pid, "plan", {})
        view = self.wait(pid, "planned")
        self.assertTrue(view["items"])
        self.assertIn("cảnh chèn cơ bản", view["note"])


if __name__ == "__main__":
    unittest.main()
