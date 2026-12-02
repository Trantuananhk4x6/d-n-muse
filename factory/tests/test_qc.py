"""QC on real ffmpeg-made clips. Skipped without ffmpeg."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muse_factory import qc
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

    def test_clean_clip_reports_noise_flicker_and_cuts(self) -> None:
        clip = self.path("clean.mp4")
        ff("-f", "lavfi", "-i", "testsrc2=size=360x640:rate=24:duration=3", "-pix_fmt", "yuv420p", str(clip))
        report = analyse(clip)
        self.assertLess(report["noise"], qc.NOISE_LIMIT / 5)
        self.assertEqual(report["flicker"], 0.0)
        self.assertEqual(report["cuts"], 0)
        check(clip)

    def test_light_grain_passes(self) -> None:
        clip = self.path("grain.mp4")
        ff("-f", "lavfi", "-i", "testsrc2=size=360x640:rate=24:duration=3",
           "-vf", "noise=alls=20:allf=t", "-pix_fmt", "yuv420p", str(clip))
        check(clip)

    def test_noisy_clip_fails(self) -> None:
        clip = self.path("noisy.mp4")
        ff("-f", "lavfi", "-i", "testsrc2=size=360x640:rate=24:duration=3",
           "-vf", "noise=alls=60:allf=t", "-pix_fmt", "yuv420p", str(clip))
        self.assertGreater(analyse(clip)["noise"], qc.NOISE_LIMIT)
        with self.assertRaisesRegex(ValueError, "nhiễu"):
            check(clip)

    def test_flickering_clip_fails_and_is_not_counted_as_cuts(self) -> None:
        clip = self.path("flicker.mp4")
        ff("-f", "lavfi", "-i", "testsrc2=size=360x640:rate=24:duration=3",
           "-vf", "eq=brightness='if(lt(mod(n,4),2),-0.3,0.1)':eval=frame", "-pix_fmt", "yuv420p", str(clip))
        report = analyse(clip)
        self.assertGreater(report["flicker"], qc.FLICKER_LIMIT)
        self.assertEqual(report["cuts"], 0)
        with self.assertRaisesRegex(ValueError, "nhấp nháy"):
            check(clip)

    def test_gentle_light_change_passes(self) -> None:
        clip = self.path("slow.mp4")
        ff("-f", "lavfi", "-i", "testsrc2=size=360x640:rate=24:duration=3",
           "-vf", "eq=brightness='0.05*sin(n*0.3)':eval=frame", "-pix_fmt", "yuv420p", str(clip))
        self.assertEqual(analyse(clip)["flicker"], 0.0)
        check(clip)

    def _cuts(self, parts: int) -> Path:
        sources = ["testsrc2=size=360x640:rate=24:duration=1", "color=c=red:s=360x640:r=24:d=1",
                   "smptebars=size=360x640:rate=24:duration=1"][:parts]
        args: list[str] = []
        for src in sources:
            args += ["-f", "lavfi", "-i", src]
        clip = self.path(f"cuts{parts}.mp4")
        inputs = "".join(f"[{i}]" for i in range(parts))
        ff(*args, "-filter_complex", f"{inputs}concat=n={parts}:v=1[v]", "-map", "[v]",
           "-pix_fmt", "yuv420p", str(clip))
        return clip

    def test_one_inner_cut_is_tolerated(self) -> None:
        clip = self._cuts(2)
        self.assertEqual(analyse(clip)["cuts"], 1)
        check(clip)

    def test_two_inner_cuts_fail(self) -> None:
        clip = self._cuts(3)
        self.assertEqual(analyse(clip)["cuts"], 2)
        with self.assertRaisesRegex(ValueError, "nhảy hình"):
            check(clip)

    def test_prompt_asking_for_b_roll_keeps_its_cuts(self) -> None:
        clip = self._cuts(3)
        info = check(clip, cuts_ok=True)               # podcast + B-roll: the cuts are the brief
        self.assertGreater(info.seconds, 2.0)
        self.assertFalse(qc.flawed_clip(clip))
        self.assertTrue(qc.wants_cuts("phong cách luxury podcast kết hợp B-Roll minh họa cao cấp"))
        self.assertTrue(qc.wants_cuts("a quick montage of the city"))
        for calm in ("Một cảnh liền mạch, không nhiều cảnh rời rạc", "không cắt cảnh đột ngột",
                     "không có B-roll", "no montage", "Méo ngủ bên cửa sổ", ""):
            self.assertFalse(qc.wants_cuts(calm), calm)

    def test_soft_flaw_rejects_once_then_keeps_the_clip_flagged(self) -> None:
        """Noise/flicker/cut limits are uncalibrated on real Muse clips: re-render a job once,
        then keep it (quota) but flag it so the next scene does not chain from it."""
        clip = self._cuts(3)
        self.assertFalse(qc.flawed_clip(clip))
        with self.assertRaisesRegex(ValueError, "nhảy hình"):
            check(clip)                                    # first render of the job: rejected
        info = check(clip)                                 # the re-render has the same flaw: kept
        self.assertGreater(info.seconds, 2.0)
        self.assertTrue(qc.flawed_clip(clip))
        sidecar = clip.with_suffix(".qc.json")
        os.utime(clip, (sidecar.stat().st_mtime + 60,) * 2)  # re-rendered again since: sidecar stale
        self.assertFalse(qc.flawed_clip(clip))

    def test_missing_filters_skip_the_new_metrics(self) -> None:
        clip = self.path("ok2.mp4")
        ff("-f", "lavfi", "-i", "testsrc2=size=360x640:rate=24:duration=3", "-pix_fmt", "yuv420p", str(clip))
        with mock.patch.object(qc, "_filters", lambda _ffmpeg: frozenset({"blackdetect", "freezedetect"})):
            report = analyse(clip)
        self.assertEqual((report["noise"], report["flicker"], report["cuts"]), (None, None, None))

    def test_garbage_raises(self) -> None:
        bad = self.path("bad.mp4")
        bad.write_bytes(b"not a video at all")
        with self.assertRaises(ValueError):
            check(bad)


if __name__ == "__main__":
    unittest.main()
