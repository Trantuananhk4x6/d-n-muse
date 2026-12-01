from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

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


class AngleCheckTest(unittest.TestCase):
    def test_drifted_angles_stop_being_face_refs(self) -> None:
        from muse_factory.characters import face_refs
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
            lan = new_character(lib, "Lan", "", [(b"face", ".jpg")])
            folder = lib.char_dir(lan["id"])
            for name in ("goc-chinh-dien.webp", "goc-nghieng-trai.webp"):
                (folder / name).write_bytes(b"x")
            lib.update_character(lan["id"], sheet="goc-chinh-dien.webp", angles=[
                {"view": "chinh-dien", "file": "goc-chinh-dien.webp"},
                {"view": "nghieng-trai", "file": "goc-nghieng-trai.webp"}])
            self.assertEqual(len(face_refs(lib, lib.character(lan["id"]), 3)), 3)
            self.assertNotIn("angle_scores", likeness.check_angles(lib, FakeQC([0.5], up=False), lan["id"]))
            out = likeness.check_angles(lib, FakeQC([0.5, 0.08]), lan["id"])
            self.assertEqual(out["angle_scores"], {"goc-chinh-dien.webp": 0.5, "goc-nghieng-trai.webp": 0.08})
            refs = [Path(r).name for r in face_refs(lib, out, 3)]
            self.assertEqual(refs, ["photo1.jpg", "goc-chinh-dien.webp"])       # the drifted side view is out


class CropTest(unittest.TestCase):
    def test_crops_made_once_and_skipped_when_down_or_faceless(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
            lan = new_character(lib, "Lan", "", [(b"face", ".jpg"), (b"cat", ".png")])

            class QC(FakeQC):
                def crop(self, photo: Path) -> bytes | None:
                    self.calls.append(photo.name)
                    return b"CROP" if photo.read_bytes() == b"face" else None
            down = QC([], up=False)
            self.assertNotIn("faces", likeness.crop_faces(lib, down, lan["id"]))
            qc = QC([])
            out = likeness.crop_faces(lib, qc, lan["id"])
            self.assertEqual(out["faces"], {"photo1.jpg": "mat-photo1.jpg", "photo2.png": ""})
            self.assertEqual((lib.char_dir(lan["id"]) / "mat-photo1.jpg").read_bytes(), b"CROP")
            likeness.crop_faces(lib, qc, lan["id"])
            self.assertEqual(qc.calls, ["photo1.jpg", "photo2.png"])           # each photo checked once


if __name__ == "__main__":
    unittest.main()
