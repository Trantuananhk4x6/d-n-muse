"""Ad mode (ads.py) + film hooks for ads, DoP prompt fields, location-aware chaining, CTA end card."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muse_factory import ads, writer
from muse_factory.characters import new_character
from muse_factory.client import ApiError, MuseClient
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.films import (GRADES, NO_TEXT, NO_TEXT_AD, POST_DEFAULTS, cast_map, new_film, same_place,
                                scene_specs, shot_prompt)
from muse_factory.library import Library
from muse_factory.media import finish_video, probe


def ad_answer(title: str = "Mẹ bận", cta: str = "", scenes: list[dict] | None = None) -> str:
    return json.dumps({"title": title, "insight": "Mẹ luôn ăn sau cùng", "hook_line": "Bao lâu rồi mẹ chưa ăn nóng?",
                       "cta_line": cta, "scenes": scenes if scenes is not None else [
                           {"shot": "Mẹ ăn cơm nguội một mình", "beat": "hook"},
                           {"shot": "Con nhìn mẹ, chợt hiểu", "beat": "INSIGHT"},
                           {"shot": "Con bấm nồi cơm điện", "beat": "solution"},
                           {"shot": "Cơm chín thơm, mẹ cười", "beat": "lạ"},
                           {"shot": "Nồi cơm trên bàn", "beat": "cta"}]})


class BriefTest(unittest.TestCase):
    def test_clean_brief_requires_product_and_clamps(self) -> None:
        with self.assertRaises(FactoryError):
            ads.clean_brief({"product": "  "})
        brief = ads.clean_brief({"product": "Nồi cơm", "seconds": 5, "variants": 9, "tone": "xx", "framework": "yy"})
        self.assertEqual((brief["seconds"], brief["variants"]), (10, 5))
        self.assertEqual((brief["tone"], brief["framework"]), ("chan-thuc", "auto"))
        self.assertEqual(brief["product_images"], [])
        self.assertEqual(ads.clean_brief({"product": "x", "seconds": 999, "variants": 0})["seconds"], 120)
        self.assertEqual(ads.clean_brief({"product": "x", "variants": 0})["variants"], 1)

    def test_scenes_for_length(self) -> None:
        self.assertEqual([ads.scenes_for(s) for s in (10, 15, 30, 60, 500)], [2, 2, 5, 10, 20])


class AdFilmTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        self.client = mock.Mock(spec=MuseClient)
        patcher = mock.patch.object(writer, "_sleep", lambda _s: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def ad_film(self, **brief: object) -> dict:
        body = {"product": "Nồi cơm điện Sunny", "seconds": 30, "variants": 2, **brief}
        return new_film(self.lib, {"title": "QC nồi cơm", "kind": "ad", "ad": body, "minutes": 3, "split": "auto"})

    def test_new_film_kind_ad(self) -> None:
        film = self.ad_film(cta="Mua ngay", offer="Giảm 20%")
        self.assertEqual(film["kind"], "ad")
        self.assertEqual(film["split"], "custom")             # never Muse-auto-split an ad
        self.assertEqual(film["scene_counts"], [])
        self.assertIsNone(film["target_scenes"])
        self.assertEqual((film["episodes_planned"], film["scenes_per_episode"]), (2, 5))
        self.assertEqual(film["style"], "quang-cao")
        self.assertFalse(film["post"]["title_card"])
        self.assertTrue(film["post"]["cta_card"])
        self.assertEqual(film["ad"]["cta"], "Mua ngay")
        plain = new_film(self.lib, {"title": "Phim"})
        self.assertEqual(plain["kind"], "film")
        self.assertIsNone(plain["ad"])
        self.assertEqual(plain["post"], POST_DEFAULTS)

    def test_write_ads_one_episode_per_variant(self) -> None:
        film = self.ad_film(offer="Giảm 20% hôm nay")
        self.client.chat.side_effect = [ad_answer(cta="Đặt ngay hôm nay"),
                                        ad_answer(title="", scenes=[{"shot": "a", "beat": ""},
                                                                     {"shot": "b", "beat": "proof"},
                                                                     {"shot": "c"}])]
        out = ads.write_ads(self.lib, self.client, film["id"], writer._chat)
        prompts = [c.args[0] for c in self.client.chat.call_args_list]
        self.assertIn(ads.HOOK_ANGLES[0], prompts[0])
        self.assertIn(ads.HOOK_ANGLES[1], prompts[1])
        self.assertIn("phiên bản 1/2", prompts[0])
        self.assertIn("Đúng 5 cảnh", prompts[0])
        self.assertEqual(out["script_status"], "ready")
        a, b = out["episodes"]
        self.assertEqual(a["title"], "Phiên bản A: Mẹ bận")
        self.assertEqual(b["title"], "Phiên bản B")            # empty Muse title: no dangling ": "
        self.assertEqual([s["beat"] for s in a["scenes"]], ["hook", "insight", "solution", "", "cta"])
        self.assertEqual([s["product"] for s in a["scenes"]], [False, False, True, False, True])
        self.assertEqual([s["beat"] for s in b["scenes"]], ["hook", "proof", "cta"])   # first/last forced
        self.assertTrue(b["scenes"][1]["product"])
        self.assertEqual(a["cta_line"], "Đặt ngay hôm nay")
        self.assertEqual(b["cta_line"], "Giảm 20% hôm nay")    # no cta_line, no brief cta -> offer
        self.assertEqual(a["summary"], "Mẹ luôn ăn sau cùng")
        self.assertEqual(a["hook_line"], "Bao lâu rồi mẹ chưa ăn nóng?")
        self.assertEqual(out["episodes_planned"], 2)

    def test_cta_fallback_order(self) -> None:
        film = self.ad_film(variants=1, cta="Inbox ngay", offer="Giảm 20%")
        self.client.chat.side_effect = [ad_answer(cta="")]
        self.assertEqual(ads.write_ads(self.lib, self.client, film["id"], writer._chat)["episodes"][0]["cta_line"],
                         "Inbox ngay")
        film = self.ad_film(variants=1)
        self.client.chat.side_effect = [ad_answer(cta="")]
        self.assertEqual(ads.write_ads(self.lib, self.client, film["id"], writer._chat)["episodes"][0]["cta_line"],
                         "Mua ngay")

    def test_write_ads_failure_is_recorded(self) -> None:
        film = self.ad_film(variants=1)
        self.client.chat.side_effect = ApiError(401, "API key sai")
        with self.assertRaises(ApiError):
            ads.write_ads(self.lib, self.client, film["id"], writer._chat)
        saved = self.lib.film(film["id"])
        self.assertEqual(saved["script_status"], "failed")
        self.assertFalse(saved["script_error"].startswith("HTTP"))
        film = self.ad_film(variants=1)
        self.client.chat.side_effect = [ad_answer(scenes=[{"shot": ""}])]
        with self.assertRaises(FactoryError):
            ads.write_ads(self.lib, self.client, film["id"], writer._chat)
        self.assertEqual(self.lib.film(film["id"])["script_status"], "failed")

    def _with_product(self, film: dict, n: int) -> dict:
        folder = self.lib.film_dir(film["id"]) / "product"
        folder.mkdir(parents=True, exist_ok=True)
        names = []
        for i in range(1, n + 1):
            (folder / f"sanpham{i}.png").write_bytes(b"png")
            names.append(f"sanpham{i}.png")
        film["ad"]["product_images"] = names + ["mat-roi.png"]     # missing file is skipped
        return self.lib.save_film(film)

    def test_product_lines(self) -> None:
        film = self._with_product(self.ad_film(), 3)
        self.assertEqual(ads.product_lines(self.lib, film, {"product": False}, 1), ([], []))
        lines, refs = ads.product_lines(self.lib, film, {"product": True}, 4)
        self.assertEqual(len(refs), 2)                            # at most 2 product photos
        self.assertIn("[图4][图5]", lines[0])
        self.assertIn("Nồi cơm điện Sunny", lines[0])
        bare = self.ad_film()
        lines, refs = ads.product_lines(self.lib, bare, {"product": True}, 1)
        self.assertEqual(refs, [])
        self.assertNotIn("[图", lines[0])
        self.assertEqual(ads.product_lines(self.lib, {"id": "x"}, {"product": True}, 1), ([], []))

    def test_shot_prompt_product_tokens_after_face_and_location(self) -> None:
        mai = new_character(self.lib, "Mai", "áo xanh", [(b"face", ".jpg")])
        film = self._with_product(self.ad_film(), 2)
        film["cast"] = [mai["id"]]
        film["identity"] = {"characters": [], "locations": [
            {"name": "Bếp", "look": "bếp gỗ sáng", "image": "bc-bep.webp", "aliases": []}]}
        (self.lib.film_dir(film["id"]) / "identity").mkdir(parents=True, exist_ok=True)
        (self.lib.film_dir(film["id"]) / "identity" / "bc-bep.webp").write_bytes(b"x")
        film = self.lib.save_film(film)
        scene = {"shot": "Mai mở nồi", "location": "Bếp, sáng", "characters": ["Mai"], "beat": "hook",
                 "product": True}
        prompt, refs = shot_prompt(self.lib, film, scene, cast_map(self.lib, film), keyframe=None, chain=False)
        self.assertIn("giống hệt chủ thể trong [图1]", prompt)    # face first
        self.assertIn("Giống hệt ảnh [图2]", prompt)              # then the location
        self.assertIn("[图3][图4]", prompt)                        # then the product photos
        self.assertIn("NHỊP QUẢNG CÁO: HOOK", prompt)
        self.assertIn(NO_TEXT_AD, prompt)
        self.assertNotIn(NO_TEXT, prompt)
        self.assertEqual([Path(r).name for r in refs], ["photo1.jpg", "bc-bep.webp", "sanpham1.png", "sanpham2.png"])
        chained, _ = shot_prompt(self.lib, film, scene, cast_map(self.lib, film), keyframe=None, chain=True)
        self.assertIn("[图4][图5]", chained)                       # [图1] reserved for the previous frame

    def test_shot_prompt_product_without_location_image(self) -> None:
        film = self._with_product(self.ad_film(), 1)
        prompt, refs = shot_prompt(self.lib, film, {"shot": "x", "product": True, "beat": "cta"}, {},
                                   keyframe=None, chain=False)
        self.assertIn("như [图1]", prompt)
        self.assertIn("NHỊP QUẢNG CÁO: CTA — kết thúc", prompt)
        self.assertEqual(len(refs), 1)


class DopPromptTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_camera_lens_light_and_grade(self) -> None:
        film = new_film(self.lib, {"title": "Phim", "style": "co-trang"})
        scene = {"shot": "Nàng bước vào", "size": "cận cảnh", "lens": "85mm chân dung", "camera": "đẩy vào chậm",
                 "camera_note": "đẩy vào mắt khi nàng nhận ra", "light": "ánh nến vàng"}
        prompt, _ = shot_prompt(self.lib, film, scene, {}, keyframe=None, chain=False)
        self.assertIn("MÁY QUAY (đạo diễn hình ảnh chuyên nghiệp): cận cảnh, ống kính 85mm chân dung, "
                      "đẩy vào chậm (đẩy vào mắt khi nàng nhận ra).", prompt)
        self.assertIn("ÁNH SÁNG: ánh nến vàng.", prompt)
        self.assertIn(f"MÀU PHIM (giữ giống mọi cảnh): {GRADES['co-trang']}.", prompt)
        film["grade"] = "đen trắng tương phản cao"
        prompt, _ = shot_prompt(self.lib, film, {"shot": "x"}, {}, keyframe=None, chain=False)
        self.assertIn("MÀU PHIM (giữ giống mọi cảnh): đen trắng tương phản cao.", prompt)
        self.assertIn("MÁY QUAY (đạo diễn hình ảnh chuyên nghiệp): trung cảnh, máy tĩnh.", prompt)  # defaults
        self.assertNotIn("ÁNH SÁNG", prompt)

    def test_clean_scene_dop_fields(self) -> None:
        scene = writer.clean_scene({"shot": "x", "lens": "85mm", "camera": "dolly zoom", "size": "cận đồ vật",
                                    "camera_note": " n " * 200, "light": "nắng"}, {})
        self.assertEqual(scene["lens"], "85mm chân dung")
        self.assertEqual(scene["camera"], "dolly zoom")
        self.assertEqual(scene["size"], "cận đồ vật (insert)")
        self.assertLessEqual(len(scene["camera_note"]), 200)
        self.assertEqual(scene["light"], "nắng")
        self.assertEqual(writer.clean_scene({"shot": "x", "lens": "fisheye"}, {})["lens"], "")
        self.assertIn("24mm góc rộng", writer.SCENE_FIELDS)
        self.assertIn("camera_note", writer.SCENE_FIELDS)


    def test_pick_matches_options_with_capitals(self) -> None:
        self.assertEqual(writer.clean_scene({"shot": "x", "size": "POV"}, {})["size"], "góc nhìn nhân vật (POV)")
        self.assertEqual(writer.clean_scene({"shot": "x", "size": "góc nhìn nhân vật (POV)"}, {})["size"],
                         "góc nhìn nhân vật (POV)")


class SamePlaceChainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def film(self, locations: list[str], identity: dict | None = None) -> dict:
        film = new_film(self.lib, {"title": "P", "chain": True})
        film["episodes"] = [{"title": "T1", "summary": "", "scenes": [
            {"id": f"s00000{i}", "shot": f"cảnh {i}", "location": loc, "characters": [], "duration": 10}
            for i, loc in enumerate(locations)]}]
        if identity:
            film["identity"] = identity
        return self.lib.save_film(film)

    def test_chain_only_inside_one_location(self) -> None:
        specs = scene_specs(self.lib, self.film(["Văn phòng, đêm", "Văn phòng, 3 giờ sáng", "Phòng trọ, sáng",
                                                  "phòng trọ, trưa"]))
        self.assertEqual([s.chain for s in specs], [False, True, False, True])
        self.assertEqual([s.after for s in specs], ["", "t01-s000000", "", "t01-s000002"])
        self.assertIn("⟦", specs[1].prompt)
        self.assertNotIn("⟦", specs[2].prompt)

    def test_unknown_locations_keep_chaining(self) -> None:
        specs = scene_specs(self.lib, self.film(["", "", ""]))
        self.assertEqual([s.chain for s in specs], [False, True, True])

    def test_identity_aliases_count_as_the_same_place(self) -> None:
        ident = {"characters": [], "locations": [
            {"name": "Phòng trọ Bình Thạnh", "look": "", "image": None, "aliases": ["Bếp nhỏ trong phòng trọ"]},
            {"name": "Văn phòng", "look": "", "image": None, "aliases": []}]}
        film = self.film(["Phòng trọ Bình Thạnh, sáng", "Bếp nhỏ trong phòng trọ, trưa", "Văn phòng, chiều"], ident)
        specs = scene_specs(self.lib, film)
        self.assertEqual([s.chain for s in specs], [False, True, False])
        a, b = film["episodes"][0]["scenes"][:2]
        self.assertTrue(same_place(film, a, b))
        self.assertFalse(same_place(film, None, b))
        self.assertFalse(same_place(film, b, {"location": "Chợ"}))   # one known, one unknown -> different


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class CtaCardTest(unittest.TestCase):
    def test_finish_video_with_cta_end_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "raw.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc=size=720x1280:rate=24:duration=5", "-f", "lavfi", "-i",
                            "sine=f=440:d=5", "-pix_fmt", "yuv420p", "-shortest", str(src)],
                           check=True, capture_output=True)
            out = finish_video(src, root / "final" / "ad.mp4", aspect="9:16", cta="Đặt hàng hôm nay: quà tặng!")
            info = probe(out)
            from muse_factory.media import CTA_HOLD
            self.assertAlmostEqual(info.seconds, probe(src).seconds + CTA_HOLD, delta=0.15)   # end card held
            self.assertTrue(info.has_audio)
            cta = root / "final" / "cta.txt"
            from muse_factory.media import _font
            if _font():
                self.assertEqual(cta.read_text(encoding="utf-8"), "Đặt hàng hôm nay: quà tặng!")
            plain = finish_video(src, root / "final" / "plain.mp4", aspect="9:16")
            self.assertAlmostEqual(probe(plain).seconds, info.seconds - CTA_HOLD, delta=0.15)   # no card, no hold

    def test_cta_with_percent_sign(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "raw.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc=size=720x1280:rate=24:duration=4", "-pix_fmt", "yuv420p", str(src)],
                           check=True, capture_output=True)
            finish_video(src, root / "final" / "ad.mp4", aspect="9:16", cta="Giảm 20% hôm nay")


if __name__ == "__main__":
    unittest.main()
