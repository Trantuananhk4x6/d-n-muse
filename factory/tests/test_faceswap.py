from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from muse_factory import faceswap
from muse_factory.characters import new_character
from muse_factory.config import Settings
from muse_factory.library import Library
from muse_factory.likeness import save_cast

KPS = [[20.0, 25.0], [40.0, 25.0], [30.0, 35.0], [22.0, 45.0], [38.0, 45.0]]


def face(x: float, y: float, side: float, emb: list[float]) -> dict:
    return {"box": [x, y, side, side], "kps": [[x + a, y + b] for a, b in KPS], "emb": emb}


A, B, C = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]


def mix(a: list[float], b: list[float], k: float) -> list[float]:
    return [x * (1 - k) + y * k for x, y in zip(a, b)]


class TrackingTest(unittest.TestCase):
    def test_tracks_follow_moving_faces_and_ignore_tiny_ones(self) -> None:
        frames = [[face(10 + 2 * i, 10, 60, A), face(200, 10, 60, B), face(400, 400, 20, C)] for i in range(10)]
        frames[4] = [frames[4][1]]                     # A missed for one frame (blink)
        tracks = faceswap.build_tracks(frames)
        self.assertEqual(sorted(len(t) for t in tracks), [9, 10])    # tiny face never tracked, A keeps its track
        a = next(t for t in tracks if len(t) == 9)
        kps = faceswap.track_kps(a)
        self.assertEqual(sorted(kps), list(range(10)))             # the gap is filled
        self.assertAlmostEqual(kps[4][0][0], 18 + 20, delta=0.5)   # interpolated between frames 3 and 5

    def test_smoothing_removes_a_one_frame_jump(self) -> None:
        frames = [[face(10, 10, 60, A)] for _ in range(5)]
        frames[2] = [face(16, 10, 60, A)]
        kps = faceswap.track_kps(faceswap.build_tracks(frames)[0])
        self.assertAlmostEqual(kps[2][0][0], 30 + 3, delta=0.01)     # 6 px jump halved

    def test_single_person_scene_names_its_one_face_even_when_muse_drew_it_badly(self) -> None:
        tracks = faceswap.build_tracks([[face(10, 10, 80, mix(A, C, 0.8))] for _ in range(10)])
        self.assertEqual(faceswap.assign(tracks, 10, {"Lan": A}), {0: "Lan"})

    def test_background_and_passing_faces_are_never_named(self) -> None:
        frames = [[face(10, 10, 200, A), face(400, 10, 60, A)] for _ in range(10)]   # small: background
        for i in range(1):
            frames[i].append(face(800, 10, 200, A))                                  # 1 of 10 frames: passer-by
        tracks = faceswap.build_tracks(frames)
        self.assertEqual(list(faceswap.assign(tracks, 10, {"Lan": A}).values()), ["Lan"])
        self.assertEqual(len(faceswap.assign(tracks, 10, {"Lan": A})), 1)

    def test_more_faces_than_cast_needs_a_real_match(self) -> None:
        frames = [[face(10, 10, 100, C), face(300, 10, 100, mix(C, B, 0.5))] for _ in range(10)]
        tracks = faceswap.build_tracks(frames)
        self.assertEqual(faceswap.assign(tracks, 10, {"Lan": A}), {})                 # nobody looks like Lan
        frames = [[face(10, 10, 100, C), face(300, 10, 100, mix(C, A, 0.7))] for _ in range(10)]
        named = faceswap.assign(faceswap.build_tracks(frames), 10, {"Lan": A})
        self.assertEqual(list(named.values()), ["Lan"])

    def test_two_people_are_told_apart_or_skipped_when_unsure(self) -> None:
        frames = [[face(10, 10, 100, mix(A, B, 0.2)), face(300, 10, 100, mix(B, A, 0.2))] for _ in range(10)]
        tracks = faceswap.build_tracks(frames)
        named = faceswap.assign(tracks, 10, {"Lan": A, "Minh": B})
        self.assertEqual(sorted(named.values()), ["Lan", "Minh"])
        self.assertEqual(named[0 if tracks[0][0]["box"][0] == 10 else 1], "Lan")
        same = [[face(10, 10, 100, C), face(300, 10, 100, C)] for _ in range(10)]   # both look like nobody
        self.assertEqual(faceswap.assign(faceswap.build_tracks(same), 10, {"Lan": A, "Minh": B}), {})


class FakeSwap(faceswap.FaceSwap):
    def __init__(self, embeddings: dict[str, list[float]], faces_per_frame: list[dict]) -> None:
        super().__init__()
        self.embeddings, self.per_frame = embeddings, faces_per_frame
        self.swapped: list[list[dict]] = []
        self.info = {"swapper": "fake", "enhancer": None, "licence": {}}

    def available(self) -> bool:
        return True

    def embed(self, images: list[Path]) -> list[float] | None:
        return self.embeddings.get(Path(images[0]).parent.name)

    def faces(self, frames: list[Path], emb: bool = True) -> list[list[dict]]:
        return [list(self.per_frame) for _ in frames]

    def swap(self, frames: list[Path], edits: list[list[dict]], enhance: bool) -> list[bytes | None]:
        self.swapped += edits
        return [Path(f).read_bytes() for f in frames]


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class SwapClipTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        self.lan = new_character(self.lib, "Lan", "cô gái", [(b"img1", ".jpg")])
        self.minh = new_character(self.lib, "Minh", "chàng trai", [(b"img2", ".jpg")])
        self.batch = root / "out" / "nhanh-1"
        self.clip = self.batch / "clips" / "v01.mp4"
        self.clip.parent.mkdir(parents=True)
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc=size=320x240:rate=24:duration=0.5", "-f", "lavfi", "-i", "sine=duration=0.5",
                        "-shortest", "-pix_fmt", "yuv420p", str(self.clip)], check=True)
        save_cast(self.batch, {"v01": [self.lan["id"], self.minh["id"]]})
        self.fake = FakeSwap({self.lan["id"]: A, self.minh["id"]: B},
                             [face(10, 10, 100, mix(A, B, 0.2)), face(200, 10, 100, mix(B, A, 0.2))])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_nothing_happens_without_consent(self) -> None:
        self.assertIsNone(faceswap.swap_clip(self.lib, self.fake, self.clip))
        self.assertEqual(self.fake.swapped, [])
        self.assertFalse(faceswap.raw_path(self.clip).exists())

    def test_only_the_consenting_person_gets_their_face_and_the_render_is_kept(self) -> None:
        self.lib.update_character(self.lan["id"], face_consent=True)
        before = self.clip.read_bytes()
        summary = faceswap.swap_clip(self.lib, self.fake, self.clip)
        self.assertEqual(summary["people"], ["Lan"])
        self.assertEqual(summary["swapped_frames"], summary["frames"])
        self.assertTrue(all(len(e) == 1 and e[0]["source"] == A for e in self.fake.swapped))  # Minh untouched
        self.assertEqual(faceswap.raw_path(self.clip).read_bytes(), before)
        self.assertTrue(self.clip.is_file())
        sidecar = json.loads(faceswap.sidecar_path(self.clip).read_text(encoding="utf-8"))
        self.assertEqual(sidecar["clip_mtime"], self.clip.stat().st_mtime_ns)
        calls = len(self.fake.swapped)
        self.assertIsNone(faceswap.swap_clip(self.lib, self.fake, self.clip))   # same render: done already
        self.assertEqual(len(self.fake.swapped), calls)

    def test_animals_never_take_part(self) -> None:
        self.lib.update_character(self.lan["id"], face_consent=True, kind="con-vat")
        self.assertFalse(faceswap.may_swap(self.lib.character(self.lan["id"])))
        self.assertEqual([p["name"] for p in faceswap.clip_cast(self.lib, self.clip)], ["Minh"])


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class DetailTest(unittest.TestCase):
    """inswapper's 128 px face is soft: the encode takes fine detail back from Muse's render."""

    def psnr(self, a: Path, b: Path) -> float:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(a), "-i", str(b), "-lavfi", "psnr", "-f", "null", "-"],
                             capture_output=True, text=True).stderr
        return float(out.rsplit("average:", 1)[1].split()[0])

    def test_soft_swapped_frames_get_the_render_detail_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            clip, soft = tmp / "render.mp4", tmp / "soft.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x568:rate=24:duration=1",
                            "-pix_fmt", "yuv420p", "-crf", "12", str(clip)], check=True)
            folder = tmp / "f"
            frames = faceswap._frames(clip, folder)
            for f in frames:   # stand-in for the swap: the same picture, smeared like an upscaled 128 px face
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(f), "-vf", "gblur=sigma=2.5",
                                "-q:v", "1", str(f)], check=True)
            subprocess.run(["ffmpeg", "-v", "error", "-framerate", "24", "-i", str(folder / "f%05d.jpg"),
                            "-pix_fmt", "yuv420p", "-crf", "12", str(soft)], check=True)
            for sigma, dest in ((0, tmp / "off.mp4"), (faceswap.DETAIL_SIGMA, tmp / "on.mp4")):
                with unittest.mock.patch.object(faceswap, "DETAIL_SIGMA", sigma):
                    faceswap._encode(folder, clip, dest, 24)
            self.assertGreater(self.psnr(tmp / "on.mp4", clip), self.psnr(tmp / "off.mp4", clip) + 3)


if __name__ == "__main__":
    unittest.main()
