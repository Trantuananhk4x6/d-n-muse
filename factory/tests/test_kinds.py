from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muse_factory import characters as ch
from muse_factory import identity, kinds, likeness, writer
from muse_factory.config import Settings
from muse_factory.films import Library, new_film, scene_specs
from muse_factory.writer import clean_episode

from test_characters import fake_muse_images


class GuessTest(unittest.TestCase):
    def test_guess(self) -> None:
        cases = [
            ("Mèo Mun", "", kinds.ANIMAL),
            ("Mun", "con mèo đen 3 tuổi", kinds.ANIMAL),
            ("Lucky", "golden retriever dog", kinds.ANIMAL),
            ("小花", "一只橘猫", kinds.ANIMAL),
            ("Mèo Mun", "đeo nơ đỏ, 2 tuổi", kinds.ANIMAL),      # pets have ages too
            ("Lan", "25 tuổi, ôm con mèo", kinds.HUMAN),        # a person holding a cat
            ("Mèo", "cô gái 20 tuổi", kinds.HUMAN),             # nickname
            ("Gấu", "bé gái 5 tuổi", kinds.HUMAN),
            ("Cá", "cá tính, 30 tuổi", kinds.HUMAN),
            ("Minh", "áo xanh, đội mũ, đeo túi", kinds.HUMAN),   # outfit items are not objects
            ("Gấu Bông", "màu nâu", kinds.OBJECT),
            ("Ấm Trà", "sứ trắng", kinds.OBJECT),
            ("Minh", "", kinds.HUMAN),
        ]
        for name, desc, want in cases:
            with self.subTest(name=name, desc=desc):
                self.assertEqual(kinds.guess(name, desc), want)

    def test_explicit_kind_wins(self) -> None:
        self.assertEqual(kinds.guess("Mèo Mun", "", "nguoi"), kinds.HUMAN)
        self.assertEqual(kinds.guess("Lan", "", "animal"), kinds.ANIMAL)
        self.assertEqual(kinds.normalize("bogus"), "")


class KindPipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.settings = Settings(api_key="k", poll_interval=5, output_dir=root / "out", db_path=root / "out" / "f.db")
        self.lib = Library(self.settings)
        self.lan = ch.new_character(self.lib, "Lan", "tóc dài, áo dài trắng", [(b"img1", ".jpg")])
        self.mun = ch.new_character(self.lib, "Mun", "mèo đen mắt vàng, vòng cổ đỏ", [(b"cat", ".jpg")])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def film(self) -> dict:
        film = new_film(self.lib, {"title": "Mèo nhà", "cast": [self.lan["id"], self.mun["id"]],
                                   "episodes": 1, "scenes": 2})
        names = {"lan": "Lan", "mun": "Mun"}
        eps = [clean_episode({"title": "Sáng", "scenes": [
            {"shot": "Mun nhảy lên bàn", "characters": ["Mun"], "size": "cận cảnh", "mood": "vui vẻ",
             "speaker": "Mun", "dialogue": "Meo, đói rồi!"},
            {"shot": "Lan vuốt ve Mun", "characters": ["Lan", "Mun"]},
        ]}, names, 1)]
        return self.lib.update_film(film["id"], episodes=eps, script_status="ready")

    def test_new_character_stores_kind(self) -> None:
        self.assertEqual(self.lan["kind"], kinds.HUMAN)
        self.assertEqual(self.mun["kind"], kinds.ANIMAL)
        teapot = ch.new_character(self.lib, "Bé", "", [(b"x", ".jpg")], kind="do-vat")
        self.assertEqual(teapot["kind"], kinds.OBJECT)

    def test_animal_shot_has_no_human_body_rules(self) -> None:
        cat_only, both = scene_specs(self.lib, self.film())   # chained: [图1] is the previous frame
        self.assertIn("KHOÁ NHÂN VẬT Mun (CON VẬT, không phải người)", cat_only.prompt)
        self.assertNotIn("GIẢI PHẪU", cat_only.prompt)          # no "2 hands, 5 fingers"
        self.assertNotIn("Người thật: da", cat_only.prompt)
        self.assertNotIn("không đổi dân tộc", cat_only.prompt)
        self.assertIn(kinds.ANIMAL_BODY, cat_only.prompt)
        self.assertIn("tai dựng, đuôi vẫy", cat_only.prompt)    # animal body language, not a human smile
        self.assertIn("Con vật nói như phim thú cưng biết nói", cat_only.prompt)
        # a mixed shot keeps both: the person's anatomy and the cat's animal rules
        # a new shot size is a cut, not a chained continuation: no previous frame, refs start at [图1]
        self.assertIn("KHOÁ NHÂN VẬT Lan: giống hệt chủ thể trong [图1], là cùng một người/con vật", both.prompt)
        self.assertIn("KHOÁ NHÂN VẬT Mun (CON VẬT, không phải người): đúng con vật trong [图2]", both.prompt)
        self.assertIn("GIẢI PHẪU", both.prompt)
        self.assertIn(kinds.ANIMAL_BODY, both.prompt)

    def test_animal_angles_use_animal_prompt(self) -> None:
        client = fake_muse_images()
        ch.make_angles(self.lib, client, self.mun["id"], poll=lambda _s: None)
        prompts = [c.args[0] for c in client.create_image.call_args_list]
        aspects = [c.args[2] for c in client.create_image.call_args_list]
        self.assertTrue(all("CON VẬT" in p and "năm ngón" not in p and "lỗ chân lông" not in p for p in prompts))
        self.assertIn("profile", prompts[1])
        self.assertEqual(aspects, ["3:4", "4:3", "3:4", "4:3"])

    def test_identity_keeps_kind_and_portrait_prompt(self) -> None:
        film = self.film()
        ident = identity.merge(film, [{"name": "Vàng", "kind": "con-vat", "look": "chó cỏ vàng"},
                                      {"name": "Bà Năm", "look": "70 tuổi"}], [], [self.lan, self.mun])
        by = {c["name"]: c for c in ident["characters"]}
        self.assertEqual((by["Vàng"]["kind"], by["Bà Năm"]["kind"]), (kinds.ANIMAL, kinds.HUMAN))
        self.assertEqual(by["Mun"]["kind"], kinds.ANIMAL)   # cast member's kind comes from the library
        self.assertIn("CON VẬT", kinds.PORTRAIT[kinds.of(by["Vàng"])])

    def test_face_check_ignores_animals(self) -> None:
        film = self.film()
        cat_only, both = film["episodes"][0]["scenes"]
        self.assertEqual(likeness.expected_people(self.lib, film, cat_only), {})
        self.assertEqual(sorted(likeness.expected_people(self.lib, film, both)), ["Lan"])

    def test_writer_is_told_the_cat_is_an_animal(self) -> None:
        _cast, _names, text = writer._cast(self.lib, self.film())
        self.assertIn("- Mun (CON VẬT, không phải người", text)
        self.assertIn("- Lan (có ảnh thật", text)      # people with photos: the picture is the face
        self.assertIn(": tóc dài", text)


if __name__ == "__main__":
    unittest.main()
