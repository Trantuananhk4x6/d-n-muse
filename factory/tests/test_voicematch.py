from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from muse_factory import voicematch as vm


def voice(path: Path, hz: int, video: bool = False) -> Path:
    """A buzzy 'voice' (pulse train with harmonics) at `hz`, optionally inside a short clip."""
    src = ["-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=16000:duration=3,"
                                f"aeval=sgn(val(0))*0.5"]
    vid = ["-f", "lavfi", "-i", "color=gray:s=64x64:d=3"] if video else []
    subprocess.run(["ffmpeg", "-v", "error", "-y", *vid, *src, *(["-shortest", "-c:v", "libx264"] if video else []),
                    str(path)], check=True)
    return path


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class VoiceMatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_pitch_and_ratio(self) -> None:
        self.assertAlmostEqual(vm.median_pitch(voice(self.root / "a.wav", 100)), 100, delta=4)
        self.assertAlmostEqual(vm.median_pitch(voice(self.root / "b.wav", 160)), 160, delta=6)
        self.assertEqual(vm.shift_ratio(100, 130), 0.769)
        self.assertIsNone(vm.shift_ratio(100, 104))                   # close enough: untouched
        self.assertEqual(vm.shift_ratio(100, 200), 0.75)              # capped
        self.assertIsNone(vm.shift_ratio(None, 130))

    def test_lines_move_to_their_speakers_reference_pitch(self) -> None:
        real = voice(self.root / "real.wav", 100)
        clips = [voice(self.root / f"c{i}.mp4", 130, video=True) for i in range(3)]
        scenes = [{"speaker": "Nhâm", "dialogue": "Chào bạn"}, {"speaker": "Lan", "dialogue": "Chào anh"},
                  {"speaker": "Nhâm", "dialogue": ""}]
        refs = {"Nhâm": real}
        out = vm.match_clips(scenes, clips, lambda sc, _clip: refs.get(sc["speaker"]))
        self.assertNotEqual(out[0], clips[0])
        self.assertAlmostEqual(vm.median_pitch(out[0]), 100, delta=8)
        self.assertEqual(out[1:], clips[1:])                          # no reference / no line: untouched
        again = vm.match_clips(scenes, clips, lambda sc, _clip: refs.get(sc["speaker"]))   # cached
        self.assertEqual(again[0].stat().st_mtime, out[0].stat().st_mtime)

    def test_film_target_is_the_characters_voice_and_skips_the_pilot_line(self) -> None:
        from muse_factory import films
        from muse_factory.characters import new_character, set_voice
        from muse_factory.config import Settings
        from muse_factory.library import Library
        lib = Library(Settings(api_key="k", output_dir=self.root / "out", db_path=self.root / "f.db"))
        nham = new_character(lib, "Nhâm", "", [(b"x", ".jpg")])
        set_voice(lib, nham["id"], voice(self.root / "real.wav", 100).read_bytes(), ".wav")
        film = films.new_film(lib, {"title": "U", "cast": [nham["id"]], "episodes": 1, "scenes": 1})
        film["voices"] = {"lan": {"from": "t01-s000001"}}
        target = films._voice_target(lib, film)
        self.assertEqual(target({"speaker": "Nhâm"}, Path("t01-s000002.mp4")).name, "giong.wav")
        self.assertIsNone(target({"speaker": "Lan"}, Path("t01-s000001.mp4")))   # the pilot is the reference


if __name__ == "__main__":
    unittest.main()
