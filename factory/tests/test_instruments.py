from __future__ import annotations

import array
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muse_factory import instruments, synth


def tone(dest: Path, hz: float, seconds: float = 1.0) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={hz}:duration={seconds}:sample_rate=44100", "-ac", "2", str(dest)],
                   check=True, capture_output=True)


def zero_crossings_hz(sound: tuple[float, ...]) -> float:
    body = sound[1000:9000]
    crossings = sum(1 for a, b in zip(body, body[1:]) if a <= 0 < b)
    return crossings / (len(body) / synth.SR)


class NoteNameTest(unittest.TestCase):
    def test_note_names_in_sample_files(self) -> None:
        self.assertEqual(instruments.note_midi("UR1_C4_mf_RR1.wav"), 60)
        self.assertEqual(instruments.note_midi("VlnEns_susVib_F#3_v1.wav"), 54)
        self.assertEqual(instruments.note_midi("b2_mf_1.wav"), 47)            # lower-case note
        self.assertEqual(instruments.note_midi("KSHarp_A2_mf.wav"), 45)       # "Harp" is not a note
        with self.assertRaises(ValueError):
            instruments.note_midi("Clap_rr1.wav")

    def test_every_pitched_file_names_a_note(self) -> None:
        for kind, (_repo, _folder, names) in instruments.PITCHED.items():
            for name in names:
                self.assertGreater(instruments.note_midi(name), 20, (kind, name))


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class InstallTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "nhac-cu"
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(instruments.setup, None)

    def fake_fetch(self, url: str, dest: Path) -> None:
        # a "recording" of A3 for the strings set (named A2: the VSCO octave), a click for drums
        tone(dest, 220.0 if "Violin" in url else 1000.0, 1.0)

    def test_install_then_synth_plays_the_recordings(self) -> None:
        pack = {"violins": ("vsco", "Strings/Violin Section/susVib", ("VlnEns_susVib_A2_v1.wav",))}
        hits = {"snare": ("vcsl", "Membranophones/Snare", ("Snare_v1.wav",))}
        with mock.patch.object(instruments, "PITCHED", pack), mock.patch.object(instruments, "HITS", hits):
            instruments.setup(self.root)
            self.assertFalse(instruments.ready())
            self.assertEqual(synth.note("strings", 57, 2000), synth._note("strings", 57, 2000, False))
            seen: list[tuple[int, int]] = []
            data = instruments.install(self.root, lambda done, total: seen.append((done, total)), self.fake_fetch)
        self.assertEqual(seen[-1], (2, 2))
        self.assertEqual(data["pitched"]["violins"][0][0], 57)       # named A2 + the measured octave = A3
        self.assertTrue(instruments.ready())
        self.assertFalse((self.root / "_tai").exists())
        real = synth.note("strings", 57, 12000)                      # A3 from the recording itself
        self.assertAlmostEqual(zero_crossings_hz(real), 220.0, delta=6)
        up = synth.note("strings", 64, 12000)                        # E4 = the recording resampled up a fifth
        self.assertAlmostEqual(zero_crossings_hz(up), 220.0 * 2 ** (7 / 12), delta=8)
        self.assertEqual(len(up), 12000)
        self.assertAlmostEqual(up[-1], 0.0, places=3)                 # released, no click
        self.assertEqual(len(synth.drum("snare")), int(instruments.HIT_SECONDS["snare"] * synth.SR))   # the hit, room tail cut
        self.assertEqual(len(synth.drum("timpani")), len(synth._drum("tom", 0, False)))   # stand-in

    def test_install_resumes_without_downloading_again(self) -> None:
        pack = {"piano": ("vsco", "Keys/Upright Nr1", ("UR1_A3_mf_RR1.wav",))}
        calls: list[str] = []

        def fetch(url: str, dest: Path) -> None:
            calls.append(url)
            tone(dest, 220.0)
        with mock.patch.object(instruments, "PITCHED", pack), mock.patch.object(instruments, "HITS", {}):
            instruments.install(self.root, fetch=fetch)
            instruments.install(self.root, fetch=fetch)
        self.assertEqual(len(calls), 1)
        self.assertIn("Upright%20Nr1", calls[0])                     # spaces quoted in the URL


class ArrangementTest(unittest.TestCase):
    def test_chords_change_with_the_smallest_moves(self) -> None:
        c = synth.voicing(0, (0, 4, 7))
        g = synth.lead_voicing(c, 7, (0, 4, 7))
        self.assertEqual(sorted(m % 12 for m in g), [2, 7, 11])            # still G major
        self.assertLessEqual(sum(abs(a - b) for a, b in zip(g, c)), 3)    # G stays, C->B, E->D

    def test_melody_is_singable_and_comes_home(self) -> None:
        import random
        bars = [{0, 4, 7}, {7, 11, 2}, {9, 0, 4}, {5, 9, 0}] * 2         # I V vi IV in C
        line = synth.phrase_melody(random.Random(5), synth.SCALES["major"], 0, bars, 76, busy=True)
        self.assertEqual(line[-1][2] % 12, 0)                              # ends on the tonic
        for at, _length, m in line:                                        # strong beats on chord tones
            if at % 4 in (0, 2):
                self.assertIn(m % 12, bars[int(at // 4)], (at, m))
        leaps = [abs(b[2] - a[2]) for a, b in zip(line, line[1:])]
        self.assertLessEqual(max(leaps), 9)                                # no wild jumps
        self.assertTrue(all(62 <= m <= 91 for _a, _l, m in line))          # stays in the lead's range
        again = synth.phrase_melody(random.Random(5), synth.SCALES["major"], 0, bars, 76, busy=True)
        self.assertEqual(line, again)                                      # a chorus sings the same line

    def test_hall_impulse_has_unit_energy(self) -> None:
        import wave
        with tempfile.TemporaryDirectory() as tmp:
            path = synth.reverb_ir(Path(tmp) / "hall.wav", seconds=0.5)
            with wave.open(str(path)) as w:
                self.assertEqual((w.getnchannels(), w.getframerate()), (2, synth.SR))
                data = array.array("h", w.readframes(w.getnframes()))
        left = [x / 32767 for x in data[0::2]]
        self.assertAlmostEqual(sum(x * x for x in left), 1.0, delta=0.02)


class StylesTest(unittest.TestCase):
    def test_new_styles_render_without_the_recordings(self) -> None:
        instruments.setup(None)
        from muse_factory import music
        for style in ("dangian", "piano"):
            score = music.normalize_score(music.fallback_score("thử", style, 20, 3), style, 20, 3)
            with tempfile.TemporaryDirectory() as tmp:
                stems, seconds = synth.render_stems(score, Path(tmp))
            self.assertIn("keys", stems)
            self.assertNotIn("drums", stems) if style == "piano" else self.assertIn("drums", stems)
            self.assertGreater(seconds, 15)
        self.assertEqual(music.guess_style("nhạc dân ca đàn tranh quê hương"), "dangian")


if __name__ == "__main__":
    unittest.main()
