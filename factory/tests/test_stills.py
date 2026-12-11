from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from muse_factory import films, stills
from muse_factory.config import Settings
from muse_factory.films import new_film, produce_episode
from muse_factory.jobs import JobSpec
from muse_factory.library import Library
from muse_factory.media import probe
from muse_factory.store import DONE, JobRow
from muse_factory.writer import clean_episode
from test_films import make_clip


class MotionTest(unittest.TestCase):
    def test_the_scene_camera_picks_the_move(self) -> None:
        self.assertEqual(stills.motion_for({"camera": "đẩy vào chậm"}, 0), "in")
        self.assertEqual(stills.motion_for({"camera": "kéo ra"}, 0), "out")
        self.assertEqual(stills.motion_for({"camera": "cẩu lên"}, 0), "up")
        self.assertEqual(stills.motion_for({"camera": "máy tĩnh", "camera_note": "lia theo xe"}, 0), "right")
        self.assertEqual(stills.motion_for({"camera": "lia ngang"}, 1), "left")   # pans alternate
        self.assertEqual(stills.motion_for({"camera": "máy tĩnh"}, 0), "gentle")  # never a frozen picture
        self.assertEqual(stills.motion_for({}, 0), "gentle")


def make_picture(path: Path, size: str = "1024x1024") -> Path:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}",
                    "-frames:v", "1", str(path)], check=True, capture_output=True)
    return path


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class StillClipTest(unittest.TestCase):
    def test_picture_fills_the_frame_moves_and_has_a_silent_track(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = make_picture(root / "k.png")
            for aspect, size in (("9:16", (720, 1280)), ("16:9", (1280, 720))):
                clip = stills.still_clip(image, root / f"{aspect[0]}.mp4", 3, aspect, "left")
                info = probe(clip)
                self.assertEqual((info.width, info.height), size)
                self.assertAlmostEqual(info.seconds, 3, delta=0.1)
                self.assertTrue(info.has_audio)
            mtime = clip.stat().st_mtime
            self.assertEqual(stills.still_clip(image, clip, 3, "16:9", "left"), clip)
            self.assertEqual(clip.stat().st_mtime, mtime)              # cached until the picture changes
            with self.assertRaises(ValueError):
                stills.still_clip(image, root / "x.mp4", 3, "9:16", "spin")

    def test_no_keyframe_no_clip(self) -> None:
        self.assertIsNone(stills.scene_clip(None, {}, 0, "9:16", Path("."), "t01-s000000"))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class PhotoFilmTest(unittest.TestCase):
    """Phim từ ảnh: with post.stills on, a scene with no finished clip uses its keyframe in motion."""

    def test_missing_video_becomes_the_moving_keyframe_only_when_switched_on(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
            film = new_film(lib, {"title": "Ảnh", "episodes": 1, "scenes": 2})
            ep = clean_episode({"title": "Một", "scenes": [
                {"shot": "a", "speaker": "Lan", "dialogue": "Chào anh", "camera": "đẩy vào chậm"},
                {"shot": "b", "camera": "lia ngang", "duration": 5}]}, {"lan": "Lan"}, 1)
            kf_dir = lib.film_dir(film["id"]) / "keyframes"
            kf_dir.mkdir(parents=True)
            make_picture(kf_dir / "k2.png", "720x1280")
            ep["scenes"][1]["keyframe"] = "k2.png"
            film = lib.update_film(film["id"], episodes=[ep])
            batch = root / "out" / "phim-x"
            (batch / "clips").mkdir(parents=True)
            first = films.base_job(1, ep["scenes"][0])
            clip = make_clip(batch / "clips" / f"{first}.mp4")
            rows = {first: JobRow("phim-x", first, JobSpec(first, "p", "9:16", 10), DONE, None, None, 1, 0,
                                  None, str(clip), 2.0)}
            final = batch / "final"
            self.assertIsNone(produce_episode(lib, film, rows, 1, final))     # off: the episode waits for video
            film = lib.update_film(film["id"], post={**films.POST_DEFAULTS, "stills": True, "upscale": False})
            out = produce_episode(lib, film, rows, 1, final)
            self.assertIsNotNone(out)
            still = batch / "clips" / "anh" / f"{films.base_job(1, ep['scenes'][1])}-left-5s.mp4"
            self.assertTrue(still.is_file())                                    # scene 2 = its keyframe, panning
            self.assertGreater(probe(out).seconds, 5.5)
            self.assertIn("Chào anh", (final / "tap01.srt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
