from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from muse_factory.runner import continuity_prompt
from muse_factory.samples import SampleLibrary, aspect_of, plan_segments, remake_specs


class PlanTest(unittest.TestCase):
    def test_segments_end_on_shot_changes_and_stay_under_10s(self) -> None:
        segs = plan_segments(31.0, cuts=[3.0, 8.5, 12.0, 19.5, 27.0])
        self.assertEqual(segs[0], (0.0, 8.5))
        self.assertTrue(all(b - a <= 10.0 for a, b in segs))
        self.assertEqual(segs[-1][1], 31.0)
        # from 8.5 the next cut must be >= 12.5 (min 4 s) and <= 18.5: none -> hard cut at 18.5
        self.assertEqual([round(b, 1) for _, b in segs], [8.5, 18.5, 27.0, 31.0])

    def test_long_take_is_split_every_10s_and_slivers_fold_in(self) -> None:
        self.assertEqual(plan_segments(20.4, cuts=[]), [(0.0, 10.0), (10.0, 20.4)])
        self.assertEqual(plan_segments(6.0, cuts=[2.0]), [(0.0, 6.0)])

    def test_aspect(self) -> None:
        self.assertEqual(aspect_of(576, 1024), "9:16")
        self.assertEqual(aspect_of(1920, 1080), "16:9")
        self.assertEqual(aspect_of(1000, 1000), "1:1")


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class AnalyseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.lib = SampleLibrary(self.root)
        # 3 visually different shots (red 5s, blue 7s, green 6s) = 18 s, vertical, with audio
        src = self.root / "ref.mp4"
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "color=c=red:s=360x640:d=5:r=24",
             "-f", "lavfi", "-i", "color=c=blue:s=360x640:d=7:r=24",
             "-f", "lavfi", "-i", "color=c=green:s=360x640:d=6:r=24",
             "-f", "lavfi", "-i", "sine=f=440:d=18",
             "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]", "-map", "[v]", "-map", "3:a",
             "-pix_fmt", "yuv420p", "-shortest", str(src)], check=True, capture_output=True)
        self.src = src

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_upload_analyse_and_remake(self) -> None:
        folder = self.lib.new_folder("Drama tổng tài", "Ánh sáng lạnh, cận mặt nhiều")
        data = self.src.read_bytes()
        sample = self.lib.add_sample(folder["id"], "Mẫu số 1.mp4", io.BytesIO(data), len(data))
        out = self.lib.analyse(folder["id"], sample["id"])
        self.assertEqual(out["status"], "ready")
        self.assertEqual(out["aspect"], "9:16")
        self.assertEqual(out["shots"], 3)
        self.assertEqual([round(s["end"]) for s in out["segments"]], [5, 12, 18])
        sdir = self.lib.sample_dir(folder["id"], sample["id"])
        self.assertTrue((sdir / "thumb.jpg").is_file() and (sdir / "sheet.jpg").is_file())
        self.assertIn("Ánh sáng lạnh", self.lib.style_text(folder["id"]))
        self.assertEqual(len(self.lib.style_segments(folder["id"])), 3)
        shots = self.lib.follow_segments(folder["id"])               # shot list a film can follow
        self.assertEqual([round(sec) for _p, sec in shots], [5, 7, 6])
        self.assertTrue(all(Path(p).is_file() for p, _sec in shots))

        face = self.root / "lan.jpg"
        face.write_bytes(b"jpg")
        specs = remake_specs(self.lib, folder["id"], sample["id"], [("Lan", "áo trắng", (str(face),))],
                             "Thay cô gái bằng Lan", keep_dialogue=True, chain=True)
        self.assertEqual([s.job_id for s in specs], ["d001", "d002", "d003"])
        first, second = specs[0], specs[1]
        self.assertEqual(first.images[-1].replace("\\", "/").split("/")[-1], "seg001.mp4")
        self.assertIn("[图1]", first.prompt)              # face is image 1 in the first segment
        self.assertEqual((second.after, second.chain), ("d001", True))
        self.assertIn("KHOÁ NHÂN VẬT Lan: giống hệt chủ thể trong [图2],", second.prompt)
        self.assertIn("trang phục cố định: áo trắng", second.prompt)
        self.assertIn("THAY NGƯỜI", second.prompt)   # the sample's own face must not win
        self.assertIn("chủ thể trong [图1]", continuity_prompt(second.prompt, has_frame=False))
        self.assertEqual({s.group for s in specs}, {"ban-moi"})
        self.assertEqual(specs[1].duration, 7)

    def test_rejects_non_video(self) -> None:
        folder = self.lib.new_folder("x")
        with self.assertRaises(Exception):
            self.lib.add_sample(folder["id"], "a.exe", io.BytesIO(b"x"), 1)


if __name__ == "__main__":
    unittest.main()
