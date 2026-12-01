"""QC on real ffmpeg-made clips. Skipped without ffmpeg."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from muse_factory.qc import analyse, check


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True, capture_output=True)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class QcTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def path(self, name: str) -> Path:
        return self.root / name

    def test_normal_clip_passes(self) -> None:
        clip = self.path("ok.mp4")
        ff("-f", "lavfi", "-i", "testsrc=size=360x640:rate=24:duration=3",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-pix_fmt", "yuv420p", "-shortest", str(clip))
        info = check(clip)
        self.assertAlmostEqual(info.seconds, 3.0, delta=0.2)
        report = analyse(clip)
        self.assertTrue(report["has_audio"])
        self.assertIsNotNone(report["mean_db"])
        self.assertLess(report["black_ratio"], 0.1)
        self.assertLess(report["frozen_ratio"], 0.1)
        self.assertEqual((report["width"], report["height"]), (360, 640))

    def test_black_clip_fails(self) -> None:
        clip = self.path("black.mp4")
        ff("-f", "lavfi", "-i", "color=c=black:s=360x640:r=24:d=3", "-pix_fmt", "yuv420p", str(clip))
        self.assertGreater(analyse(clip)["black_ratio"], 0.9)
        with self.assertRaisesRegex(ValueError, "đen"):
            check(clip)

    def test_still_image_fails_as_frozen(self) -> None:
        still = self.path("still.png")
        ff("-f", "lavfi", "-i", "testsrc=size=360x640:rate=1:duration=1", "-frames:v", "1", str(still))
        clip = self.path("frozen.mp4")
        ff("-loop", "1", "-i", str(still), "-t", "3", "-r", "24", "-pix_fmt", "yuv420p", str(clip))
        self.assertGreater(analyse(clip)["frozen_ratio"], 0.85)
        with self.assertRaisesRegex(ValueError, "đứng hình"):
            check(clip)

    def test_too_short_fails(self) -> None:
        clip = self.path("short.mp4")
        ff("-f", "lavfi", "-i", "testsrc=size=360x640:rate=24:duration=1", "-pix_fmt", "yuv420p", str(clip))
        with self.assertRaisesRegex(ValueError, "chỉ dài 1.0 giây"):
            check(clip)

    def test_frozen_head_still_passes(self) -> None:
        clip = self.path("head.mp4")
        ff("-f", "lavfi", "-i", "testsrc=size=360x640:rate=24:duration=2.4",
           "-vf", "tpad=start_duration=0.6:start_mode=clone", "-pix_fmt", "yuv420p", str(clip))
        report = analyse(clip)
        self.assertAlmostEqual(report["frozen_ratio"], 0.2, delta=0.08)
        self.assertAlmostEqual(check(clip).seconds, 3.0, delta=0.2)

    def test_silent_clip_passes_and_reports_no_audio(self) -> None:
        clip = self.path("silent.mp4")
        ff("-f", "lavfi", "-i", "testsrc=size=360x640:rate=24:duration=3", "-pix_fmt", "yuv420p", str(clip))
        report = analyse(clip)
        self.assertFalse(report["has_audio"])
        self.assertIsNone(report["mean_db"])
        self.assertFalse(check(clip).has_audio)

    def test_garbage_raises(self) -> None:
        bad = self.path("bad.mp4")
        bad.write_bytes(b"not a video at all")
        with self.assertRaises(ValueError):
            check(bad)


if __name__ == "__main__":
    unittest.main()
