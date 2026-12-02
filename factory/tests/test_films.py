from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from muse_factory import films
from muse_factory.characters import new_character, set_voice
from muse_factory.client import MuseClient
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.films import (Library, add_take, cast_map, chain_flags, join_plan, new_film, pick_take,
                                produce_episode, scene_specs,
                                shot_prompt)
from muse_factory.jobs import JobSpec
from muse_factory.runner import Runner, continuity_prompt
from muse_factory.store import DONE, JobRow, Store
from muse_factory.writer import clean_episode

from fake_server import FakeMuse
from test_runner import FakeTime, ok_video

SID = re.compile(r"^t01-s[0-9a-f]{6}$")


class FilmTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.settings = Settings(api_key="k", poll_interval=5, output_dir=root / "out",
                                 db_path=root / "out" / "f.db")
        self.lib = Library(self.settings)
        self.lan = new_character(self.lib, "Lan", "tóc dài, áo dài trắng", [(b"img1", ".jpg")])
        self.minh = new_character(self.lib, "Minh", "", [(b"img2", ".png"), (b"img3", ".png")])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def film(self, chain: bool) -> dict:
        film = new_film(self.lib, {"title": "Hẹn ước", "cast": [self.lan["id"], self.minh["id"]],
                                   "chain": chain, "episodes": 2, "scenes": 2})
        names = {"lan": "Lan", "minh": "Minh"}
        eps = [clean_episode({"title": "Gặp gỡ", "scenes": [
            {"shot": "Lan đứng dưới mưa", "characters": ["lan"], "speaker": "Lan", "dialogue": "Anh tới rồi?"},
            {"shot": "Minh chạy tới", "characters": ["Minh", "Lan"], "speaker": "", "dialogue": ""},
        ]}, names, 1)]
        return self.lib.update_film(film["id"], episodes=eps, script_status="ready")

    def scene(self, film: dict, n: int) -> dict:
        return film["episodes"][0]["scenes"][n]

    # ---- Veo-style audio: each clip names its foley and room tone, never extra voices or music
    def test_scene_sound_becomes_a_short_audio_line_without_voices(self) -> None:
        film = self.film(chain=False)
        eps = [clean_episode({"title": "Kho", "scenes": [
            {"shot": "Lan đặt thùng xuống", "characters": ["Lan"], "speaker": "Lan", "dialogue": "Xong rồi",
             "sound": "thùng carton đặt xuống bịch, tiếng người nói chuyện xa, xe nâng rì rì"},
            {"shot": "Minh đi qua kho", "characters": ["Minh"]}]}, {"lan": "Lan", "minh": "Minh"}, 1)]
        film = self.lib.update_film(film["id"], episodes=eps)
        self.assertEqual(eps[0]["scenes"][0]["sound"][:24], "thùng carton đặt xuống b")
        talk, quiet = (s.prompt for s in films.scene_specs(self.lib, film))
        self.assertIn("ÂM THANH: thùng carton đặt xuống bịch, xe nâng rì rì, tiếng động khớp hành động", talk)
        self.assertNotIn("nói chuyện", talk)                      # a second voice would break "one voice"
        self.assertIn("ÂM THANH: âm nền tự nhiên của bối cảnh", quiet)
        self.assertIn("không nhạc", quiet)                       # music is mixed in post
        stills = films.shot_prompt(self.lib, film, eps[0]["scenes"][1], films.cast_map(self.lib, film),
                                   keyframe=None, chain=False, for_image=True)[0]
        self.assertNotIn("ÂM THANH", stills)                     # pictures have no sound

    # ---- face lock: new shots with people start from a checked still
    def test_keyframe_todo_picks_unrendered_new_shots_with_people(self) -> None:
        film = films.ensure_scene_ids(self.lib, self.film(chain=True))
        first, second = (s["id"] for s in film["episodes"][0]["scenes"])
        self.assertEqual(films.keyframe_todo(self.lib, film, set()), [first])      # the second one is chained
        self.assertEqual(films.keyframe_todo(self.lib, film, {films.base_job(1, self.scene(film, 0))}), [])
        self.assertEqual(films.keyframe_todo(self.lib, {**film, "chain": False}, set()), [first, second])
        self.assertEqual(films.keyframe_todo(self.lib, {**film, "face_lock": False}, set()), [])

    def test_face_photos_leave_only_the_clothes_in_the_look(self) -> None:
        look = "Nam, 27 tuổi, mặt gầy, kính gọng đen. Trang phục: áo hoodie xám, quần kaki be; dáng mảnh"
        self.assertEqual(films.outfit_only(look), "Trang phục: áo hoodie xám, quần kaki be")
        self.assertEqual(films.wear_in_shot("Lan (áo dài trắng, kính gọng đen) cười. Minh (35 tuổi) đi.", ["Lan", "Minh"]),
                         "Lan (áo dài trắng) cười. Minh đi.")       # photos give the face, text gives the clothes
        self.assertEqual(films.wear_in_shot("Lan mặc áo dài, đeo kính gọng đen cũ, ngồi xuống.", ["Lan"]),
                         "Lan mặc áo dài, ngồi xuống.")
        from muse_factory.writer import PHOTO_NOTE, _cast
        self.assertIn(f"- Lan ({PHOTO_NOTE}): tóc dài, áo dài trắng", _cast(self.lib, self.film(chain=False))[2])
        prompt = scene_specs(self.lib, self.film(chain=False))[1].prompt
        self.assertIn("KHÔNG TRỘN MẶT: Minh, Lan là 2 người khác nhau", prompt)
        self.assertLess(prompt.index("KHOÁ NHÂN VẬT"), prompt.index("CẢNH:"))    # who is who comes first

    def test_a_shot_starting_on_a_picture_keeps_the_clothes_in_it(self) -> None:
        second = scene_specs(self.lib, self.film(chain=True))[1].prompt      # continues from Lan's scene
        self.assertIn("Trang phục giữ đúng như Lan đang mặc trong [图1]", second)
        self.assertNotIn("cố định cả phim (cùng màu, kiểu, chất liệu ở mọi cảnh): tóc dài", second)
        fresh = scene_specs(self.lib, self.film(chain=False))[1].prompt      # a new shot: the written look
        self.assertIn("cố định cả phim (cùng màu, kiểu, chất liệu ở mọi cảnh): tóc dài, áo dài trắng", fresh)

    def test_takes_per_scene_adds_the_missing_takes_once(self) -> None:
        film = self.film(chain=False)
        self.assertEqual(films.ensure_takes(self.lib, film["id"], 3), 4)      # 2 scenes x 2 extra takes
        self.assertEqual(films.ensure_takes(self.lib, film["id"], 3), 0)      # already there
        scenes = self.lib.film(film["id"])["episodes"][0]["scenes"]
        self.assertEqual(scenes[0]["takes"], [f"{films.base_job(1, scenes[0])}-b2", f"{films.base_job(1, scenes[0])}-b3"])
        jobs = {s.job_id for s in scene_specs(self.lib, self.lib.film(film["id"]))}
        self.assertEqual(len(jobs), 6)                                          # every take is rendered

    # ---- scene prompts / specs
    def test_scene_prompts_carry_faces_dialogue_and_groups(self) -> None:
        specs = scene_specs(self.lib, self.film(chain=False))
        self.assertEqual(len(specs), 2)
        self.assertTrue(all(SID.match(s.job_id) for s in specs))
        first, second = specs
        self.assertEqual(first.group, "tap01")
        self.assertEqual((first.order, second.order), (1, 2))
        self.assertIn('THOẠI CHÍNH XÁC (tiếng Việt): chỉ Lan nói "Anh tới rồi?"', first.prompt)
        self.assertIn("KHOÁ NHÂN VẬT Lan: giống hệt chủ thể trong [图1], là cùng một người/con vật", first.prompt)
        self.assertIn("không làm đẹp, không trẻ hoá", first.prompt)
        self.assertIn("trang phục cố định cả phim (cùng màu, kiểu, chất liệu ở mọi cảnh): tóc dài, áo dài trắng.", first.prompt)
        self.assertEqual(len(second.images), 3)   # Minh: 2 photos, Lan: 1
        self.assertIn("KHOÁ NHÂN VẬT Minh: giống hệt chủ thể trong [图1][图2]", second.prompt)
        self.assertIn("KHOÁ NHÂN VẬT Lan: giống hệt chủ thể trong [图3]", second.prompt)
        self.assertEqual((second.after, second.chain), ("", False))

    def test_job_ids_stay_stable_when_scenes_move(self) -> None:
        film = self.film(chain=False)
        before = [s.job_id for s in scene_specs(self.lib, film)]
        eps = film["episodes"]
        eps[0]["scenes"].reverse()
        moved = self.lib.update_film(film["id"], episodes=eps)
        after = [s.job_id for s in scene_specs(self.lib, moved)]
        self.assertEqual(after, list(reversed(before)))

    def test_chained_scene_reserves_first_image_for_previous_frame(self) -> None:
        film = self.film(chain=True)
        first, second = scene_specs(self.lib, film)
        self.assertEqual((second.after, second.chain), (first.job_id, True))
        self.assertIn("⟦LIỀN MẠCH: [图1] là khung hình cuối của cảnh trước", second.prompt)
        self.assertIn("KHOÁ NHÂN VẬT Minh: giống hệt chủ thể trong [图2][图3]", second.prompt)   # both photos
        self.assertIn("KHOÁ NHÂN VẬT Lan: giống hệt chủ thể trong [图4]", second.prompt)
        self.assertIn("kể cả khi mặt trong [图1] hơi khác", second.prompt)
        dropped = continuity_prompt(second.prompt, has_frame=False)
        self.assertNotIn("khung hình cuối của cảnh trước", dropped)
        self.assertNotIn("hơi khác", dropped)
        self.assertIn("KHOÁ NHÂN VẬT Minh: giống hệt chủ thể trong [图1][图2]", dropped)
        kept = continuity_prompt(second.prompt, has_frame=True)
        self.assertNotIn("⟦", kept)
        self.assertIn("chủ thể trong [图2]", kept)

    def test_chained_scene_asks_for_the_previous_tail_clip(self) -> None:
        film = self.film(chain=True)
        self.assertTrue(film["chain_tail"])                        # on by default for new chained films
        _first, second = scene_specs(self.lib, film)
        self.assertIn("⟪[视频1] là 2.5 giây cuối của cảnh trước", second.prompt)
        with_tail = continuity_prompt(second.prompt, has_frame=True, has_tail=True)
        self.assertIn("[视频1] là 2.5 giây cuối", with_tail)
        self.assertNotIn("⟪", with_tail)
        self.assertNotIn("giây cuối", continuity_prompt(second.prompt, has_frame=True))
        self.assertNotIn("giây cuối", continuity_prompt(second.prompt, has_frame=False))
        # a style clip already holds [视频1], so the tail is [视频2] (appended after it by the runner)
        prompt, refs = shot_prompt(self.lib, film, self.scene(film, 1), cast_map(self.lib, film), keyframe=None,
                                   chain=True, style_clip="mau.mp4")
        self.assertIn("⟪[视频2] là", prompt)
        self.assertEqual(refs[-1], "mau.mp4")
        # films made before this option (or with it off) keep their prompts, so finished scenes stay done
        old = self.lib.update_film(film["id"], chain_tail=False)
        self.assertNotIn("⟪", scene_specs(self.lib, old)[1].prompt)
        self.assertFalse(new_film(self.lib, {"title": "x", "cast": [], "chain": False})["chain_tail"])

    def long_take(self, people: bool, places: list[str]) -> dict:
        film = new_film(self.lib, {"title": "Một cú máy", "cast": [self.lan["id"]], "chain": True,
                                   "episodes": 1, "scenes": len(places)})
        scenes = [{"shot": f"Cảnh {i}", "location": place, "characters": ["Lan"] if people else []}
                  for i, place in enumerate(places)]
        eps = [clean_episode({"title": "Dài", "scenes": scenes}, {"lan": "Lan"}, 1)]
        return self.lib.update_film(film["id"], episodes=eps, script_status="ready")

    def test_long_chain_reanchors_faces_but_not_empty_shots(self) -> None:
        film = self.long_take(True, ["Quán cà phê"] * 7)
        self.assertEqual(chain_flags(self.lib, film, film["episodes"][0]["scenes"]),
                         [False, True, True, True, True, False, True])     # MAX_CHAIN = 4, then re-anchor
        specs = scene_specs(self.lib, film)
        self.assertEqual((specs[5].chain, specs[5].after), (False, ""))
        film = self.long_take(False, ["Quán cà phê"] * 7)
        self.assertEqual(chain_flags(self.lib, film, film["episodes"][0]["scenes"]), [False] + [True] * 6)

    def test_new_shot_size_is_a_cut_not_a_chained_continuation(self) -> None:
        film = self.long_take(False, ["Văn phòng"] * 4)
        scenes = film["episodes"][0]["scenes"]
        for scene, size in zip(scenes, ["cận cảnh", "toàn cảnh", "flycam", "cận đồ vật (insert)"]):
            scene["size"] = size
        film = self.lib.save_film(film)
        scenes = film["episodes"][0]["scenes"]
        # close-up -> wide would race the camera out of the last frame; wide -> flycam continues; insert is fresh
        self.assertEqual(chain_flags(self.lib, film, scenes), [False, False, True, False])
        self.assertEqual(join_plan(self.lib, film, scenes)[0], ["cut", "seamless", "cut"])
        self.assertEqual(films.episode_title(1, "Tập 1: Văn phòng"), "Tập 1: Văn phòng")
        self.assertEqual(films.episode_title(2, "tập 02 - Kho cũ"), "Tập 2: Kho cũ")
        self.assertEqual(films.episode_title(3, "Tập 3"), "Tập 3")
        self.assertEqual(films.episode_title(4, "Tập thể dục buổi sáng"), "Tập 4: Tập thể dục buổi sáng")

    def test_anatomy_wardrobe_and_link_lines(self) -> None:
        film = self.film(chain=False)
        scene = {**self.scene(film, 1), "link": "nhìn theo ánh mắt Lan"}
        prompt, _ = shot_prompt(self.lib, film, scene, cast_map(self.lib, film), keyframe=None, chain=False)
        self.assertIn("mỗi người đúng 2 tay, 2 chân", prompt)
        self.assertIn("Quần áo là vải thật", prompt)
        self.assertIn("da có lỗ chân lông", prompt)                    # live-action style
        self.assertIn("NỐI VỚI CẢNH TRƯỚC: nhìn theo ánh mắt Lan.", prompt)
        cartoon = {**film, "style": "hoat-hinh-3d"}
        prompt, _ = shot_prompt(self.lib, cartoon, scene, cast_map(self.lib, film), keyframe=None, chain=False)
        self.assertNotIn("da có lỗ chân lông", prompt)
        self.assertIn("2 tay", prompt)

    def test_hard_constraints_close_the_prompt_in_their_own_paragraph(self) -> None:
        film = self.film(chain=False)
        prompt, _ = shot_prompt(self.lib, film, self.scene(film, 1), cast_map(self.lib, film), keyframe=None,
                                chain=False)
        body, _, hard = prompt.rpartition("\n\n")
        self.assertTrue(hard.startswith("GIẢI PHẪU VÀ TRANG PHỤC"))
        self.assertTrue(hard.endswith(films.NO_TEXT))
        self.assertNotIn("GIẢI PHẪU", body)
        self.assertIn("không đổi mặt nhân vật", hard)

    def test_reference_scope_follows_written_look(self) -> None:
        specs = scene_specs(self.lib, self.film(chain=False))
        lan = specs[0].prompt   # Lan has a written look: clothes follow it, not the photo
        self.assertIn("Từ [图1] chỉ lấy mặt, tóc, da, vóc dáng; quần áo theo mô tả trên, không theo quần áo "
                      "hay nền trong ảnh.", lan)
        self.assertIn("Từ [图1][图2] lấy mặt, tóc, da, vóc dáng và giữ quần áo như trong ảnh", specs[1].prompt)

    def test_end_state_closes_the_shot_and_opens_the_next(self) -> None:
        film = self.film(chain=True)
        film["episodes"][0]["scenes"][0]["end_state"] = "Lan đứng bên trái khung, nhìn sang phải"
        film = self.lib.save_film(film)
        first, second = scene_specs(self.lib, film)
        self.assertIn("KẾT THÚC Ở: Lan đứng bên trái khung, nhìn sang phải.", first.prompt)
        start = "Bắt đầu đúng từ trạng thái cuối cảnh trước: Lan đứng bên trái khung, nhìn sang phải."
        self.assertIn(start, second.prompt)
        self.assertIn("CẢNH: ⟦Từ khoảnh khắc trong [图1], chuyển động bắt đầu: ⟧Minh chạy tới", second.prompt)
        kept = continuity_prompt(second.prompt, has_frame=True)
        self.assertIn(start, kept)
        self.assertIn("CẢNH: Từ khoảnh khắc trong [图1], chuyển động bắt đầu: Minh chạy tới", kept)
        dropped = continuity_prompt(second.prompt, has_frame=False)
        self.assertNotIn("trạng thái cuối cảnh trước", dropped)
        self.assertNotIn("khoảnh khắc", dropped)
        self.assertIn("CẢNH: Minh chạy tới", dropped)
        self.assertNotIn("  ", dropped)
        self.assertNotIn("[图4]", dropped)

    def test_close_up_gets_a_stable_micro_expression(self) -> None:
        film = self.film(chain=False)
        scene = {**self.scene(film, 0), "size": "cận cảnh", "mood": "căng thẳng, lo lắng"}
        chars = cast_map(self.lib, film)
        prompt, _ = shot_prompt(self.lib, film, scene, chars, keyframe=None, chain=False)
        face = films.expression(scene)
        self.assertIn(face, films.EXPRESSIONS["lo lắng"][1])
        self.assertIn(f"BIỂU CẢM: {face}.", prompt)
        self.assertEqual(prompt, shot_prompt(self.lib, film, scene, chars, keyframe=None, chain=False)[0])
        self.assertEqual(films.expression({**scene, "mood": "rất vui"}),
                         films.expression({**scene, "mood": "vui"}))        # same scene id -> same pick
        wide, _ = shot_prompt(self.lib, film, {**scene, "size": "toàn cảnh"}, chars, keyframe=None, chain=False)
        self.assertNotIn("BIỂU CẢM", wide)
        self.assertEqual(films.expression({**scene, "mood": "bình thường"}), "")
        self.assertEqual(films.expression({**scene, "size": "cận đồ vật (insert)"}), "")

    def test_follow_sample_shots_one_scene_per_shot(self) -> None:
        film = self.film(chain=False)
        self.assertTrue(film["auto_render"])                           # new films render by themselves
        self.assertFalse(film["follow_samples"])                       # needs a sample folder
        film = self.lib.update_film(film["id"], sample_folder="f1", follow_samples=True)

        class Samples:
            def style_text(self, _fid: str) -> str:
                return "nhịp nhanh"

            def style_segments(self, _fid: str) -> list[str]:
                return ["/m/a.mp4", "/m/b.mp4"]

            def follow_segments(self, _fid: str) -> list[tuple[str, float]]:
                return [("/m/a.mp4", 3.2), ("/m/b.mp4", 7.6)]

        first, second = scene_specs(self.lib, film, Samples())
        self.assertEqual((first.duration, second.duration), (4, 8))     # timing from each sample shot
        self.assertEqual(first.images[-1], "/m/a.mp4")
        self.assertEqual(second.images[-1], "/m/b.mp4")
        self.assertIn("LÀM THEO CẢNH MẪU [视频1]", first.prompt)
        self.lib.update_film(film["id"], follow_samples=False)
        plain = scene_specs(self.lib, self.lib.film(film["id"]), Samples())[0]
        self.assertIn("MẪU PHONG CÁCH: [视频1]", plain.prompt)            # style only, scene's own timing
        self.assertEqual(plain.duration, 10)

    def test_one_fixed_voice_per_character_and_silent_listeners(self) -> None:
        film = self.film(chain=False)
        film["identity"] = {"characters": [
            {"name": "Lan", "look": "cô gái 25 tuổi, áo dài trắng", "voice": "giọng nữ miền Bắc, trong, nói chậm",
             "cid": self.lan["id"]},
            {"name": "Minh", "look": "chàng trai 27 tuổi, sơ mi xanh", "cid": self.minh["id"]}], "locations": []}
        chars = cast_map(self.lib, film)
        both = {**self.scene(film, 1), "characters": ["Minh", "Lan"], "speaker": "Minh", "dialogue": "Anh đây."}
        prompt, _ = shot_prompt(self.lib, film, both, chars, keyframe=None, chain=False)
        self.assertIn('chỉ Minh nói "Anh đây."', prompt)
        self.assertIn("Lan im lặng, miệng khép", prompt)                 # the listener does not talk
        minh_voice = films.voice_text(self.lib, film, "Minh", chars)
        self.assertTrue(minh_voice.startswith("giọng nam"))              # from "chàng trai" in the look
        self.assertEqual(minh_voice, films.voice_text(self.lib, film, "Minh", chars))   # same every scene
        self.assertIn(f"GIỌNG Minh (giống hệt mọi cảnh trong phim): {minh_voice}.", prompt)
        lan = {**both, "speaker": "Lan", "dialogue": "Em đây."}
        prompt, _ = shot_prompt(self.lib, film, lan, chars, keyframe=None, chain=False)
        self.assertIn("giọng nữ miền Bắc, trong, nói chậm", prompt)        # the bible's voice wins
        quiet = {**both, "speaker": "", "dialogue": ""}
        prompt, _ = shot_prompt(self.lib, film, quiet, chars, keyframe=None, chain=False)
        self.assertIn("KHÔNG THOẠI: không ai nói", prompt)
        self.assertIn("trang phục cố định cả phim", prompt)

    def test_identity_keeps_the_first_voice(self) -> None:
        from muse_factory import identity
        film = {"identity": None}
        ident = identity.merge(film, [{"name": "Lan", "look": "cô gái", "voice": "giọng nữ trong"}], [], [])
        film["identity"] = ident
        ident = identity.merge(film, [{"name": "Lan", "look": "khác", "voice": "giọng khác"}], [], [])
        self.assertEqual(ident["characters"][0]["voice"], "giọng nữ trong")

    def test_join_plan_reads_like_an_editor(self) -> None:
        film = self.long_take(True, ["Quán cà phê", "Quán cà phê", "Bờ hồ, hoàng hôn", "Bờ hồ, đêm"])
        scenes = film["episodes"][0]["scenes"]
        joins, groups = join_plan(self.lib, film, scenes)
        self.assertEqual(joins, ["seamless", "scene", "seamless"])
        self.assertEqual(groups, ["quán cà phê", "quán cà phê", "bờ hồ", "bờ hồ"])
        film = self.lib.update_film(film["id"], chain=False)
        self.assertEqual(join_plan(self.lib, film, scenes)[0], ["cut", "scene", "cut"])

    def test_keyframe_is_image_one_and_disables_chain(self) -> None:
        film = self.film(chain=True)
        scene = self.scene(film, 1)
        kdir = self.lib.film_dir(film["id"]) / "keyframes"
        kdir.mkdir(parents=True)
        (kdir / "k.webp").write_bytes(b"webp")
        film["episodes"][0]["scenes"][1]["keyframe"] = "k.webp"
        film = self.lib.save_film(film)
        second = scene_specs(self.lib, film)[1]
        self.assertFalse(second.chain)
        self.assertEqual(second.after, "")
        self.assertTrue(second.images[0].endswith("k.webp"))
        self.assertIn("KHUNG MỞ ĐẦU: [图1]", second.prompt)
        self.assertIn("CẢNH: Từ khoảnh khắc trong [图1], chuyển động bắt đầu: Minh chạy tới", second.prompt)
        self.assertIn("chủ thể trong [图2][图3]", second.prompt)
        self.assertNotIn("⟦", second.prompt)
        self.assertEqual(scene["id"], self.scene(film, 1)["id"])

    def test_voice_lock_and_style_clip_tokens(self) -> None:
        film = self.film(chain=False)
        set_voice(self.lib, self.lan["id"], b"ID3voice", ".mp3")
        self.lib.update_character(self.lan["id"], voice_desc="giọng miền Bắc, trầm")
        chars = cast_map(self.lib, film)
        prompt, refs = shot_prompt(self.lib, film, self.scene(film, 0), chars, keyframe=None, chain=False,
                                   style_note="Nhịp nhanh.", style_clip="mau.mp4")
        self.assertIn("KHOÁ GIỌNG Lan: giọng giống hệt giọng trong [音频1]", prompt)
        self.assertIn("giọng miền Bắc, trầm", prompt)
        self.assertIn("MẪU PHONG CÁCH: [视频1]", prompt)
        self.assertIn("Nhịp nhanh.", prompt)
        self.assertTrue(refs[-2].endswith("giong.mp3"))
        self.assertEqual(refs[-1], "mau.mp4")
        # a silent scene carries no voice
        silent, silent_refs = shot_prompt(self.lib, film, self.scene(film, 1), chars, keyframe=None, chain=False)
        self.assertNotIn("[音频1]", silent)
        self.assertFalse(any(r.endswith(".mp3") for r in silent_refs))

    def test_image_prompt_has_no_dialogue_voice_or_chain(self) -> None:
        film = self.film(chain=True)
        set_voice(self.lib, self.lan["id"], b"ID3voice", ".mp3")
        prompt, refs = shot_prompt(self.lib, film, self.scene(film, 0), cast_map(self.lib, film),
                                   keyframe=None, chain=True, for_image=True, style_clip="x.mp4")
        for absent in ("THOẠI", "[音频1]", "⟦", "[视频1]"):
            self.assertNotIn(absent, prompt)
        self.assertIn("chủ thể trong [图1]", prompt)
        self.assertFalse(any(r.endswith((".mp3", ".mp4")) for r in refs))

    def test_takes_follow_base_scene_and_pick(self) -> None:
        film = self.film(chain=True)
        sid = self.scene(film, 1)["id"]
        take = add_take(self.lib, film["id"], sid)
        self.assertTrue(take.endswith("-b2"))
        specs = {s.job_id: s for s in scene_specs(self.lib, self.lib.film(film["id"]))}
        base = next(j for j in specs if j.endswith(sid))
        self.assertEqual(specs[take].group, "")
        self.assertEqual((specs[take].after, specs[take].chain), (specs[base].after, specs[base].chain))
        self.assertIn("PHIÊN BẢN 2", specs[take].prompt)
        body, _sep, rules = specs[take].prompt.rpartition("\n\n")
        self.assertIn("PHIÊN BẢN 2", body)                       # before the hard-constraints paragraph
        self.assertNotIn("PHIÊN BẢN", rules)
        self.assertIn("Minh chạy tới. MÁY QUAY", specs[base].prompt)   # shot text always ends a sentence
        add_take(self.lib, film["id"], sid)
        add_take(self.lib, film["id"], sid)
        with self.assertRaises(films.FactoryError):
            add_take(self.lib, film["id"], sid)
        picked = pick_take(self.lib, film["id"], sid, take)
        self.assertEqual(picked["episodes"][0]["scenes"][1]["pick"], take)
        back = pick_take(self.lib, film["id"], sid, base)
        self.assertIsNone(back["episodes"][0]["scenes"][1]["pick"])
        with self.assertRaises(LookupError):
            pick_take(self.lib, film["id"], sid, "t01-nope")

    def test_plan_length_from_minutes(self) -> None:
        self.assertEqual(films.plan_length(1), (1, 6))
        self.assertEqual(films.plan_length(2), (1, 12))
        self.assertEqual(films.plan_length(10), (5, 12))
        eps, per = films.plan_length(60)
        self.assertEqual((eps, per), (30, 12))
        eps, per = films.plan_length(180)
        self.assertGreaterEqual(eps * per, 1080)
        film = new_film(self.lib, {"title": "Dài", "minutes": 30})
        self.assertEqual(film["episodes_planned"] * film["scenes_per_episode"], 180)

    def test_new_film_defaults(self) -> None:
        film = new_film(self.lib, {"title": "X", "genre": "tong-tai", "style": "nope"})
        self.assertEqual(film["genre"], "tong-tai")
        self.assertEqual(film["style"], "dien-anh")
        self.assertEqual(film["post"], films.POST_DEFAULTS)
        with self.assertRaises(films.FactoryError):
            new_film(self.lib, {"title": ""})
        with self.assertRaises(LookupError):
            new_film(self.lib, {"title": "Y", "cast": ["0000nope"]})

    # ---- long quick videos (contract owned by another session) ----
    def test_long_video_splits_into_chained_parts(self) -> None:
        self.assertEqual(films.long_parts(300), [10] * 30)
        self.assertEqual(films.long_parts(25), [10, 10, 5])
        client = mock.Mock(spec=MuseClient)
        client.chat.return_value = json.dumps({"beats": ["mở cửa", {"shot": "pha cà phê"}]})
        beats = films.plan_beats(client, 'Ông chủ nói "Chào"', 3, 25)
        self.assertEqual(beats[:2], ["mở cửa", "pha cà phê"])
        self.assertEqual(beats[2], films.GENERIC_BEAT)      # padded when Muse returns too few
        specs = films.long_specs("quán cà phê", "9:16", 25, ("a.png",), "0101-1", beats)
        self.assertEqual([s.duration for s in specs], [10, 10, 5])
        self.assertEqual([s.after for s in specs], ["", "0101-1-d01", "0101-1-d02"])
        self.assertEqual([s.chain for s in specs], [False, True, True])
        self.assertEqual(specs[0].images, ("a.png",))
        self.assertEqual(specs[1].images, ())
        self.assertEqual({s.group for s in specs}, {"0101-1"})
        self.assertIn("⟦", specs[1].prompt)
        self.assertNotIn("[图1]", continuity_prompt(specs[1].prompt, has_frame=False))
        # library characters: their faces ride on EVERY part, so a long video cannot forget them
        people = [("Lan", "áo đỏ", ("lan.jpg",))]
        locked = films.long_specs("quán cà phê", "9:16", 25, ("a.png", "b.mp4"), "0101-2", beats, people=people)
        self.assertEqual(locked[0].images, ("a.png", "b.mp4", "lan.jpg"))
        self.assertEqual([s.images for s in locked[1:]], [("lan.jpg",), ("lan.jpg",)])
        self.assertIn("KHOÁ NHÂN VẬT Lan: giống hệt chủ thể trong [图2],", locked[0].prompt)
        self.assertIn("KHOÁ NHÂN VẬT Lan: giống hệt chủ thể trong [图2],", locked[1].prompt)  # [图1] = frame
        self.assertIn("chủ thể trong [图1],", continuity_prompt(locked[1].prompt, has_frame=False))

    def test_plan_beats_survives_muse_failure(self) -> None:
        client = mock.Mock(spec=MuseClient)
        client.chat.side_effect = films.ApiError(502, "down")
        self.assertEqual(films.plan_beats(client, "ý tưởng", 2, 20), ["ý tưởng", films.GENERIC_BEAT])


class LengthPlanTest(unittest.TestCase):
    """How a film length becomes episodes x scenes, for every split mode and the limits."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_plan_length_cases(self) -> None:
        cases = {(1, 2): (1, 6), (3, 2): (2, 9), (7, 2): (4, 11), (13, 2): (7, 12), (60, 2): (30, 12),
                 (60, 1): (60, 6), (60, 5): (12, 30), (300, 2): (60, 30), (10000, 2): (60, 30),
                 (0.1, 2): (1, 2), (2, 2): (1, 12), (60, 99): (12, 30), (60, 0.1): (60, 6)}
        for (minutes, ep_min), want in cases.items():
            self.assertEqual(films.plan_length(minutes, ep_min), want, (minutes, ep_min))

    def test_scene_counts_sum_exactly_and_stay_balanced(self) -> None:
        for minutes, ep_min in ((1, 2), (3, 2), (7, 2), (13, 2), (60, 2), (60, 1), (60, 5), (300, 2), (10000, 2)):
            eps, per = films.plan_length(minutes, ep_min)
            total = min(1800, max(2, round(minutes * 6)))
            counts = films.scene_counts(total, eps)
            self.assertEqual(sum(counts), total, minutes)
            self.assertEqual(len(counts), eps)
            self.assertLessEqual(max(counts), per)
            self.assertLessEqual(max(counts) - min(counts), 1)
        self.assertEqual(films.scene_counts(78, 7), [12, 11, 11, 11, 11, 11, 11])
        self.assertEqual(films.scene_counts(3, 5), [1, 1, 1, 1, 1])           # never fewer scenes than episodes
        self.assertEqual(films.scene_counts(5, 0), [5])

    def test_new_film_split_modes(self) -> None:
        auto = new_film(self.lib, {"title": "A", "minutes": 13})
        self.assertEqual((auto["split"], auto["target_scenes"]), ("auto", 78))
        self.assertEqual(sum(auto["scene_counts"]), 78)
        self.assertEqual(len(auto["scene_counts"]), auto["episodes_planned"])
        ep1 = new_film(self.lib, {"title": "B", "minutes": 3, "split": "ep1"})
        self.assertEqual((ep1["episodes_planned"], ep1["scene_counts"], ep1["episode_minutes"]), (3, [6, 6, 6], 1.0))
        ep5 = new_film(self.lib, {"title": "C", "minutes": 60, "split": "ep5"})
        self.assertEqual((ep5["episodes_planned"], ep5["scenes_per_episode"]), (12, 30))
        ep3 = new_film(self.lib, {"title": "D", "minutes": 10, "split": "ep3"})
        self.assertEqual(sum(ep3["scene_counts"]), 60)
        self.assertLessEqual(max(ep3["scene_counts"]), 18)
        custom = new_film(self.lib, {"title": "E", "split": "custom", "minutes": 60, "episodes": 4, "scenes": 7})
        self.assertEqual((custom["episodes_planned"], custom["scenes_per_episode"]), (4, 7))
        self.assertEqual((custom["scene_counts"], custom["target_scenes"]), ([], None))
        legacy = new_film(self.lib, {"title": "F", "episodes": 2, "scenes": 5})    # no minutes -> custom
        self.assertEqual((legacy["split"], legacy["episodes_planned"], legacy["scenes_per_episode"]), ("custom", 2, 5))
        huge = new_film(self.lib, {"title": "G", "minutes": 10000})
        self.assertEqual((huge["episodes_planned"], huge["target_scenes"]), (60, 1800))
        clamped = new_film(self.lib, {"title": "H", "split": "custom", "episodes": 999, "scenes": 999})
        self.assertEqual((clamped["episodes_planned"], clamped["scenes_per_episode"]), (60, 30))
        odd = new_film(self.lib, {"title": "I", "minutes": 5, "split": "weird"})
        self.assertEqual(odd["split"], "auto")
        with self.assertRaises(films.FactoryError):
            new_film(self.lib, {"title": "J", "minutes": "abc"})

    def test_episode_target_uses_counts_then_falls_back(self) -> None:
        film = {"scene_counts": [12, 11], "scenes_per_episode": 12}
        self.assertEqual([films.episode_target(film, e) for e in (1, 2, 3, 0)], [12, 11, 12, 12])
        self.assertEqual(films.episode_target({"scene_counts": [], "scenes_per_episode": 7}, 1), 7)

    def test_film_plan_costs(self) -> None:
        film = new_film(self.lib, {"title": "K", "minutes": 13})
        plan = films.film_plan(film)
        self.assertEqual((plan["scenes"], plan["renders"], plan["free_weeks"], plan["written"]), (78, 78, 3, False))
        self.assertAlmostEqual(plan["minutes"], round(78 * films.SCENE_SECONDS / 60, 1))
        self.assertEqual(plan["disk_mb"], 78 * films.MB_PER_SCENE * 2)
        written = dict(film, episodes=[{"scenes": [{"takes": ["a", "b"]}, {}]}, {"scenes": [{}]}])
        plan = films.film_plan(written)
        self.assertEqual((plan["scenes"], plan["renders"], plan["episodes"], plan["written"]), (3, 5, 2, True))
        custom = new_film(self.lib, {"title": "L", "split": "custom", "episodes": 3, "scenes": 4})
        self.assertEqual(films.film_plan(custom)["scenes"], 12)


def make_clip(path: Path, seconds: float = 2) -> Path:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=size=720x1280:rate=24:duration={seconds}", "-f", "lavfi", "-i",
                    f"sine=frequency=440:duration={seconds}", "-pix_fmt", "yuv420p", "-shortest", str(path)],
                   check=True, capture_output=True)
    return path


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class VoiceLockTest(unittest.TestCase):
    """Khoá giọng: a speaker's first line alone sets the voice every later line of theirs carries."""

    def test_later_lines_wait_for_the_pilot_then_carry_its_voice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
            film = new_film(lib, {"title": "Giọng", "episodes": 1, "scenes": 3, "chain": False})
            ep = clean_episode({"title": "Một", "scenes": [
                {"shot": "Lan và Minh ở quán", "characters": ["Lan", "Minh"], "speaker": "Lan", "dialogue": "Chào"},
                {"shot": "Lan một mình", "characters": ["Lan"], "speaker": "Lan", "dialogue": "Ổn mà"},
                {"shot": "Minh cười", "characters": ["Minh"], "speaker": "Minh", "dialogue": "Ừ"}]},
                {"lan": "Lan", "minh": "Minh"}, 1)
            film = lib.update_film(film["id"], episodes=[ep])
            jobs = [films.base_job(1, s) for s in ep["scenes"]]
            self.assertEqual(films.voice_pilots(lib, film), {"lan": jobs[1], "minh": jobs[2]})   # Lan alone
            specs = {s.job_id: s for s in scene_specs(lib, film)}
            self.assertEqual(specs[jobs[0]].after, jobs[1])           # waits for Lan's voice
            self.assertEqual((specs[jobs[1]].after, specs[jobs[2]].after), ("", ""))
            self.assertEqual(specs[jobs[0]].spec_hash(), JobSpec(**{**specs[jobs[0]].__dict__, "after": ""}).spec_hash())

            clip = make_clip(root / f"{jobs[1]}.mp4")
            film = films.capture_voice(lib, film["id"], "Lan", clip, jobs[1])
            self.assertEqual(films.voice_pilots(lib, film), {"minh": jobs[2]})
            first = {s.job_id: s for s in scene_specs(lib, film)}[jobs[0]]
            self.assertEqual(first.after, "")
            self.assertTrue(first.images[-1].endswith(".mp3"))           # [音频1] = Lan's locked voice
            self.assertIn("KHOÁ GIỌNG Lan", first.prompt)
            self.assertIn("máy quay qua vai: Minh quay nghiêng", first.prompt)   # the listener's mouth is hidden
            self.assertEqual(films.voice_pilots(lib, {**film, "voice_lock": False}), {})


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class ProduceTest(unittest.TestCase):
    def test_episode_is_produced_once_with_subtitles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
            film = new_film(lib, {"title": "Ngắn", "episodes": 1, "scenes": 2})
            ep = clean_episode({"title": "Mở màn", "scenes": [
                {"shot": "a", "speaker": "Ông chủ", "dialogue": "Chào cháu"},
                {"shot": "b"}]}, {}, 1)
            film = lib.update_film(film["id"], episodes=[ep])
            clips_dir = root / "out" / "phim-x" / "clips"
            clips_dir.mkdir(parents=True)
            rows = {}
            for scene in ep["scenes"]:
                job = films.base_job(1, scene)
                clip = make_clip(clips_dir / f"{job}.mp4")
                rows[job] = JobRow("phim-x", job, JobSpec(job, "p", "9:16", 10), DONE, None, None, 1, 0,
                                   None, str(clip), 2.0)
            final = root / "out" / "phim-x" / "final"
            out = produce_episode(lib, film, rows, 1, final)
            self.assertEqual(out, final / "tap01.mp4")
            self.assertTrue(out.is_file())
            srt = (final / "tap01.srt").read_text(encoding="utf-8")
            self.assertIn("Chào cháu", srt)
            self.assertNotIn("Ông chủ", srt)
            mtime = out.stat().st_mtime
            self.assertEqual(produce_episode(lib, film, rows, 1, final), out)
            self.assertEqual(out.stat().st_mtime, mtime)       # recipe unchanged -> no re-render
            # a missing clip means the episode is not ready
            rows.pop(films.base_job(1, ep["scenes"][1]))
            self.assertIsNone(produce_episode(lib, film, rows, 1, final))


class ChainRunnerTest(unittest.TestCase):
    def test_second_scene_waits_and_starts_from_last_frame(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s = Settings(api_key="k", poll_interval=5, output_dir=root / "o", db_path=root / "o" / "f.db")
            store = Store(s.db_path)
            specs = [JobSpec("a", "cảnh 1", "9:16", 10),
                     JobSpec("b", "⟦[图1] nối tiếp.⟧ cảnh 2", "9:16", 10, after="a", chain=True)]
            store.sync("b", specs)
            clock = FakeTime()

            def fake_frame(_video: Path, dest: Path) -> Path:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"\xff\xd8jpeg")
                return dest
            with FakeMuse() as fake, mock.patch("muse_factory.runner.last_frame", fake_frame):
                Runner(replace(s, server=fake.url, max_inflight=4), MuseClient(fake.url, "k"), store, "b",
                       refs_dir=root, log=lambda _m: None, verify=ok_video,
                       clock=clock.clock, sleep=clock.sleep).run()
                created = fake.created
            store.close()
        self.assertEqual([c["prompt"] for c in created], ["cảnh 1", "[图1] nối tiếp. cảnh 2"])
        self.assertTrue(created[1]["images"][0].startswith("data:image/jpeg;base64,"))

    def run_chain(self, prompt: str, tail_fails: bool = False) -> list[dict]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s = Settings(api_key="k", poll_interval=5, output_dir=root / "o", db_path=root / "o" / "f.db")
            store = Store(s.db_path)
            store.sync("b", [JobSpec("a", "cảnh 1", "9:16", 10),
                             JobSpec("b", prompt, "9:16", 10, after="a", chain=True)])
            clock = FakeTime()

            def fake_file(data: bytes):
                def make(_video: Path, dest: Path) -> Path:
                    if tail_fails and data == b"mp4":
                        raise FactoryError("ffmpeg hỏng")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
                    return dest
                return make
            with FakeMuse() as fake, mock.patch("muse_factory.runner.last_frame", fake_file(b"\xff\xd8jpeg")), \
                    mock.patch("muse_factory.runner.tail_clip", fake_file(b"mp4")):
                Runner(replace(s, server=fake.url, max_inflight=4), MuseClient(fake.url, "k"), store, "b",
                       refs_dir=root, log=lambda _m: None, verify=ok_video,
                       clock=clock.clock, sleep=clock.sleep).run()
                created = fake.created
            store.close()
        return created

    def test_chained_scene_also_gets_the_previous_tail_clip(self) -> None:
        prompt = "⟦[图1] nối tiếp. ⟪[视频1] là đuôi cảnh trước.⟫⟧ cảnh 2"
        created = self.run_chain(prompt)
        self.assertEqual(created[1]["prompt"], "[图1] nối tiếp. [视频1] là đuôi cảnh trước. cảnh 2")
        images = created[1]["images"]
        self.assertTrue(images[0].startswith("data:image/jpeg;base64,"))    # last frame first
        self.assertTrue(images[-1].startswith("data:video/mp4;base64,"))     # tail clip = last video
        # no tail clip (ffmpeg failed): the sentence about it goes, the frame stays
        created = self.run_chain(prompt, tail_fails=True)
        self.assertEqual(created[1]["prompt"], "[图1] nối tiếp. cảnh 2")
        self.assertEqual(len(created[1]["images"]), 1)


if __name__ == "__main__":
    unittest.main()
