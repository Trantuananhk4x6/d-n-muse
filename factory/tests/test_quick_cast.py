"""Tạo video composer: picked characters ride along as face (+ voice) references with lock lines."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muse_factory.characters import new_character
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.store import Store
from muse_factory.studio import QUICK, Studio

from fake_server import FakeMuse
from test_batch_import import PNG


class QuickCastTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fake = FakeMuse(polls_to_finish=1).__enter__()
        self.settings = Settings(server=self.fake.url, api_key="k", poll_interval=0.05,
                                 output_dir=root / "out", db_path=root / "out" / "f.db")
        self.studio = Studio(self.settings)
        self.lib = self.studio.lib
        self.lan = new_character(self.lib, "Lan", "tóc dài, áo dài trắng", [(PNG, ".png")])
        voice = self.lib.char_dir(self.lan["id"]) / "giong.mp3"
        voice.write_bytes(b"ID3")
        self.lib.update_character(self.lan["id"], voice=voice.name)
        self.meo = new_character(self.lib, "Méo", "", [(PNG, ".png")])

    def tearDown(self) -> None:
        for run in self.studio.runs.values():
            run.stop.set()
            run.thread.join(10)
        self.fake.__exit__()
        self.tmp.cleanup()

    def test_tokens_follow_the_users_own_attachments(self) -> None:
        cast = self.studio._quick_cast([self.lan["id"], self.meo["id"]], ("a.png", "b.mp4", "c.mp3"),
                                       'Lan bế Méo nói: "Chào cả nhà"')
        assert cast is not None
        self.assertIn("KHOÁ NHÂN VẬT Lan (tóc dài, áo dài trắng): giống hệt chủ thể trong [图2]", cast.first)
        self.assertIn("KHOÁ NHÂN VẬT Méo: giống hệt chủ thể trong [图3]", cast.first)
        self.assertIn("KHOÁ GIỌNG Lan: giọng giống hệt giọng trong [音频2]", cast.first)   # c.mp3 is [音频1]
        self.assertIn("không biến thành người", cast.first)
        self.assertIn("chủ thể trong [图2]", cast.later)        # later parts: [图1] = previous frame
        self.assertIn("[音频1]", cast.later)
        self.assertEqual([Path(f).suffix for f in cast.files], [".png", ".png", ".mp3"])
        self.assertIn("Lan (tóc dài", cast.note)

    def test_no_dialogue_no_voice_and_room_is_checked(self) -> None:
        cast = self.studio._quick_cast([self.lan["id"]], (), "Lan đi dạo")
        assert cast is not None
        self.assertNotIn("KHOÁ GIỌNG", cast.first)
        self.assertEqual(len(cast.files), 1)
        with self.assertRaisesRegex(FactoryError, "Hết chỗ"):
            self.studio._quick_cast([self.lan["id"]], tuple(f"{i}.png" for i in range(10)), "x")
        with self.assertRaises(FactoryError):
            self.studio._quick_cast(["../x"], (), "x")
        self.assertIsNone(self.studio._quick_cast([], (), "x"))

    def test_quick_clip_carries_faces_and_lock(self) -> None:
        res = self.studio.quick({"prompt": "Méo ngồi bên cửa sổ", "duration": 10, "cast": [self.meo["id"]]})
        store = Store(self.settings.db_path)
        try:
            spec = store.rows(QUICK)[0].spec
        finally:
            store.close()
        self.assertEqual(spec.job_id, res["ids"][0])
        self.assertIn("KHOÁ NHÂN VẬT Méo: giống hệt chủ thể trong [图1]", spec.prompt)
        self.assertEqual(len(spec.images), 1)
        self.assertTrue(spec.images[0].endswith(".png"))


if __name__ == "__main__":
    unittest.main()
