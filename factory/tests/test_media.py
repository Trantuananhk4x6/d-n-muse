"""Real ffmpeg round trips: make clips, clean, join, finish. Skipped without ffmpeg."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muse_factory.media import (CTA_HOLD, MAX_EASE, MAX_TRIM_SHARE, MIN_KEEP, TAIL_SECONDS, ClipStats, match_head, tail_clip, assemble, clip_stats, color_offsets, concat_files,
                                ease_bounds, finish_video, freeze_bounds, join_clips, normalize_clip, probe,
                                trim_bounds, write_srt)


def stats(yuv: tuple[float, float, float] = (100.0, 128.0, 128.0), seconds: float = 3.0,
          motion: tuple[float, ...] = (), freeze: tuple[float, float] = (0.0, 0.0)) -> ClipStats:
    return ClipStats(seconds, 24.0, motion, yuv, freeze)


class EaseBoundsTest(unittest.TestCase):
    def test_ramp_in_head(self) -> None:
        # 6 still frames then steady motion: smoothing reaches the limit (0.35 x 6) at frame 6
        self.assertEqual(ease_bounds([0.0] * 6 + [6.0] * 66, 24), (0.25, 0.0))

    def test_slow_tail(self) -> None:
        # last 12 frames crawl; frame 60 still averages with frame 59 -> 11 frames trimmed
        self.assertEqual(ease_bounds([6.0] * 60 + [0.5] * 12, 24), (0.0, round(11 / 24, 3)))

    def test_calm_clip_untouched(self) -> None:
        self.assertEqual(ease_bounds([0.5] * 72, 24), (0.0, 0.0))
        self.assertEqual(ease_bounds([0.0] * 10 + [0.6] * 62, 24), (0.0, 0.0))

    def test_short_or_bad_input(self) -> None:
        self.assertEqual(ease_bounds([0.0] * 5 + [6.0] * 15, 24), (0.0, 0.0))
        self.assertEqual(ease_bounds([], 24), (0.0, 0.0))
        self.assertEqual(ease_bounds([0.0] * 6 + [6.0] * 66, 0), (0.0, 0.0))

    def test_capped_at_max_ease(self) -> None:
        head, tail = ease_bounds([0.0] * 40 + [6.0] * 80 + [0.0] * 40, 24)
        self.assertEqual((head, tail), (MAX_EASE, MAX_EASE))


class TrimBoundsTest(unittest.TestCase):
    ramp = (0.0,) * 20 + (6.0,) * 220         # 10 s at 24 fps, ease head capped at 0.75 s

    def test_max_of_freeze_and_ease(self) -> None:
        self.assertEqual(trim_bounds(stats(seconds=10, motion=self.ramp, freeze=(0.2, 0.5))), (0.75, 0.5))
        self.assertEqual(trim_bounds(stats(seconds=10, motion=self.ramp, freeze=(1.0, 0.0))), (1.0, 0.0))

    def test_slow_ending_kept_before_a_cut(self) -> None:
        slow_end = (6.0,) * 220 + (0.0,) * 20
        self.assertEqual(trim_bounds(stats(seconds=10, motion=slow_end)), (0.0, 0.75))
        self.assertEqual(trim_bounds(stats(seconds=10, motion=slow_end), ease_tail=False), (0.0, 0.0))

    def test_trim_budget_keeps_shots_on_screen(self) -> None:
        # at most 20 % of a clip, and never below MIN_KEEP (3 s) on screen
        self.assertEqual(trim_bounds(stats(seconds=10, freeze=(1.2, 1.2))), (1.0, 1.0))
        self.assertEqual(trim_bounds(stats(seconds=4, freeze=(0.6, 0.6))), (0.4, 0.4))
        self.assertEqual(trim_bounds(stats(seconds=3, freeze=(0.5, 0.5))), (0.0, 0.0))
        for st in (stats(seconds=5, motion=self.ramp[:120], freeze=(1.2, 1.2)), stats(seconds=2, freeze=(0.5, 0.5))):
            head, tail = trim_bounds(st)
            self.assertGreaterEqual(st.seconds - head - tail, min(st.seconds, MIN_KEEP) - 1e-9)
            self.assertLessEqual(head + tail, st.seconds * MAX_TRIM_SHARE + 1e-9)


class ColorOffsetsTest(unittest.TestCase):
    def test_pulled_toward_group_median_and_capped(self) -> None:
        clips = [stats((100.0, 110.0, 128.0)), stats((110.0, 128.0, 128.0)), stats((130.0, 128.0, 140.0)),
                 stats((60.0, 100.0, 100.0))]
        out = color_offsets(clips, ["a", "a", "a", "b"])
        self.assertEqual(out[0], (7.0, 6.0, 0.0))      # dY 10*0.7, dU 18*0.7 capped at 6
        self.assertIsNone(out[1])                      # it is the median
        self.assertEqual(out[2], (-12.0, 0.0, -6.0))   # dY -14 capped at -12, dV -8.4 capped at -6
        self.assertIsNone(out[3])                      # alone in its location

    def test_tiny_shift_and_empty_group(self) -> None:
        pair = [stats((100.0, 128.0, 128.0)), stats((102.0, 128.0, 128.0))]
        self.assertEqual(color_offsets(pair, ["a", "a"]), [None, None])   # dY 1.4 is below the 1.5 floor
        far = [stats((60.0, 128.0, 128.0)), stats((120.0, 128.0, 128.0))]
        self.assertEqual(color_offsets(far, ["", ""]), [None, None])
        self.assertEqual(color_offsets([], []), [])


def video_seconds(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout
    return float(out.strip())


def stream_fields(path: Path) -> dict[str, str]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=profile,pix_fmt", "-of", "default=nw=1", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return dict(line.split("=", 1) for line in out.strip().splitlines())


def make_clip(path: Path, size: str, seconds: float, audio: bool, hold: float = 0.0) -> None:
    """testsrc moves every frame; `hold` adds a frozen copy of the first/last frame (like Muse)."""
    vf = f"tpad=start_duration={hold}:start_mode=clone:stop_duration={hold}:stop_mode=clone" if hold else "null"
    args = ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", f"testsrc=size={size}:rate=24:duration={seconds}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds + 2 * hold}"]
    args += ["-vf", vf, "-pix_fmt", "yuv420p", "-shortest" if audio else "-y", str(path)]
    subprocess.run(args, check=True, capture_output=True)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class MediaTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "Phim của Lan's"
        (self.root / "clips").mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def clip(self, name: str, seconds: float = 2, audio: bool = True, size: str = "720x1280",
             hold: float = 0.0) -> Path:
        path = self.root / "clips" / f"{name}.mp4"
        make_clip(path, size, seconds, audio, hold)
        return path

    def test_tail_clip_is_the_last_seconds_without_sound_or_freeze(self) -> None:
        src = self.clip("a", seconds=6, hold=0.6)        # Muse-like frozen ending
        out = tail_clip(src, self.root / "frames" / "a.tail.mp4")
        info = probe(out)
        self.assertFalse(info.has_audio)
        self.assertAlmostEqual(info.seconds, TAIL_SECONDS, delta=0.15)
        self.assertLessEqual(info.width, 720)

    def test_match_head_skips_a_replayed_beat(self) -> None:
        # the next clip replays the last 0.5 s of the previous one before moving on
        long = self.clip("long", seconds=8, audio=False, size="320x568")
        prev, nxt = self.root / "clips" / "prev.mp4", self.root / "clips" / "next.mp4"
        for dest, start, length in ((prev, 0, 4), (nxt, 3.5, 4)):
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", str(start), "-t", str(length), "-i", str(long),
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(dest)], check=True, capture_output=True)
        skip = match_head(prev, probe(prev).seconds, nxt, 24)
        self.assertAlmostEqual(skip, 0.5 - 1 / 24, delta=0.1)
        # a clip that already starts right after the last frame is left alone
        self.assertEqual(match_head(prev, probe(prev).seconds, self.clip("other", seconds=3, audio=False), 24), 0.0)

    def test_cut_join_mixed_sizes_and_missing_audio(self) -> None:
        a, b = self.clip("a"), self.clip("b", audio=False, size="704x1248")
        out = join_clips([a, b], self.root / "final" / "g.mp4", "9:16", transition="cut")
        info = probe(out)
        self.assertEqual((info.width, info.height), (720, 1280))
        self.assertTrue(info.has_audio)
        self.assertAlmostEqual(info.seconds, 4.0, delta=0.15)

    def test_keeps_24fps_and_trims_frozen_frames(self) -> None:
        held = self.clip("held", seconds=3, hold=0.6)
        head, tail = freeze_bounds(held, probe(held).seconds)
        self.assertAlmostEqual(head, 0.6, delta=0.15)
        self.assertAlmostEqual(tail, 0.6, delta=0.15)
        out, _ = assemble([held, self.clip("x")], self.root / "final" / "f.mp4", "9:16", transition="cut")
        info = probe(out)
        self.assertAlmostEqual(info.fps, 24, delta=0.01)       # no 24->30 judder
        self.assertAlmostEqual(info.seconds, 5.0, delta=0.2)   # 3 s + 2 s, holds removed

    def test_crossfade_timeline(self) -> None:
        clips = [self.clip(f"c{i}", seconds=3) for i in range(3)]
        out, timeline = assemble(clips, self.root / "final" / "x.mp4", "9:16", transition="fade", fade=0.3)
        self.assertAlmostEqual(probe(out).seconds, 8.4, delta=0.15)
        self.assertEqual([round(a, 1) for a, _ in timeline], [0.0, 2.7, 5.4])

    def test_chunked_crossfade_for_many_clips(self) -> None:
        clips = [self.clip(f"m{i}", seconds=1.5, audio=i % 2 == 0) for i in range(9)]
        with mock.patch("muse_factory.media.CHUNK", 4):
            out, _ = assemble(clips, self.root / "final" / "many.mp4", "9:16", transition="fade", fade=0.3)
        self.assertAlmostEqual(probe(out).seconds, 9 * 1.5 - 8 * 0.3, delta=0.4)
        self.assertFalse(list((self.root / "final" / ".work").glob("many-*.mp4")))

    def test_finish_with_subtitles_music_title_1080p(self) -> None:
        ep = join_clips([self.clip("e1"), self.clip("e2")], self.root / "final" / "raw.mp4", "9:16")
        srt = write_srt([(0.2, 1.8, "Anh tới rồi?"), (2.0, 3.5, "Ừ, em đợi lâu chưa?")],
                        self.root / "final" / "tap01.srt")
        music = self.root / "nhac.mp3"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=220:d=1.5", str(music)],
                       check=True, capture_output=True)
        out = finish_video(ep, self.root / "final" / "tap01.mp4", aspect="9:16", srt=srt, burn=True,
                           music=music, title="Tập 1: Gặp lại", upscale=True, look="dien-anh")   # graded, grain
        info = probe(out)
        self.assertEqual((info.width, info.height), (1080, 1920))
        self.assertTrue(info.has_audio)
        self.assertAlmostEqual(info.seconds, probe(ep).seconds, delta=0.15)
        self.assertIn("00:00:00,200 --> 00:00:01,800", srt.read_text(encoding="utf-8"))

    def test_every_look_is_a_valid_filter_chain(self) -> None:
        from muse_factory.media import LOOKS
        ep = join_clips([self.clip("g1", seconds=1)], self.root / "final" / "g-raw.mp4", "9:16")
        for look in LOOKS:
            out = finish_video(ep, self.root / "final" / f"g-{look}.mp4", aspect="9:16", look=look)
            self.assertGreater(probe(out).seconds, 0.5, look)

    def test_one_lossy_encode_and_a_playable_deliverable(self) -> None:
        from muse_factory.media import DELIVERY_X264, NORM_TAG, SHARPEN
        self.assertIn("-pix_fmt", DELIVERY_X264)   # 8-bit 4:2:0 High: plays on phones / social uploads
        self.assertIn("-maxrate", DELIVERY_X264)   # grain looks must not balloon the upload
        self.assertEqual(SHARPEN.count("unsharp"), 1)   # one light pass: stronger ones boost Muse's noise
        clips = [self.clip(f"d{i}", seconds=2) for i in range(2)]
        master, _ = assemble(clips, self.root / "final" / "m.mp4", "9:16", transition="fade")
        deliver = join_clips(clips, self.root / "final" / "d.mp4", "9:16")
        cut = join_clips(clips, self.root / "final" / "c.mp4", "9:16", transition="cut")
        self.assertTrue(list((self.root / "final" / ".norm").glob(f"*-{NORM_TAG}.mp4")))
        # the intermediate keeps far more detail than the deliverable made from the same parts
        self.assertGreater(master.stat().st_size, deliver.stat().st_size)
        done = finish_video(master, self.root / "final" / "f.mp4", aspect="9:16", upscale=True)
        for path in (deliver, cut, done):
            self.assertEqual(stream_fields(path), {"profile": "High", "pix_fmt": "yuv420p"}, path.name)

    def test_ad_end_card_holds_the_last_frame(self) -> None:
        ep = join_clips([self.clip("ad1", seconds=3)], self.root / "final" / "ad-raw.mp4", "9:16")
        out = finish_video(ep, self.root / "final" / "ad.mp4", aspect="9:16", cta="Mua ngay -20%")
        info = probe(out)
        self.assertTrue(info.has_audio)
        self.assertAlmostEqual(info.seconds, probe(ep).seconds + CTA_HOLD, delta=0.2)

    def test_concat_copy_for_full_film(self) -> None:
        eps = [join_clips([self.clip(f"p{i}")], self.root / "final" / f"tap0{i}.mp4", "9:16") for i in (1, 2)]
        full = concat_files(eps, self.root / "final" / "tron-bo.mp4", loudnorm=False)
        self.assertAlmostEqual(probe(full).seconds, 4.0, delta=0.2)

    def test_clip_stats_freeze_motion_and_cache(self) -> None:
        held = self.clip("held", seconds=3, hold=0.6)
        cache = self.root / "final" / ".norm"
        st = clip_stats(held, cache)
        self.assertAlmostEqual(st.freeze[0], 0.6, delta=0.15)
        self.assertAlmostEqual(st.freeze[1], 0.6, delta=0.15)
        self.assertAlmostEqual(st.fps, 24, delta=0.01)
        self.assertAlmostEqual(len(st.motion), st.seconds * st.fps, delta=2)
        self.assertEqual(len(st.yuv), 3)
        self.assertTrue((cache / f"{held.parent.parent.name}-held.stats.json").is_file())
        with mock.patch("muse_factory.media.subprocess.run", side_effect=AssertionError("no ffmpeg on cache hit")):
            self.assertEqual(clip_stats(held, cache), st)

    def test_normalize_clip_colour_shift(self) -> None:
        src = self.clip("n", seconds=2)
        plain = normalize_clip(src, self.root / "norm" / "plain.mp4", 720, 1280, 24, bounds=(0.2, 0.2))
        shifted = normalize_clip(src, self.root / "norm" / "shift.mp4", 720, 1280, 24, bounds=(0.2, 0.2),
                                 color=(5.0, -2.0, 2.0))
        self.assertAlmostEqual(probe(shifted).seconds, 1.6, delta=0.1)
        a, b = clip_stats(plain).yuv, clip_stats(shifted).yuv
        for c, want in enumerate((5.0, -2.0, 2.0)):
            self.assertAlmostEqual(b[c] - a[c], want, delta=1.0)

    def test_handover_frame_is_taken_before_the_slow_tail(self) -> None:
        from muse_factory.media import ClipStats, handover_tail
        moving = (6.0,) * 220
        eased = ClipStats(10.0, 24.0, moving + (0.5,) * 12, (120.0, 128.0, 128.0), (0.0, 0.0))
        self.assertAlmostEqual(handover_tail(eased), 0.5, delta=0.05)              # the next clip starts where motion still runs
        frozen = ClipStats(10.0, 24.0, moving + (0.0,) * 20, (120.0, 128.0, 128.0), (0.0, 0.9))
        self.assertEqual(handover_tail(frozen), 0.9)
        self.assertEqual(handover_tail(ClipStats(10.0, 24.0, moving, (120.0, 128.0, 128.0), (0.0, 0.0))), 0.0)
        short = ClipStats(3.2, 24.0, (6.0,) * 60 + (0.5,) * 17, (120.0, 128.0, 128.0), (0.0, 0.0))
        self.assertAlmostEqual(handover_tail(short), 0.2, delta=0.01)   # never below MIN_KEEP on screen

    def test_hard_cut_keeps_the_whole_picture(self) -> None:
        clips = [self.clip(f"c{i}", seconds=2) for i in range(3)]
        out, timeline = assemble(clips, self.root / "final" / "cut.mp4", "9:16", transition="auto",
                                 joins=["cut", "cut"])
        self.assertAlmostEqual(timeline[0][1] - timeline[1][0], 1 / 24, delta=0.002)   # one frame, no blend
        self.assertAlmostEqual(video_seconds(out), timeline[-1][1], delta=0.1)          # was cut after clip 1

    def test_auto_joins_blend_per_kind(self) -> None:
        clips = [self.clip(f"j{i}", seconds=3) for i in range(3)]
        out, timeline = assemble(clips, self.root / "final" / "auto.mp4", "9:16", transition="auto",
                                 joins=["seamless", "scene"], groups=["a", "a", "b"])
        lengths = [end - start for start, end in timeline]
        blends = [timeline[i][1] - timeline[i + 1][0] for i in range(2)]
        self.assertAlmostEqual(blends[0], 0.083, delta=0.002)    # seamless: frames match, 2 frames of blend
        self.assertAlmostEqual(blends[1], 0.74, delta=0.02)      # scene wants 1 s, capped at a quarter of ~2.96 s
        self.assertAlmostEqual(lengths[1], 3 - 1 / 24, delta=0.1)  # duplicate first frame dropped
        self.assertAlmostEqual(sum(lengths), 9 - 1 / 24, delta=0.15)
        self.assertEqual(timeline[0][0], 0.0)
        self.assertAlmostEqual(probe(out).seconds, sum(lengths) - sum(blends), delta=0.15)
        self.assertAlmostEqual(probe(out).seconds, timeline[-1][1], delta=0.15)

    def test_auto_joins_chunked(self) -> None:
        clips = [self.clip(f"k{i}", seconds=1.5, audio=i % 2 == 0) for i in range(9)]
        joins = ["seamless", "cut", "scene", "seamless", "scene", "cut", "seamless", "scene"]
        with mock.patch("muse_factory.media.CHUNK", 4):
            out, timeline = assemble(clips, self.root / "final" / "chunk.mp4", "9:16", transition="auto",
                                     joins=joins)
        self.assertEqual(len(timeline), 9)
        self.assertAlmostEqual(probe(out).seconds, timeline[-1][1], delta=0.15)
        self.assertAlmostEqual(video_seconds(out), timeline[-1][1], delta=0.15)   # picture as long as sound
        self.assertFalse(list((self.root / "final" / ".work").glob("chunk-*.mp4")))

    def test_probe_rejects_garbage(self) -> None:
        bad = self.root / "bad.mp4"
        bad.write_bytes(b"not a video")
        with self.assertRaises(ValueError):
            probe(bad)


if __name__ == "__main__":
    unittest.main()
