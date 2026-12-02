"""Songs with a singer: lyrics, tone-aware melody, pitch correction, vocal mix, MV singer prompts."""
from __future__ import annotations

import array
import json
import math
import shutil
import tempfile
import unittest
import wave
from pathlib import Path

from muse_factory import audio, beatvideo, lyrics, music, vocal
from muse_factory.errors import FactoryError
from test_sound import FakeChat

HAS_FFMPEG = bool(shutil.which("ffmpeg"))
SCORE = {"title": "Hè", "style": "pop", "bpm": 100, "key": 0, "minor": False, "seed": 3, "sections": [
    {"name": "Mở đầu", "bars": 4, "level": "low", "chords": ["C", "G"]},
    {"name": "Phiên khúc", "bars": 8, "level": "mid", "chords": ["C", "Am", "F", "G"]},
    {"name": "Điệp khúc", "bars": 4, "level": "high", "chords": ["F", "G", "C", "C"]},
    {"name": "Phiên khúc", "bars": 4, "level": "mid", "chords": ["C", "Am"]},
    {"name": "Điệp khúc", "bars": 4, "level": "high", "chords": ["F", "G", "C", "C"]},
    {"name": "Kết", "bars": 2, "level": "low", "chords": ["C"]}]}
LYRICS = """Sân trường chiều nay nắng vàng rơi
Bạn bè ngồi đây kể chuyện đời
Ngày mai mỗi đứa một phương trời
Nhớ nhau mãi nhé đừng buông lơi

Hè ơi xin đừng vội qua
Giữ giùm ta những ngày xa"""


def sung_wav(path: Path, notes: list[dict], cents_off: float, seconds: float) -> Path:
    """A synthetic singer: each note a slightly detuned tone with vibrato."""
    sr = 44100
    buf = [0.0] * int(seconds * sr)
    for n in notes:
        f = vocal.hz(n["midi"]) * 2 ** (cents_off / 1200)
        a, length, ph = int(n["t"] * sr), int(n["d"] * sr), 0.0
        for i in range(min(length, len(buf) - a)):
            ph += 2 * math.pi * f * (1 + 0.003 * math.sin(2 * math.pi * 5.5 * i / sr)) / sr
            env = min(1.0, i / 400, (length - i) / 400)
            buf[a + i] += env * (0.4 * math.sin(ph) + 0.15 * math.sin(2 * ph))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(array.array("h", [int(x * 32000) for x in buf]).tobytes())
    return path


class LyricsTest(unittest.TestCase):
    def test_tones_and_syllables(self) -> None:
        self.assertEqual([lyrics.tone(w) for w in ("ta", "bà", "má", "hỏi", "ngã", "nặng", "Ước")],
                         ["ngang", "huyen", "sac", "hoi", "nga", "nang", "sac"])
        self.assertEqual(lyrics.syllables("Hè ơi, xin đừng vội qua!"), ["Hè", "ơi", "xin", "đừng", "vội", "qua"])
        self.assertEqual(lyrics.clean_line('1. "Nắng vàng" rơi...'), "Nắng vàng rơi")

    def test_intro_and_outro_stay_instrumental_and_choruses_share_words(self) -> None:
        self.assertEqual(lyrics.sung_sections(SCORE), [1, 2, 3, 4])
        sections = lyrics.from_text(LYRICS, SCORE)
        self.assertEqual(sections[0], [])
        self.assertEqual(sections[-1], [])
        self.assertEqual(len(sections[1]), 4)                       # 8 bars = 4 two-bar lines
        self.assertEqual(sections[2], ["Hè ơi xin đừng vội qua", "Giữ giùm ta những ngày xa"])
        self.assertEqual(sections[4], sections[2])                  # the second chorus repeats the first
        with self.assertRaises(FactoryError):
            lyrics.from_text("  \n ", SCORE)

    def test_choruses_get_the_chorus_paragraph_whatever_the_form(self) -> None:
        score = {**SCORE, "sections": [SCORE["sections"][0], SCORE["sections"][2], SCORE["sections"][1],
                                       SCORE["sections"][2], SCORE["sections"][5]]}       # intro, chorus, verse, chorus, outro
        out = lyrics.from_text(LYRICS, score)
        self.assertEqual(out[1][0], "Hè ơi xin đừng vội qua")
        self.assertEqual(out[2][0], "Sân trường chiều nay nắng vàng rơi")
        twice = "A b c d\n\nE f g h\n\nA b c d"                                         # a repeated paragraph = chorus
        self.assertEqual(lyrics.from_text(twice, SCORE)[2], ["A b c d", "A b c d"])

    def test_a_chorus_only_form_gets_a_verse(self) -> None:
        short = {**SCORE, "sections": [SCORE["sections"][0], {**SCORE["sections"][2], "bars": 8}, SCORE["sections"][5]]}
        fixed = lyrics.ensure_verse(short)
        self.assertEqual([(s["level"], s["bars"]) for s in fixed["sections"]], [("low", 4), ("mid", 4), ("high", 4), ("low", 2)])
        self.assertIs(lyrics.ensure_verse(SCORE), SCORE)

    def test_writer_json_is_cleaned_and_missing_chorus_borrowed(self) -> None:
        raw = {"sections": [{"i": 1, "lines": ["một hai ba bốn năm sáu", "bảy tám chín mười", "a", "b", "c extra"]},
                            {"i": 2, "lines": ["Hè ơi hè ơi", "nắng ơi"]}, {"i": 3, "lines": "dòng một\ndòng hai"}]}
        out = lyrics.clean_sections(raw, SCORE)
        self.assertEqual(len(out[1]), 4)
        self.assertEqual(out[4], out[2])                            # chorus 2 had no words: borrows chorus 1
        self.assertEqual(out[3], ["dòng một", "dòng hai"])
        self.assertEqual(out[0], [])

    def test_writer_failure_gives_hummed_lines_and_a_warning(self) -> None:
        sections, warning = lyrics.write(FakeChat(fail=True), SCORE, "mùa hè")
        self.assertTrue(warning)
        self.assertTrue(all(sections[i] for i in lyrics.sung_sections(SCORE)))
        sections, warning = lyrics.write(FakeChat([json.dumps({"sections": [{"i": 2, "lines": ["Hè ơi xin đừng vội qua"]}]})]),
                                         SCORE, "mùa hè")
        self.assertEqual((warning, sections[2][0]), ("", "Hè ơi xin đừng vội qua"))

    def test_melody_one_note_per_word_in_range_and_repeatable(self) -> None:
        sections = lyrics.from_text(LYRICS, SCORE)
        lines = lyrics.melody(SCORE, sections, "nu")
        self.assertEqual(len(lines), 4 + 2 + 2 + 2)
        bar = 240 / SCORE["bpm"]
        for ln in lines:
            self.assertEqual([n["syl"] for n in ln["notes"]], lyrics.syllables(ln["text"]))
            self.assertAlmostEqual(ln["end"] - ln["start"], 2 * bar, places=2)
            self.assertTrue(all(ln["start"] <= n["t"] and n["t"] + n["d"] <= ln["end"] + 1e-6 for n in ln["notes"]))
            self.assertTrue(all(55 <= n["midi"] <= 84 for n in ln["notes"]))
            self.assertTrue(all(b["t"] > a["t"] for a, b in zip(ln["notes"], ln["notes"][1:])))
        first, second = [ln for ln in lines if ln["text"].startswith("Hè ơi")]
        self.assertEqual([n["midi"] for n in first["notes"]], [n["midi"] for n in second["notes"]])
        low = lyrics.melody(SCORE, sections, "nam")
        self.assertLess(sum(n["midi"] for n in low[0]["notes"]), sum(n["midi"] for n in lines[0]["notes"]))
        self.assertEqual(lyrics.lines_between(lines, lines[1]["start"], lines[1]["end"])[0]["text"], lines[1]["text"])
        cues = lyrics.cues(lines[:2], origin=lines[0]["start"])
        self.assertLess(cues[0][0], 0.01)
        self.assertLessEqual(cues[0][1], cues[1][0] + 0.5)


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class VocalTest(unittest.TestCase):
    def test_off_key_singer_is_tuned_to_the_melody(self) -> None:
        sections = lyrics.from_text(LYRICS, SCORE)
        notes = [n for ln in lyrics.melody(SCORE, sections)[:2] for n in ln["notes"]]
        seconds = notes[-1]["t"] + 1.0
        with tempfile.TemporaryDirectory() as tmp:
            src = sung_wav(Path(tmp) / "hat.wav", notes, 30, seconds)
            pcs = vocal.scale_pcs(0, lyrics.scale_of(SCORE))
            plan = vocal.tune_plan(audio.decode(src, vocal.RATE, "", seconds + 1), notes, pcs, 1.0)
            self.assertGreaterEqual(len(plan), len(notes) - 1)
            segs = vocal.tile(plan, seconds)
            self.assertAlmostEqual(segs[0][0], 0.0)
            self.assertAlmostEqual(segs[-1][1], seconds)
            self.assertTrue(all(abs(a[1] - b[0]) < 1e-9 for a, b in zip(segs, segs[1:])))
            out = vocal.tune(src, Path(tmp) / "chinh.wav", seconds, 1.0, notes=notes, pcs=pcs)
            self.assertAlmostEqual(audio.seconds_of(out), seconds, delta=0.05)
            tuned = audio.decode(out, vocal.RATE, "", seconds + 1)
            errors = [abs(vocal.cents(f, vocal.hz(n["midi"]))) for n in notes
                      if (f := vocal.span_pitch(tuned, n["t"], n["t"] + n["d"]))]
            self.assertLess(sorted(errors)[len(errors) // 2], 12)            # 30 cents off -> in tune
            snapped = vocal.snap_plan(audio.decode(src, vocal.RATE, "", seconds + 1), seconds, pcs, 1.0)
            self.assertTrue(snapped and all(0.95 < r < 1.0 for _a, _b, r in snapped))

    def test_song_with_singer_composes_records_and_mixes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = music.MusicLibrary(Path(tmp))
            track = music.new_song(lib, "", "pop", 30, sing=True, voice="nu", lyrics_text=LYRICS)
            self.assertTrue(track["brief"].startswith("Bài hát theo lời"))
            done = music.compose(lib, FakeChat(fail=True), track["id"])
            self.assertEqual(done["status"], "ready")
            self.assertTrue(done["score"]["vocal"])
            self.assertTrue(done["lines"])
            self.assertTrue((lib.dir(track["id"]) / music.GUIDE).is_file())
            notes = [n for ln in done["lines"] for n in ln["notes"]]
            take = sung_wav(Path(tmp) / "take.wav", [{**n, "t": n["t"] + 0.5} for n in notes], -30, done["seconds"] + 0.5)
            with take.open("rb") as fh:
                saved = music.save_take(lib, track["id"], "thu-am.wav", fh, take.stat().st_size, 0.5, "chuan")
            self.assertEqual(saved["vocal"]["status"], "working")
            sung = music.sing(lib, track["id"])
            self.assertEqual(sung["vocal"]["status"], "ready", sung["vocal"])
            self.assertTrue(sung["vocal"]["aligned"])
            self.assertLess(abs(sung["vocal"]["auto_shift"]), 0.03)              # the take was already on time
            mix = music.sung_file(lib, sung)
            self.assertAlmostEqual(audio.seconds_of(mix), done["seconds"], delta=0.3)
            self.assertIsNotNone(music.dry_file(lib, sung))
            again = music.set_lyrics(lib, track["id"], "Một hai ba bốn năm sáu\nBảy tám chín mười mười một", "nam")
            self.assertEqual((again["voice"], again["vocal"]["status"]), ("nam", "ready"))   # re-tuned to the new tune
            music.drop_vocal(lib, track["id"])
            self.assertIsNone(music.sung_file(lib, lib.track(track["id"])))
            with take.open("rb") as fh, self.assertRaises(FactoryError):
                music.save_take(lib, track["id"], "x.exe", fh, 10, 0, "vua")


class SingerSpecsTest(unittest.TestCase):
    def test_sung_shots_sing_their_words_and_the_rest_are_instrumental(self) -> None:
        sections = lyrics.from_text(LYRICS, SCORE)
        lines = lyrics.melody(SCORE, sections)
        bar = 240 / SCORE["bpm"]
        shots = [{"i": 1, "start": 0.0, "end": 4 * bar, "level": "low", "section": "Mở đầu"},
                 {"i": 2, "start": 4 * bar, "end": 6 * bar, "level": "mid", "section": "Phiên khúc"}]
        self.assertEqual(beatvideo.sung_words(lines, shots[0]), "")
        self.assertEqual(beatvideo.sung_words(lines, shots[1]), lines[0]["text"])
        with tempfile.TemporaryDirectory() as tmp:
            calls: list = []
            real = audio.cut
            audio.cut = lambda src, dest, start, seconds, fade=0.0: calls.append((src.name, round(start, 2))) or dest
            try:
                project = {"singer": "muse", "cast": ["Lan"], "voice": "nu", "bpm": SCORE["bpm"]}
                specs = beatvideo.mv_specs(project, shots, ["intro", "verse"], [], "", Path(tmp) / "nhac.m4a",
                                           Path(tmp), "9:16", True, lines=lines, singer_ref=Path(tmp) / "giai-dieu.m4a")
            finally:
                audio.cut = real
        self.assertIn("NHẠC DẠO", specs[0].prompt)
        self.assertIn("CA SĨ HÁT: Lan", specs[1].prompt)
        self.assertIn(lines[0]["text"], specs[1].prompt)
        self.assertEqual(calls, [("nhac.m4a", 0.0), ("giai-dieu.m4a", round(4 * bar, 2))])
        self.assertIn("HÁT NHÉP", beatvideo.singer_line("Lan", "a b", "voice", "Giọng nữ", 100))


class FaceLockTest(unittest.TestCase):
    """Music / voice videos start shots with people from a face-checked still (khoá mặt)."""

    def test_targets_are_shots_that_show_the_cast(self) -> None:
        sections = lyrics.from_text(LYRICS, SCORE)
        lines = lyrics.melody(SCORE, sections)
        bar = 240 / SCORE["bpm"]
        shots = [{"i": 1, "start": 0.0, "end": 4 * bar}, {"i": 2, "start": 4 * bar, "end": 6 * bar},
                 {"i": 3, "start": 0.0, "end": 1.0}]
        texts = ["Phố đêm vắng, đèn vàng", "Cận mặt Lan nhìn mưa", "Minh và lan đạp xe"]
        self.assertEqual(beatvideo.mv_face_targets(shots, texts, ["Lan", "Minh"], None, ""), {2: ["Lan"], 3: ["Lan", "Minh"]})
        sung = beatvideo.mv_face_targets(shots, ["Phố đêm", "Cảnh mưa rơi", "x"], ["Lan"], lines, "muse")
        self.assertEqual(sung, {2: ["Lan"]})                                     # the singer, while singing
        self.assertEqual(beatvideo.named("Lananh cười", ["Lan"]), [])

    def test_voice_pieces_reanchor_every_few_pieces(self) -> None:
        self.assertEqual(beatvideo.voice_anchors(11, True), [1, 6, 11])
        self.assertEqual(beatvideo.voice_anchors(3, False), [1, 2, 3])

    def test_specs_start_from_the_still_and_number_faces_after_it(self) -> None:
        people = [("Lan", "", ("mat-1.jpg", "mat-2.jpg"), "nguoi")]
        shots = [{"i": 1, "start": 0.0, "end": 3.0, "level": "mid", "section": ""},
                 {"i": 2, "start": 3.0, "end": 6.0, "level": "mid", "section": ""}]
        with tempfile.TemporaryDirectory() as tmp:
            real = audio.cut
            audio.cut = lambda src, dest, start, seconds, fade=0.0: dest
            try:
                specs = beatvideo.mv_specs({"bpm": 100}, shots, ["Lan đi", "Lan ngồi"], people, "", Path(tmp) / "nhac.m4a",
                                           Path(tmp), "9:16", True, keyframes={2: Path(tmp) / "khung.webp"})
                pieces = [(0.0, 4.0), (4.0, 8.0), (8.0, 12.0)]
                voice = beatvideo.voice_specs(pieces, ["a", "b", "c"], Path(tmp) / "g.m4a", Path(tmp), "Lan", "quán cà phê",
                                              people, "", "9:16", True, keyframes={1: Path(tmp) / "k1.webp"})
            finally:
                audio.cut = real
        self.assertNotIn("KHUNG MỞ ĐẦU", specs[0].prompt)
        self.assertIn("[图1][图2]", specs[0].prompt)
        self.assertIn("KHUNG MỞ ĐẦU", specs[1].prompt)
        self.assertIn("[图2][图3]", specs[1].prompt)                             # faces after the still
        self.assertEqual([Path(x).name for x in specs[1].images], ["nhac-002.m4a", "khung.webp", "mat-1.jpg", "mat-2.jpg"])
        self.assertEqual([Path(x).name for x in voice[0].images], ["giong-001.m4a", "k1.webp", "mat-1.jpg", "mat-2.jpg"])
        self.assertEqual((voice[0].chain, voice[1].chain, voice[1].after), (False, True, "p001"))
        self.assertIn("[图2][图3]", voice[1].prompt)                             # [图1] = the chained frame

    def test_drifted_still_is_redrawn_and_the_best_kept(self) -> None:
        from test_characters import fake_muse_images
        client = fake_muse_images()
        scores = iter([0.2, 0.31, 0.25])
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "khung" / "002.webp"
            face = Path(tmp) / "mat.jpg"
            face.write_bytes(b"jpeg")
            path, score = beatvideo.draw_keyframe(client, "Lan cười", [("Lan", "", (str(face),), "nguoi")], "", "9:16",
                                                  dest, score=lambda img: next(scores), poll=lambda s: None)
            self.assertEqual((path, score), (dest, 0.31))
            self.assertIn(b"task2", dest.read_bytes())                          # the second (best) drawing
            self.assertEqual(sorted(p.name for p in dest.parent.iterdir()), ["002.webp"])
            self.assertIn("KHOÁ", client.create_image.call_args.args[0])
            client = fake_muse_images()
            _path, score = beatvideo.draw_keyframe(client, "x", [], "", "9:16", Path(tmp) / "k.webp", score=lambda img: None,
                                                   poll=lambda s: None)
            self.assertEqual((score, client.create_image.call_count), (None, 1))  # checker down: one drawing

    def test_every_still_copies_the_anchor_look(self) -> None:
        from test_characters import fake_muse_images
        jobs = {1: ("a", [("Lan",)]), 2: ("b", [("Lan",), ("Minh",)]), 3: ("c", [("Minh",), ("Lan",)])}
        self.assertEqual(beatvideo.pick_anchor(jobs), 2)                       # most people, earliest
        self.assertIsNone(beatvideo.pick_anchor({}))
        client = fake_muse_images()
        with tempfile.TemporaryDirectory() as tmp:
            face, look = Path(tmp) / "mat.jpg", Path(tmp) / "khung.webp"
            face.write_bytes(b"jpeg")
            look.write_bytes(b"webp")
            beatvideo.draw_keyframe(client, "Lan cười", [("Lan", "", (str(face),), "nguoi")], "", "9:16",
                                    Path(tmp) / "k.webp", anchor=(look, ["Lan", "Minh"]), poll=lambda s: None)
            prompt, refs, _aspect = client.create_image.call_args.args
            self.assertEqual(len(refs), 2)                                        # face, then the anchor still
            self.assertIn("NGOẠI HÌNH CỐ ĐỊNH CẢ VIDEO: Lan giữ y nguyên", prompt)
            self.assertIn("như trong [图2]", prompt)
            beatvideo.draw_keyframe(client, "x", [("Hoa", "", (str(face),), "nguoi")], "", "9:16", Path(tmp) / "h.webp",
                                    anchor=(look, ["Lan"]), poll=lambda s: None)
            self.assertNotIn("NGOẠI HÌNH CỐ ĐỊNH", client.create_image.call_args.args[0])   # not in the anchor


class AlignTest(unittest.TestCase):
    def test_a_late_or_early_take_is_found_against_the_melody(self) -> None:
        notes = [n for ln in lyrics.melody(SCORE, lyrics.from_text(LYRICS, SCORE)) for n in ln["notes"]]
        seconds = notes[-1]["t"] + 1.5
        with tempfile.TemporaryDirectory() as tmp:
            for late in (0.0, 0.15, -0.1):
                src = sung_wav(Path(tmp) / "a.wav", [{**n, "t": n["t"] + late} for n in notes], 0, seconds)
                found = vocal.auto_offset(audio.decode(src, vocal.RATE, "", seconds + 1), notes)
                self.assertAlmostEqual(found, late, delta=0.025)
        self.assertEqual(vocal.auto_offset(array.array("h", [0] * 20000), notes), 0.0)   # silence: unsure


if __name__ == "__main__":
    unittest.main()
