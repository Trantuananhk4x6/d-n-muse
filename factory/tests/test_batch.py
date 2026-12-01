from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from muse_factory import batch
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.media import require

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


class BatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.s = Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def add(self, name: str, data: bytes) -> dict:
        return batch.save_media(self.s, name, io.BytesIO(data), len(data))

    def video(self, seconds: int) -> bytes:
        dest = Path(self.tmp.name) / f"v{seconds}.mp4"
        subprocess.run([require("ffmpeg"), "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc2=size=320x240:rate=10:duration={seconds}", "-pix_fmt", "yuv420p", str(dest)],
                       check=True)
        return dest.read_bytes()

    def test_vietnamese_tokens_become_muse_tokens(self) -> None:
        self.assertEqual(batch.to_muse_tokens("[Ảnh 1] cầm [Video 2] và [âm thanh 1]"),
                         "[图1] cầm [视频2] và [音频1]")
        self.assertEqual(batch.to_muse_tokens("[Ảnh 1], [Video 1]", image_shift=1), "[图2], [视频1]")

    def test_media_is_deduped_and_videos_get_thumbs(self) -> None:
        a = self.add("Sản phẩm.png", PNG)
        self.assertEqual(self.add("copy.png", PNG)["id"], a["id"])
        self.assertEqual((a["kind"], a["name"]), ("image", "Sản phẩm"))
        v = self.add("goc.mp4", self.video(2))
        self.assertEqual(v["kind"], "video")
        self.assertTrue((batch.media_dir(self.s) / v["thumb"]).is_file())
        self.assertEqual(set(batch.list_media(self.s)), {a["id"], v["id"]})
        with self.assertRaises(FactoryError):
            self.add("bang.xlsx", b"x")
        self.assertEqual(batch.delete_media(self.s, [v["id"], "nope"]), 1)
        self.assertFalse((batch.media_dir(self.s) / v["thumb"]).exists())
        self.assertEqual(set(batch.list_media(self.s)), {a["id"]})

    def test_long_video_is_cut_to_muse_limit(self) -> None:
        with unittest.mock.patch.object(batch, "MAX_REF_SECONDS", 3):
            v = self.add("dai.mov", self.video(6))
        self.assertLessEqual(v["seconds"], 3)
        self.assertTrue(v["file"].endswith(".mp4"))

    def test_rows_become_specs_with_versions_join_and_chain(self) -> None:
        img = self.add("a.png", PNG)["id"]
        rows = [{"prompt": "Lắc [Ảnh 1]", "media": [img], "aspect": "16:9", "duration": 8, "count": 2},
                {"prompt": "Cận cảnh", "media": [], "duration": 99}]
        specs = batch.build_specs(self.s, rows)
        self.assertEqual([s.job_id for s in specs], ["d001-b1", "d001-b2", "d002"])
        self.assertEqual(specs[0].prompt, "Lắc [图1]")
        self.assertEqual((specs[0].aspect, specs[0].duration, specs[2].duration), ("16:9", 8, 10))
        self.assertTrue(specs[0].images[0].endswith(".png"))

        chained = batch.build_specs(self.s, rows, join=True, chain=True)
        self.assertEqual([s.job_id for s in chained], ["d001", "d002"])   # chain = one version
        self.assertEqual((chained[1].after, chained[1].chain, chained[1].group), ("d001", True, "ban-1"))
        self.assertIn("⟦[图1]", chained[1].prompt)
        joined = batch.build_specs(self.s, rows, join=True)
        self.assertEqual({s.group for s in joined}, {"ban-1", "ban-2"})

    def test_rows_get_character_faces_after_their_own_media(self) -> None:
        img = self.add("a.png", PNG)["id"]
        rows = [{"prompt": "Lan cầm [Ảnh 1]", "media": [img]}, {"prompt": "Bầu trời", "media": []}]
        seen = []

        def lock(prompt: str, offset: int, budget: int, audio: int = 0):
            seen.append((prompt, offset, budget))
            if "Lan" not in prompt:
                return [], [], []
            return ["lan.jpg"], [f"KHOÁ NHÂN VẬT Lan: [图{offset + 1}]"], ["c1"]
        cast: dict = {}
        specs = batch.build_specs(self.s, rows, join=True, chain=True, lock=lock, cast_out=cast)
        self.assertEqual(seen, [("Lan cầm [Ảnh 1]", 1, 9), ("Bầu trời", 1, 9)])  # row 2: [图1] = frame
        self.assertEqual(specs[0].images[-1], "lan.jpg")
        self.assertTrue(specs[0].prompt.endswith("\n\nKHOÁ NHÂN VẬT Lan: [图2]"))
        self.assertEqual(specs[1].images, ())
        self.assertEqual(cast, {"d001": ["c1"]})

    def test_all_row_errors_are_reported_together(self) -> None:
        img = self.add("a.png", PNG)["id"]
        rows = [{"prompt": "", "media": []}, {"prompt": "x", "media": ["nope"]},
                {"prompt": "x", "media": [img] * 11}, {"prompt": "x", "aspect": "4:5"}]
        with self.assertRaises(FactoryError) as ctx:
            batch.build_specs(self.s, rows)
        for n in (1, 2, 3, 4):
            self.assertIn(f"Dòng {n}:", str(ctx.exception))
        with self.assertRaises(FactoryError):
            batch.build_specs(self.s, [])


if __name__ == "__main__":
    unittest.main()
