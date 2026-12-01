from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muse_factory import likeness
from muse_factory.characters import new_character
from muse_factory.config import Settings
from muse_factory.films import new_film
from muse_factory.library import Library
from muse_factory.writer import clean_episode


class FakeQC:
    def __init__(self, scores: list[float], up: bool = True) -> None:
        self.scores, self.up, self.calls = scores, up, []

    def available(self) -> bool:
        return self.up

    def score(self, people: dict, frames: list) -> dict:
        self.calls.append((sorted(people), len(frames)))
        return {"refs": {n: len(r) for n, r in people.items()},
                "faces": [{"frame": i, "size": 200, "best": sorted(people)[0], "score": s}
                          for i, s in enumerate(self.scores)]}


class JudgeTest(unittest.TestCase):
    def test_summary_and_judgement(self) -> None:
        s = likeness.summarise({"faces": [{"score": x} for x in (0.1, 0.12, 0.15, 0.16, 0.4)]})
        self.assertEqual((s["faces"], s["median"], s["low"]), (5, 0.15, 0.12))
        self.assertIn("không giống", likeness.judge(s))
        self.assertIsNone(likeness.judge(s, rejected=1))                         # only one re-render
        self.assertIsNone(likeness.judge(likeness.summarise({"faces": [{"score": 0.1}] * 3})))  # too few faces
        self.assertIsNone(likeness.judge(likeness.summarise({"faces": [{"score": 0.3}] * 8})))
        self.assertEqual(likeness.summarise({"faces": []})["median"], None)


class DriftTest(unittest.TestCase):
    def test_mid_clip_swap_is_judged(self) -> None:
        s = likeness.summarise({"faces": [{"frame": i, "score": x}
                                          for i, x in enumerate([0.42] * 4 + [0.12] * 4)]})
        self.assertEqual((s["median"], s["drift"], s["tail"]), (0.42, 0.3, 0.12))
        self.assertIn("đổi giữa cảnh", likeness.judge(s))
        self.assertIsNone(likeness.judge(s, rejected=1))
        self.assertTrue(likeness.is_weak(s))

    def test_best_face_per_frame_and_short_halves(self) -> None:
        faces = [{"frame": 0, "score": 0.1}, {"frame": 0, "score": 0.4}, {"frame": 1, "score": 0.4}]
        s = likeness.summarise({"faces": faces})
        self.assertIsNone(s["drift"])                      # one frame per half is too little
        self.assertEqual(s["tail"], 0.4)

    def test_steady_and_low_faces(self) -> None:
        good = likeness.summarise({"faces": [{"frame": i, "score": 0.42} for i in range(8)]})
        self.assertEqual(good["drift"], 0.0)
        self.assertIsNone(likeness.judge(good))
        self.assertFalse(likeness.is_weak(good))
        low = likeness.summarise({"faces": [{"frame": i, "score": 0.2} for i in range(8)]})
        self.assertIsNone(likeness.judge(low))
        self.assertTrue(likeness.is_weak(low))

    def test_weak_clip_reads_the_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "t01-s000001.mp4"
            clip.write_bytes(b"mp4")
            os.utime(clip, (1000, 1000))
            self.assertFalse(likeness.weak_clip(clip))                    # no sidecar
            sidecar = clip.with_suffix(".face.json")
            sidecar.write_text("not json", encoding="utf-8")
            self.assertFalse(likeness.weak_clip(clip))
            sidecar.write_text(json.dumps({"weak": True}), encoding="utf-8")
            self.assertTrue(likeness.weak_clip(clip))
            os.utime(clip, (sidecar.stat().st_mtime + 60,) * 2)           # re-rendered since: stale
            self.assertFalse(likeness.weak_clip(clip))


class SidecarTest(unittest.TestCase):
    """check_clip end to end with frame sampling stubbed out (no ffmpeg needed)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        lan = new_character(self.lib, "Lan", "", [(b"jpg", ".jpg")])
        film = new_film(self.lib, {"title": "Hẹn", "cast": [lan["id"]], "episodes": 1, "scenes": 1})
        ep = clean_episode({"title": "A", "scenes": [{"shot": "Lan cười", "characters": ["Lan"]}]},
                           {"lan": "Lan"}, 1)
        self.lib.update_film(film["id"], episodes=[ep], script_status="ready")
        clips = root / "out" / f"phim-{film['id']}" / "clips"
        clips.mkdir(parents=True)
        self.clip = clips / f"t01-{ep['scenes'][0]['id']}.mp4"
        self.clip.write_bytes(b"mp4")
        patch = mock.patch.object(likeness, "sample_frames",
                                  lambda clip, folder, **kw: [Path(folder) / f"f{i:03d}.jpg" for i in range(8)])
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def side(self) -> dict:
        return json.loads(self.clip.with_suffix(".face.json").read_text(encoding="utf-8"))

    def test_swap_rejected_once_then_kept_as_weak(self) -> None:
        qc = FakeQC([0.42] * 4 + [0.12] * 4)
        with self.assertRaises(ValueError) as err:
            likeness.check_clip(self.lib, qc, self.clip)
        self.assertIn("đổi giữa cảnh", str(err.exception))
        self.assertEqual((self.side()["rejected"], self.side()["weak"]), (1, False))
        out = likeness.check_clip(self.lib, qc, self.clip)               # budget used: kept, flagged
        self.assertEqual((out["rejected"], out["weak"]), (1, True))
        self.assertTrue(likeness.weak_clip(self.clip))

    def test_steady_good_face_is_not_weak(self) -> None:
        out = likeness.check_clip(self.lib, FakeQC([0.42] * 8), self.clip)
        self.assertEqual((out["weak"], out["median"], out["rejected"]), (False, 0.42, 0))
        self.assertFalse(likeness.weak_clip(self.clip))

    def test_low_but_passing_face_is_weak(self) -> None:
        out = likeness.check_clip(self.lib, FakeQC([0.2] * 8), self.clip)
        self.assertEqual((out["weak"], out["rejected"]), (True, 0))
        self.assertTrue(likeness.weak_clip(self.clip))


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class ScanSizeTest(unittest.TestCase):
    def test_huge_images_are_shrunk_others_keep_their_size(self) -> None:
        """A 16:9 two-shot keeps its faces above MIN_FACE_PX (faceqc rescans big portraits itself)."""
        with tempfile.TemporaryDirectory() as tmp:
            for name, size in (("wide.webp", "2560x1440"), ("big.webp", "1344x1792"), ("small.jpg", "300x400")):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=gray:s={size}",
                                "-frames:v", "1", str(Path(tmp) / name)], check=True)
            for name, want in (("wide.webp", (1920, 1080)), ("big.webp", (1344, 1792)), ("small.jpg", (300, 400))):
                out = Path(tmp) / f"{name}.out.jpg"
                out.write_bytes(likeness._scan_size(Path(tmp) / name))
                probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
                                        "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout
                self.assertEqual(tuple(int(v) for v in probe.strip().split(",")), want)


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class CheckClipTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        lan = new_character(self.lib, "Lan", "", [(b"jpg", ".jpg")])
        film = new_film(self.lib, {"title": "Hẹn", "cast": [lan["id"]], "episodes": 1, "scenes": 2})
        ep = clean_episode({"title": "A", "scenes": [{"shot": "Lan cười", "characters": ["Lan"]},
                                                      {"shot": "Bầu trời", "characters": []}]}, {"lan": "Lan"}, 1)
        self.film = self.lib.update_film(film["id"], episodes=[ep], script_status="ready")
        clips = root / "out" / f"phim-{film['id']}" / "clips"
        clips.mkdir(parents=True)
        self.scenes = ep["scenes"]
        self.clip = clips / f"t01-{self.scenes[0]['id']}.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc=size=320x240:rate=24:duration=2", "-pix_fmt", "yuv420p", str(self.clip)],
                       check=True, capture_output=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_rejects_a_clear_miss_once_then_keeps_the_new_clip(self) -> None:
        qc = FakeQC([0.1] * 6)
        with self.assertRaises(ValueError):
            likeness.check_clip(self.lib, qc, self.clip)
        self.assertEqual(qc.calls[0], (["Lan"], 4))                     # 2 s at 2 fps
        side = json.loads(self.clip.with_suffix(".face.json").read_text(encoding="utf-8"))
        self.assertEqual((side["rejected"], side["median"]), (1, 0.1))
        out = likeness.check_clip(self.lib, qc, self.clip)                # the re-render passes
        self.assertEqual(out["rejected"], 1)

    def test_good_face_passes_and_is_recorded(self) -> None:
        out = likeness.check_clip(self.lib, FakeQC([0.42] * 6), self.clip)
        self.assertEqual((out["faces"], out["median"], out["people"]), (6, 0.42, ["Lan"]))

    def test_skipped_without_people_checker_or_film(self) -> None:
        empty = self.clip.with_name(f"t01-{self.scenes[1]['id']}.mp4")
        shutil.copyfile(self.clip, empty)
        qc = FakeQC([0.1] * 6)
        self.assertIsNone(likeness.check_clip(self.lib, qc, empty))      # nobody in the scene
        self.assertIsNone(likeness.check_clip(self.lib, FakeQC([0.1] * 6, up=False), self.clip))
        other = self.clip.parent.parent.parent / "nhanh" / "clips" / "abc.mp4"
        other.parent.mkdir(parents=True)
        shutil.copyfile(self.clip, other)
        self.assertIsNone(likeness.check_clip(self.lib, qc, other))      # no cast.json: nobody expected
        self.assertEqual(qc.calls, [])

    def test_quick_and_batch_clips_are_checked_from_cast_json(self) -> None:
        lan = next(c for c in self.lib.characters() if c["name"] == "Lan")
        folder = self.clip.parent.parent.parent / "lo-1"
        clip = folder / "clips" / "d001.mp4"
        clip.parent.mkdir(parents=True)
        shutil.copyfile(self.clip, clip)
        likeness.save_cast(folder, {"d001": [lan["id"]], "d002": []})
        likeness.save_cast(folder, {"d003": [lan["id"]]})                # merges, keeps d001
        self.assertEqual(set(json.loads((folder / "cast.json").read_text(encoding="utf-8"))), {"d001", "d003"})
        qc = FakeQC([0.1] * 6)
        with self.assertRaises(ValueError):
            likeness.check_clip(self.lib, qc, clip)
        self.assertEqual(qc.calls[0][0], ["Lan"])

    def test_worse_re_render_is_swapped_for_the_earlier_take(self) -> None:
        first = self.clip.read_bytes()
        with self.assertRaises(ValueError):
            likeness.check_clip(self.lib, FakeQC([0.15] * 6), self.clip)   # clear miss: re-render
        self.assertTrue(likeness.best_path(self.clip).is_file())          # kept while re-rendering
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",     # the worse re-render
                        "color=c=red:size=320x240:rate=24:duration=2", "-pix_fmt", "yuv420p", str(self.clip)],
                       check=True, capture_output=True)
        out = likeness.check_clip(self.lib, FakeQC([0.05] * 6), self.clip)
        self.assertTrue(out["restored"])
        self.assertEqual((out["median"], self.clip.read_bytes()), (0.15, first))
        self.assertFalse(likeness.best_path(self.clip).exists())
        self.assertEqual(likeness.clip_score(self.clip), 0.15)

    def test_better_re_render_is_kept_and_reset_starts_over(self) -> None:
        with self.assertRaises(ValueError):
            likeness.check_clip(self.lib, FakeQC([0.1] * 6), self.clip)
        out = likeness.check_clip(self.lib, FakeQC([0.4] * 6), self.clip)
        self.assertNotIn("restored", out)
        self.assertFalse(likeness.best_path(self.clip).exists())
        likeness.reset_clip(self.clip)
        self.assertIsNone(likeness.clip_score(self.clip))
        with self.assertRaises(ValueError):                              # fresh retry budget
            likeness.check_clip(self.lib, FakeQC([0.1] * 6), self.clip)


if __name__ == "__main__":
    unittest.main()
