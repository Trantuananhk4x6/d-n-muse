"""Music library, AI composer + synth, beat analysis, music video and voice video."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from muse_factory import audio, beatvideo, music, synth
from muse_factory.client import ApiError
from muse_factory.errors import FactoryError

HAS_FFMPEG = bool(shutil.which("ffmpeg"))


class FakeChat:
    def __init__(self, answers: list[str] | None = None, fail: bool = False) -> None:
        self.answers, self.fail, self.prompts = list(answers or []), fail, []

    def chat(self, prompt: str, system: str = "", images=None) -> str:
        self.prompts.append(prompt)
        if self.fail:
            raise ApiError(503, "busy")
        return self.answers.pop(0) if self.answers else "{}"


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True, capture_output=True)


class ScoreTest(unittest.TestCase):
    def test_writer_score_is_clamped_and_fitted_to_the_length(self) -> None:
        raw = {"title": "Sáng", "bpm": 300, "key": "F#", "minor": False, "sections": [
            {"name": "Mở đầu", "bars": 4, "level": "low", "chords": ["F#", "C#", "D#m", "B"]},
            {"name": "Điệp khúc", "bars": 8, "level": "high", "chords": ["B", "C#"]},
            {"name": "Kết", "bars": 4, "level": "low", "chords": ["F#"]}]}
        score = music.normalize_score(raw, "pop", 90, seed=1)
        self.assertEqual(score["bpm"], 110)                                # outside 98-122: middle
        self.assertEqual(score["key"], 6)
        bars = sum(s["bars"] for s in score["sections"])
        self.assertAlmostEqual(bars * 240 / 110, 90 - synth.TAIL, delta=2 * 240 / 110 + 0.1)
        self.assertEqual(score["sections"][0]["name"], "Mở đầu")           # intro and outro kept
        self.assertEqual(score["sections"][-1]["name"], "Kết")

    def test_no_high_section_or_failed_writer_falls_back(self) -> None:
        flat = {"bpm": 100, "sections": [{"bars": 8, "level": "mid"}, {"bars": 8, "level": "low"}]}
        self.assertTrue(any(s["level"] == "high" for s in music.normalize_score(flat, "pop", 60, 2)["sections"]))
        score, warning = music.plan_score(FakeChat(fail=True), "nhạc buồn chia tay", "", 60, 3)
        self.assertEqual(score["style"], "ballad")                          # guessed from the brief
        self.assertIn("khung bài chuẩn", warning)
        ok = json.dumps({"style": "edm", "bpm": 126, "key": "A", "minor": True, "sections": [
            {"bars": 8, "level": "low", "chords": ["Am"]}, {"bars": 8, "level": "high", "chords": ["F", "G"]}]})
        score, warning = music.plan_score(FakeChat([ok]), "quẩy", "", 45, 4)
        self.assertEqual((score["style"], score["bpm"], warning), ("edm", 126, ""))

    def test_chords_and_grid(self) -> None:
        self.assertEqual(synth.parse_chord("F#m7", 0, False), (6, (0, 3, 7, 10)))
        self.assertEqual(synth.parse_chord("Bb", 0, False), (10, (0, 4, 7)))
        self.assertEqual(synth.parse_chord("vi", 0, False), (9, (0, 3, 7)))          # Am in C
        self.assertEqual(synth.parse_chord("??", 2, True), (2, (0, 3, 7)))
        grid = music.score_grid({"bpm": 120, "sections": [{"bars": 2, "level": "low"}, {"bars": 2, "level": "high"}]})
        self.assertEqual(grid["bars"], [0.0, 2.0, 4.0, 6.0])
        self.assertEqual([s["start"] for s in grid["sections"]], [0.0, 4.0])
        self.assertEqual(grid["seconds"], 8 + synth.TAIL)


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class ComposeAndAnalyseTest(unittest.TestCase):
    def test_composed_song_is_mastered_and_its_beat_is_found_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = music.MusicLibrary(Path(tmp))
            track = music.new_song(lib, "nhạc edm sôi động", "edm", 20)
            done = music.compose(lib, FakeChat(fail=True), track["id"])
            self.assertEqual(done["status"], "ready")
            path = lib.file(done)
            self.assertGreater(audio.seconds_of(path), 15)
            found = audio.analyse(path)                                   # the analyser hears our own tempo
            self.assertAlmostEqual(found["bpm"], done["bpm"], delta=1.5)
            self.assertFalse((lib.dir(track["id"]) / "stems").exists())
            with self.assertRaises(FactoryError):
                music.new_song(lib, "  ", "", 60)

    def test_upload_is_analysed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            click = root / "click.wav"   # 100 BPM click track, 12 s
            ffmpeg("-f", "lavfi", "-i", "sine=f=1000:d=0.03,apad=pad_dur=0.57", "-af", "aloop=loop=19:size=26460",
                   "-ar", "44100", "-t", "12", str(click))
            lib = music.MusicLibrary(root / "out")
            with click.open("rb") as fh:
                track = lib.add_upload("Bài của tôi.wav", fh, click.stat().st_size)
            self.assertEqual(track["name"], "Bài của tôi")
            ready = lib.analyse(track["id"])
            self.assertAlmostEqual(ready["bpm"], 100, delta=2)
            with self.assertRaises(FactoryError):
                lib.add_upload("x.exe", None, 10)


class SpeechTest(unittest.TestCase):
    def test_pieces_cut_in_pauses_and_cover_everything(self) -> None:
        gaps = [(3.0, 3.6), (6.5, 7.1), (12.0, 12.4), (19.6, 20.0)]
        pieces = audio.speech_pieces(24.0, gaps)
        self.assertEqual(pieces[0], (0.0, 6.8))
        for (a, b), (c, _d) in zip(pieces, pieces[1:]):
            self.assertEqual(b, c)                                         # back to back, no gap
        self.assertTrue(all(b - a <= audio.PIECE_MAX for a, b in pieces))
        self.assertEqual(pieces[-1][1], 24.0)
        long = audio.speech_pieces(30.0, [])                               # no pause at all: even cuts
        self.assertTrue(all(b - a <= audio.PIECE_MAX for a, b in long))
        self.assertEqual(audio.speech_pieces(5.0, []), [(0.0, 5.0)])

    def test_transcript_is_spread_by_time(self) -> None:
        lines = beatvideo.assign_lines([(0, 4), (4, 8)], "Xin chào các bạn. Hôm nay mình nấu phở.")
        self.assertEqual(lines, ["Xin chào các bạn.", "Hôm nay mình nấu phở."])
        self.assertEqual(beatvideo.assign_lines([(0, 4)], ""), [""])


class CutPlanTest(unittest.TestCase):
    grid = {"seconds": 64.0, "bpm": 120.0, "bars": [i * 2.0 for i in range(32)],
            "levels": [0.1] * 8 + [0.95] * 16 + [0.1] * 8,
            "sections": [{"start": 0, "end": 16, "level": "low", "energy": 0.1, "name": "Mở đầu"},
                         {"start": 16, "end": 48, "level": "high", "energy": 0.95, "name": "Cao trào"},
                         {"start": 48, "end": 64, "level": "low", "energy": 0.1, "name": "Kết"}]}

    def test_shots_on_bars_short_in_the_chorus_long_when_calm(self) -> None:
        shots = beatvideo.cut_plan(self.grid, "vua")
        bars = set(self.grid["bars"]) | {64.0}
        self.assertTrue(all(s["start"] in bars and s["end"] in bars for s in shots))
        self.assertTrue(all(s["end"] - s["start"] <= beatvideo.SHOT_MAX for s in shots))
        calm = [s["end"] - s["start"] for s in shots if s["level"] == "low"]
        big = [s["end"] - s["start"] for s in shots if s["level"] == "high"]
        self.assertGreater(sum(calm) / len(calm), 1.4 * sum(big) / len(big))   # calm shots clearly longer
        self.assertFalse(any(s["start"] < 16 < s["end"] or s["start"] < 48 < s["end"] for s in shots))   # no section crossing
        self.assertEqual([s["i"] for s in shots], list(range(1, len(shots) + 1)))

    def test_range_and_clip_cap(self) -> None:
        shots = beatvideo.cut_plan(self.grid, "nhanh", start=15.3, end=40)
        self.assertEqual((shots[0]["start"], shots[-1]["end"]), (16.0, 40))
        capped = beatvideo.cut_plan(self.grid, "nhanh", max_clips=8)
        self.assertLessEqual(len(capped), 8)


class SpecsTest(unittest.TestCase):
    def test_music_and_voice_specs_number_their_references(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shots = [{"i": 1, "start": 0.0, "end": 4.0, "level": "high", "section": "Cao trào", "energy": 0.9}]
            people = [("Lan", "", (str(root / "lan.jpg"),))]
            specs = beatvideo.mv_specs({"bpm": 120, "sing": True}, shots, ["Lan nhảy dưới mưa"], people, "mat",
                                       root / "song.m4a", root / "refs", "9:16", rhythm=False)
            self.assertEqual((specs[0].job_id, specs[0].duration, specs[0].images), ("c001", 5, (str(root / "lan.jpg"),)))
            self.assertIn("KHOÁ GƯƠNG MẶT Lan: gương mặt giống hệt gương mặt trong [图1]", specs[0].prompt)
            self.assertIn("CHỈ lấy khuôn mặt", specs[0].prompt)                      # face-only swap
            calls = []
            real_cut = audio.cut
            audio.cut = lambda src, dest, a, s, fade=0.0: calls.append((a, s)) or dest   # type: ignore[assignment]
            try:
                voice = beatvideo.voice_specs([(0.0, 3.5), (3.5, 8.0)], ["Chào", "bạn"], root / "v.m4a", root / "refs",
                                              "Lan", "Quán cà phê", people, "", "9:16", chain=True)
            finally:
                audio.cut = real_cut
            self.assertEqual(calls, [(0.0, 3.5), (3.5, 4.5)])
            self.assertEqual((voice[1].after, voice[1].chain, voice[1].duration), ("p001", True, 5))
            self.assertIn("[图2]", voice[1].prompt)                                  # [图1] = chained frame
            self.assertIn('Lời: "bạn"', voice[1].prompt)
            self.assertTrue(voice[0].images[0].endswith("giong-001.m4a"))


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class AssembleTest(unittest.TestCase):
    def test_clips_are_cut_to_their_spans_and_laid_on_the_sound(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clips = []
            for n, color in enumerate(("red", "blue")):
                clip = root / f"c{n}.mp4"
                ffmpeg("-f", "lavfi", "-i", f"color=c={color}:size=360x640:rate=24:duration=5", "-pix_fmt", "yuv420p", str(clip))
                clips.append(clip)
            song = root / "song.wav"
            ffmpeg("-f", "lavfi", "-i", "sine=f=440:d=10", str(song))
            dest = root / "final" / "video.mp4"
            beatvideo.assemble([clips[0], None, clips[1]], [(1.0, 3.0), (3.0, 4.5), (4.5, 7.5)], song, dest,
                               "9:16", skip_head=True)
            info = audio.seconds_of(dest)
            self.assertAlmostEqual(info, 6.5, delta=0.1)                     # exactly the spans
            self.assertFalse(any((dest.parent / ".beat").glob("*.mp4")))


if __name__ == "__main__":
    unittest.main()
