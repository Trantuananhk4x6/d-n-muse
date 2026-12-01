"""Tạo video composer: picked characters ride along as face (+ voice) references with lock lines."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muse_factory.characters import new_character
from muse_factory.config import Settings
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
