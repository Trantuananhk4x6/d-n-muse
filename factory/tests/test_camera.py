"""Tạo video camera presets (Veo / Seedance style camera control)."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from muse_factory import camera
from muse_factory.errors import FactoryError
from muse_factory.store import Store
from muse_factory.studio import QUICK

from test_quick_cast import QuickCastTest

WEB = Path(__file__).resolve().parents[1] / "muse_factory" / "web"


class CameraPresetTest(unittest.TestCase):
    def test_line_per_preset_and_auto_adds_nothing(self) -> None:
        self.assertEqual(camera.line(""), "")
        self.assertEqual(camera.line(None), "")
        self.assertTrue(camera.line("quay-quanh").startswith("MÁY QUAY: đi vòng cung quanh chủ thể"))
        with self.assertRaises(FactoryError):
            camera.line("bay-lon-xon")

    def test_composer_lists_exactly_the_server_presets(self) -> None:
        html = (WEB / "index.html").read_text(encoding="utf-8")
        select = html[html.index('<select id="camera">'):html.index("</select>", html.index('<select id="camera">'))]
        self.assertEqual(re.findall(r'<option value="([^"]*)">', select), list(camera.PRESETS))
        self.assertEqual([o["label"] for o in camera.options()], re.findall(r'">([^<]+)</option>', select))


class QuickCameraTest(QuickCastTest):
    def test_chosen_move_is_appended_to_the_prompt(self) -> None:
        self.studio.quick({"prompt": "Méo ngồi bên cửa sổ", "duration": 10, "camera": "day-vao"})
        store = Store(self.settings.db_path)
        try:
            spec = store.rows(QUICK)[0].spec
        finally:
            store.close()
        self.assertIn("Méo ngồi bên cửa sổ\nMÁY QUAY: dolly đẩy vào chậm", spec.prompt)
        with self.assertRaisesRegex(FactoryError, "máy quay"):
            self.studio.quick({"prompt": "x", "duration": 10, "camera": "../hack"})


    def test_multi_shot_turns_one_sentence_into_a_film(self) -> None:
        res = self.studio.quick({"prompt": "Lan bế Méo đi dạo phố cổ lúc hoàng hôn rồi ghé quán cà phê",
                                 "duration": 30, "multi": True, "aspect": "16:9"})
        film = self.lib.film(res["film"])
        self.assertEqual((res["scenes"], film["scenes_per_episode"], film["episodes_planned"]), (4, 4, 1))
        self.assertEqual(sorted(film["cast"]), sorted([self.lan["id"], self.meo["id"]]))   # named in the prompt
        self.assertEqual((film["aspect"], film["auto_render"], film["chain"]), ("16:9", True, True))
        self.assertTrue(film["title"].startswith("Lan bế Méo đi dạo"))
        self.assertIn("hoàng hôn", film["idea"])
        short = self.studio.quick({"prompt": "Méo ngủ", "duration": 10, "multi": True})
        self.assertNotIn("film", short)                       # one clip: nothing to split


    def test_requests_in_the_same_second_get_their_own_jobs(self) -> None:
        ids = [self.studio.quick({"prompt": f"Bình minh trên biển, cảnh {i}", "duration": 10})["ids"][0] for i in range(3)]
        self.assertEqual(len(set(ids)), 3)                     # used to share one id: each replaced the last
        store = Store(self.settings.db_path)
        try:
            prompts = {r.job_id: r.spec.prompt for r in store.rows(QUICK)}
        finally:
            store.close()
        self.assertEqual([prompts[i] for i in ids], [f"Bình minh trên biển, cảnh {i}" for i in range(3)])


del QuickCastTest   # run its own tests once, from test_quick_cast

if __name__ == "__main__":
    unittest.main()
