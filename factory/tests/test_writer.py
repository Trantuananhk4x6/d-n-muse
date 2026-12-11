from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muse_factory import writer
from muse_factory.characters import new_character
from muse_factory.client import ApiError, MuseClient
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.films import new_film
from muse_factory.library import Library

BIBLE = {"logline": "Cô gái nghèo gặp tổng tài", "world": "Sài Gòn hiện đại",
         "characters": [{"name": "Lan", "role": "nữ chính", "look": "áo sơ mi trắng"}],
         "episodes": [{"n": 1, "title": "Gặp gỡ", "hook": "Lan bị đuổi việc", "beats": "b1",
                       "twist": "t1", "cliffhanger": "c1"},
                      {"n": 2, "title": "Hiểu lầm", "hook": "h2", "beats": "b2", "twist": "t2",
                       "cliffhanger": "c2"}]}


def episode(title: str, *lines: tuple[str, str]) -> str:
    return json.dumps({"title": title, "summary": f"tóm tắt {title}", "scenes": [
        {"shot": f"cảnh {i}", "location": "quán cà phê", "size": "cận cảnh", "camera": "đẩy vào chậm",
         "characters": ["Lan"], "speaker": who, "dialogue": said} for i, (who, said) in enumerate(lines)]})


class WriterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        self.lan = new_character(self.lib, "Lan", "25 tuổi", [(b"img", ".jpg")])
        self.film = new_film(self.lib, {"title": "Tổng tài", "genre": "tong-tai", "cast": [self.lan["id"]],
                                        "episodes": 2, "scenes": 2})
        self.client = mock.Mock(spec=MuseClient)
        self.slept: list[float] = []
        patcher = mock.patch.object(writer, "_sleep", self.slept.append)  # retries must not really wait
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bible_first_then_each_episode_with_context(self) -> None:
        answers = [json.dumps(BIBLE), episode("Gặp gỡ", ("Lan", "Anh là ai?"), ("Lan", "Đi đi.")),
                   episode("Hiểu lầm", ("Lan", "Em không tin."), ("Lan", "Thôi."))]
        self.client.chat.side_effect = answers
        out = writer.write_script(self.lib, self.client, self.film["id"])
        prompts = [c.args[0] for c in self.client.chat.call_args_list]
        self.assertEqual(len(prompts), 3)
        self.assertIn("series bible", prompts[0])
        self.assertIn("Tổng tài", prompts[0])                       # genre label
        self.assertIn("Lan bị đuổi việc", prompts[1])               # episode 1 outline from the bible
        self.assertIn("Quy tắc phim ngắn", prompts[1])
        self.assertIn("Đã xảy ra", prompts[2])
        self.assertIn("tóm tắt Gặp gỡ", prompts[2])
        self.assertTrue(all(c.args[1] == writer.SYSTEM for c in self.client.chat.call_args_list))
        self.assertEqual(out["script_status"], "ready")
        self.assertEqual(out["bible"]["logline"], BIBLE["logline"])
        self.assertEqual([e["title"] for e in out["episodes"]], ["Gặp gỡ", "Hiểu lầm"])
        scene = out["episodes"][0]["scenes"][0]
        self.assertEqual((scene["size"], scene["camera"], scene["location"]),
                         ("cận cảnh", "đẩy vào chậm", "quán cà phê"))

    def test_write_script_failure_is_recorded(self) -> None:
        self.client.chat.side_effect = ApiError(502, "down")
        with self.assertRaises(ApiError):
            writer.write_script(self.lib, self.client, self.film["id"])
        film = self.lib.film(self.film["id"])
        self.assertEqual(film["script_status"], "failed")
        self.assertIn("down", film["script_error"])
        self.assertIn("Dừng ở tập 1", film["script_error"])
        self.assertIn("Viết tiếp", film["script_error"])
        self.assertEqual(self.client.chat.call_count, 3)              # transient 502: 2 retries
        self.assertEqual(self.slept, list(writer.RETRY_DELAYS))

    def test_split_script_on_episode_headings(self) -> None:
        text = "TẬP 1: Mở đầu\nLan: Chào anh.\n\nTập 2\nMinh: Anh về rồi.\n## Episode 3\nHết."
        parts = writer.split_script(text)
        self.assertEqual(len(parts), 3)
        self.assertIn("Lan: Chào anh.", parts[0])
        self.assertIn("Minh: Anh về rồi.", parts[1])
        self.assertEqual(writer.split_script("Chỉ một đoạn."), ["Chỉ một đoạn."])
        self.assertEqual(writer.split_script("   "), [])

    def test_import_script_keeps_dialogue_per_episode(self) -> None:
        self.client.chat.side_effect = [episode("Một", ("Lan", "Chào anh.")), episode("Hai", ("Lan", "Tạm biệt."))]
        out = writer.import_script(self.lib, self.client, self.film["id"],
                                   "Tập 1\nLan: Chào anh.\nTập 2\nLan: Tạm biệt.")
        prompts = [c.args[0] for c in self.client.chat.call_args_list]
        self.assertIn("GIỮ NGUYÊN", prompts[0])
        self.assertIn("Lan: Chào anh.", prompts[0])
        self.assertIn("Lan: Tạm biệt.", prompts[1])
        self.assertEqual(out["episodes_planned"], 2)
        self.assertEqual(out["script_status"], "ready")
        self.assertEqual([e["scenes"][0]["dialogue"] for e in out["episodes"]], ["Chào anh.", "Tạm biệt."])
        with self.assertRaises(FactoryError):
            writer.import_script(self.lib, self.client, self.film["id"], "  ")

    def test_rewrite_episode_uses_note_and_replaces_only_that_episode(self) -> None:
        self.client.chat.side_effect = [episode("A", ("Lan", "1")), episode("B", ("Lan", "2"))]
        writer.import_script(self.lib, self.client, self.film["id"], "Tập 1\nx\nTập 2\ny")
        self.client.chat.side_effect = [episode("B mới", ("Lan", "kịch tính"))]
        out = writer.rewrite_episode(self.lib, self.client, self.film["id"], 1, "kịch tính hơn")
        self.assertIn("kịch tính hơn", self.client.chat.call_args.args[0])
        self.assertEqual([e["title"] for e in out["episodes"]], ["A", "B mới"])
        self.assertEqual(out["script_status"], "ready")
        with self.assertRaises(LookupError):
            writer.rewrite_episode(self.lib, self.client, self.film["id"], 5, "x")

    def test_clean_scene_options_and_editor_fields(self) -> None:
        names = {"lan": "Lan"}
        scene = writer.clean_scene({"id": "s0a1b2c", "shot": "x", "size": "Cận cảnh mặt", "camera": "đẩy vào",
                                    "duration": 30, "keyframe": "k.webp", "takes": ["t01-s0a1b2c-b2"],
                                    "pick": "t01-s0a1b2c-b2", "characters": ["LAN"], "speaker": "lan",
                                    "dialogue": "“Chào”"}, names)
        self.assertEqual(scene["id"], "s0a1b2c")
        self.assertEqual((scene["size"], scene["camera"]), ("cận cảnh", "đẩy vào chậm"))
        self.assertEqual(scene["duration"], 10)
        self.assertEqual((scene["keyframe"], scene["takes"], scene["pick"]),
                         ("k.webp", ["t01-s0a1b2c-b2"], "t01-s0a1b2c-b2"))
        self.assertEqual((scene["characters"], scene["speaker"], scene["dialogue"]), (["Lan"], "Lan", "Chào"))
        other = writer.clean_scene({"id": "bad", "shot": "y", "size": "abc", "duration": 1}, names)
        self.assertRegex(other["id"], r"^s[0-9a-f]{6}$")
        self.assertEqual((other["size"], other["camera"], other["duration"]), ("trung cảnh", "máy tĩnh", 5))
        self.assertIsNone(writer.clean_scene({"shot": "  "}, names))
        self.assertIsNone(writer.clean_scene("nope", names))  # type: ignore[arg-type]

    def test_clean_scene_keeps_link_and_old_scenes_stay_valid(self) -> None:
        scene = writer.clean_scene({"shot": "x", "link": "  nhìn theo ánh mắt: Lan nhìn chiếc nhẫn " + "a" * 200}, {})
        self.assertTrue(scene["link"].startswith("nhìn theo ánh mắt: Lan"))
        self.assertEqual(len(scene["link"]), 120)
        self.assertEqual(writer.clean_scene({"shot": "x"}, {})["link"], "")   # scenes written before "link"
        self.assertEqual(writer.clean_scene(writer.clean_scene({"shot": "x", "link": "phản ứng"}, {}), {})["link"],
                         "phản ứng")                                          # survives a re-clean (rewrite/save)

    def test_clean_scene_keeps_end_state(self) -> None:
        scene = writer.clean_scene({"shot": "x", "end_state": " Lan đứng bên trái khung, nhìn sang Minh " + "a" * 200}, {})
        self.assertTrue(scene["end_state"].startswith("Lan đứng bên trái khung"))
        self.assertEqual(len(scene["end_state"]), 150)
        self.assertEqual(writer.clean_scene({"shot": "x"}, {})["end_state"], "")          # old scenes stay valid
        self.assertEqual(writer.clean_scene(writer.clean_scene({"shot": "x", "end_state": "ngồi"}, {}), {})["end_state"],
                         "ngồi")
        self.assertIn('"end_state":', writer.SCENE_FIELDS)
        for text in ("bên trái, ai bên phải khung", "cùng ống kính, cùng khoảng cách", "câu khẳng định",
                     "MỘT chuyển động máy", "nhảy thời gian", "tả vật lý, không tả hiệu ứng"):
            self.assertIn(text, writer.RULES)

    def test_prompts_carry_causality_beats_anatomy_and_link(self) -> None:
        answers = [json.dumps(BIBLE), episode("Gặp gỡ", ("Lan", "A"), ("Lan", "B")),
                   episode("Hiểu lầm", ("Lan", "C"), ("Lan", "D"))]
        self.client.chat.side_effect = answers
        writer.write_script(self.lib, self.client, self.film["id"])
        bible, ep1 = (c.args[0] for c in self.client.chat.call_args_list[:2])
        for text in ('"vì vậy"', "móc dẫn sang cảnh sau", "MỘT hành động nhỏ", "Tối đa 2-3 người",
                     "chất vải, màu, kiểu dáng", '"link":', "nhìn theo ánh mắt", "cắt khớp hình/âm", "song song"):
            self.assertIn(text, ep1)
        self.assertIn("chất vải", bible)
        self.client.chat.side_effect = [episode("C", ("Lan", "x"))]
        writer.rewrite_episode(self.lib, self.client, self.film["id"], 0, "hay hơn")
        self.assertIn('"link":', self.client.chat.call_args.args[0])

    def test_clean_episode_side_roles_speak_without_face(self) -> None:
        ep = writer.clean_episode({"scenes": [
            {"shot": "x", "characters": ["Ghost", "Lan"], "speaker": "Ghost", "dialogue": "hi"},
            {"shot": "", "characters": []},
        ]}, {"lan": "Lan"}, 3)
        self.assertEqual(ep["title"], "Tập 3")
        self.assertEqual(len(ep["scenes"]), 1)
        self.assertEqual(ep["scenes"][0]["characters"], ["Lan"])
        self.assertEqual((ep["scenes"][0]["speaker"], ep["scenes"][0]["dialogue"]), ("Ghost", "hi"))
        with self.assertRaises(FactoryError):
            writer.clean_episode({"scenes": []}, {}, 1)

    def test_chat_retries_once_on_bad_json(self) -> None:
        self.client.chat.side_effect = ["không phải json", '{"ok": 1}']
        self.assertEqual(writer._chat(self.client, "p"), {"ok": 1})
        self.client.chat.side_effect = ["sai", "vẫn sai"]
        with self.assertRaises(FactoryError):
            writer._chat(self.client, "p")

    def test_extract_json_from_chatty_answer(self) -> None:
        data = writer.extract_json('Đây nhé:\n```json\n{"title": "A", "scenes": []}\n```')
        self.assertEqual(data["title"], "A")
        with self.assertRaises(FactoryError):
            writer.extract_json("[1, 2]")

    def test_extract_json_skips_a_cut_off_draft(self) -> None:
        text = ('Nháp: {"title": "Nháp", "scenes": [{"shot": "a"}, {"shot": "b"\n'
                'Bản cuối:\n{"title": "Cuối", "scenes": [{"shot": "a"}, {"shot": "b"}, {"shot": "c"}]}')
        data = writer.extract_json(text)
        self.assertEqual((data["title"], len(data["scenes"])), ("Cuối", 3))
        with self.assertRaises(FactoryError):
            writer.extract_json('{"title": "cụt", "scenes": [')

    def test_save_episodes_assigns_ids_and_counts(self) -> None:
        out = writer.save_episodes(self.lib, self.film["id"], [{"title": "T", "scenes": [{"shot": "a"}]}])
        self.assertEqual(out["episodes_planned"], 1)
        self.assertRegex(out["episodes"][0]["scenes"][0]["id"], r"^s[0-9a-f]{6}$")


def scenes(title: str, n: int, start: int = 0) -> str:
    return json.dumps({"title": title, "summary": f"tóm tắt {title}", "scenes": [
        {"shot": f"cảnh {start + i}", "characters": ["Lan"]} for i in range(n)]})


def outline(a: int, b: int) -> str:
    return json.dumps({"episodes": [{"n": n, "title": f"Tập {n}", "beats": f"b{n}"} for n in range(a, b + 1)]})


class LongFilmWriterTest(unittest.TestCase):
    """Long films: chunked outlines, episodes written in parts, auto split, resume, import."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        self.lan = new_character(self.lib, "Lan", "25 tuổi", [(b"img", ".jpg")])
        self.client = mock.Mock(spec=MuseClient)
        self.slept: list[float] = []
        patcher = mock.patch.object(writer, "_sleep", self.slept.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def film(self, **body: object) -> dict:
        return new_film(self.lib, {"title": "Dài", "cast": [self.lan["id"]], **body})

    def prompts(self) -> list[str]:
        return [c.args[0] for c in self.client.chat.call_args_list]

    # ---- normalize_plan
    def test_normalize_plan_edge_cases(self) -> None:
        n = writer.normalize_plan
        self.assertEqual(n([6, 8, 10], 18), [4, 6, 8])                          # too many scenes: shaved evenly
        self.assertEqual(n([30, 30], 78), [30, 30, 18])                          # all full: opens an episode
        self.assertEqual(sum(n([2] * 90, 18)), 18)                               # >60 and far too many episodes
        self.assertLessEqual(len(n([2] * 90, 18)), 9)
        self.assertEqual(n(["x", 5, "7", None], 12), [5, 7])                     # non-numeric items skipped
        self.assertEqual(n([3, 3], 1800), [30] * 60)                             # capped at 60 x 30
        self.assertEqual(n([1, 1], 4), [2, 2])                                   # below 2 is raised to 2
        for bad in ([], None, "12", {"a": 1}):
            self.assertEqual(n(bad, 10), [])
        for plan, total in (([7, 9, 11], 20), ([12] * 10, 100), ([40, 1, 9], 30)):
            got = n(plan, total)
            self.assertEqual(sum(got), total)
            self.assertTrue(all(2 <= c <= 30 for c in got))

    # ---- bible
    def test_auto_split_applies_muse_plan(self) -> None:
        film = self.film(minutes=3)                                              # 18 scenes, split auto
        self.assertEqual((film["split"], film["target_scenes"]), ("auto", 18))
        self.client.chat.side_effect = [json.dumps({"logline": "L", "plan": [10, 8], "episodes": [
            {"n": 1, "title": "A"}, {"n": 2, "title": "B"}]})]
        out = writer.write_bible(self.lib, self.client, film["id"])
        self.assertIn("TỰ CHIA TẬP", self.prompts()[0])
        self.assertIn("tổng đúng 18 cảnh", self.prompts()[0])
        self.assertEqual((out["episodes_planned"], out["scene_counts"], out["scenes_per_episode"]), (2, [10, 8], 10))

    def test_auto_split_without_plan_keeps_provisional_counts(self) -> None:
        film = self.film(minutes=3)
        provisional = film["scene_counts"]
        self.client.chat.side_effect = [json.dumps({"logline": "L", "episodes": [{"n": 1}, {"n": 2}]})]
        out = writer.write_bible(self.lib, self.client, film["id"])
        self.assertEqual(out["scene_counts"], provisional)
        self.assertEqual(sum(out["scene_counts"]), 18)

    def test_custom_split_prompt_has_no_auto_section(self) -> None:
        film = self.film(split="custom", episodes=2, scenes=3)
        self.client.chat.side_effect = [json.dumps({"logline": "L", "episodes": [{"n": 1}, {"n": 2}]})]
        writer.write_bible(self.lib, self.client, film["id"])
        self.assertNotIn("TỰ CHIA TẬP", self.prompts()[0])

    def test_outline_for_30_episodes_is_written_in_chunks(self) -> None:
        film = self.film(split="custom", episodes=30, scenes=2)
        self.client.chat.side_effect = [
            json.dumps({"logline": "L", "world": "W", "characters": [{"name": "Lan", "role": "chính"}],
                        "episodes": json.loads(outline(1, 12))["episodes"]}),
            outline(13, 24), outline(25, 30)]
        out = writer.write_bible(self.lib, self.client, film["id"])
        p = self.prompts()
        self.assertEqual(len(p), 3)
        self.assertIn("tập 1 đến tập 12", p[0])
        self.assertIn("tập 13 đến tập 24", p[1])
        self.assertIn("tập 25 đến tập 30", p[2])
        self.assertNotIn("Tập cuối phải khép lại", p[1])
        self.assertIn("Tập cuối phải khép lại", p[2])
        self.assertEqual([e["n"] for e in out["bible"]["episodes"]], list(range(1, 31)))

    def test_outline_chunk_with_no_answer_gets_generic_episodes(self) -> None:
        film = self.film(split="custom", episodes=14, scenes=2)
        self.client.chat.side_effect = [json.dumps({"logline": "L", "episodes": json.loads(outline(1, 12))["episodes"]}),
                                        json.dumps({"episodes": []})]
        out = writer.write_bible(self.lib, self.client, film["id"])
        self.assertEqual([e["n"] for e in out["bible"]["episodes"]], list(range(1, 15)))
        self.assertIn("tự phát triển", out["bible"]["episodes"][-1]["beats"])

    # ---- episodes in parts
    def test_25_scene_episode_is_written_in_three_parts(self) -> None:
        film = self.film(split="custom", episodes=1, scenes=25)
        self.client.chat.side_effect = [json.dumps({"logline": "L", "episodes": [{"n": 1}]}),
                                        scenes("Dài", 12), scenes("x", 12, 12), scenes("y", 1, 24)]
        out = writer.write_script(self.lib, self.client, film["id"])
        p = self.prompts()
        self.assertEqual(len(p), 4)                                            # bible + 12 + 12 + 1
        self.assertIn("Đúng 12 cảnh (cảnh 1 đến 12 trong tổng 25", p[1])
        self.assertIn("cảnh 13 đến 24", p[2])
        self.assertIn("nối tiếp ngay sau cảnh: cảnh 11", p[2])
        self.assertIn("Đúng 1 cảnh (cảnh 25 đến 25", p[3])
        ep = out["episodes"][0]
        self.assertEqual((ep["title"], len(ep["scenes"])), ("Dài", 25))
        self.assertEqual(out["script_warnings"], [])

    def test_short_answer_is_topped_up(self) -> None:
        film = self.film(split="custom", episodes=1, scenes=6)
        self.client.chat.side_effect = [json.dumps({"logline": "L", "episodes": [{"n": 1}]}),
                                        scenes("A", 4), scenes("ignored title", 2, 4)]
        out = writer.write_script(self.lib, self.client, film["id"])
        self.assertEqual(len(self.prompts()), 3)
        self.assertIn("cảnh 5 đến 6", self.prompts()[2])
        self.assertEqual([s["shot"] for s in out["episodes"][0]["scenes"]], [f"cảnh {i}" for i in range(6)])
        self.assertEqual(out["episodes"][0]["title"], "A")                     # title from the first part only

    def test_still_short_records_a_warning(self) -> None:
        film = self.film(split="custom", episodes=1, scenes=6)
        self.client.chat.side_effect = [json.dumps({"logline": "L", "episodes": [{"n": 1}]}),
                                        scenes("A", 4), scenes("B", 0), scenes("C", 0)]
        out = writer.write_script(self.lib, self.client, film["id"])
        self.assertEqual(len(self.prompts()), 4)                               # 1 + ceil(6/12) + 2 tries max
        self.assertEqual(len(out["episodes"][0]["scenes"]), 4)
        self.assertEqual(out["script_warnings"], ["Tập 1 chỉ có 4/6 cảnh"])
        self.assertEqual(out["script_status"], "ready")

    def test_episode_with_no_scenes_at_all_fails_with_resume_hint(self) -> None:
        film = self.film(split="custom", episodes=2, scenes=2)
        self.client.chat.side_effect = [json.dumps({"logline": "L", "episodes": [{"n": 1}, {"n": 2}]}),
                                        scenes("A", 2), scenes("B", 0), scenes("B", 0), scenes("B", 0)]
        with self.assertRaises(FactoryError):
            writer.write_script(self.lib, self.client, film["id"])
        out = self.lib.film(film["id"])
        self.assertEqual(out["script_status"], "failed")
        self.assertIn("Dừng ở tập 2", out["script_error"])
        self.assertIn("Viết tiếp", out["script_error"])
        self.assertEqual(len(out["episodes"]), 1)                              # finished episodes are kept

    def test_scene_counts_drive_each_episode(self) -> None:
        film = self.film(minutes=13, split="ep2")                              # 78 scenes -> [12, 11, ...]
        self.assertEqual(film["scene_counts"], [12, 11, 11, 11, 11, 11, 11])
        film = self.lib.update_film(film["id"], episodes_planned=2, scene_counts=[3, 2],
                                    bible={"logline": "L", "episodes": [{"n": 1}, {"n": 2}]})
        self.client.chat.side_effect = [scenes("A", 3), scenes("B", 2)]
        out = writer.write_script(self.lib, self.client, film["id"], resume=True)
        self.assertEqual([len(e["scenes"]) for e in out["episodes"]], [3, 2])
        self.assertIn("Đúng 3 cảnh", self.prompts()[0])
        self.assertIn("Đúng 2 cảnh", self.prompts()[1])

    # ---- resume
    def test_resume_writes_only_missing_episodes(self) -> None:
        film = self.film(split="custom", episodes=4, scenes=2)
        done = [writer.clean_episode(json.loads(scenes(t, 2)), {"lan": "Lan"}, i) for i, t in enumerate(("E1", "E2"), 1)]
        self.lib.update_film(film["id"], episodes=done, script_status="failed", script_warnings=["cũ"],
                             bible={"logline": "L", "episodes": json.loads(outline(1, 4))["episodes"]})
        self.client.chat.side_effect = [scenes("E3", 2), scenes("E4", 2)]
        out = writer.write_script(self.lib, self.client, film["id"], resume=True)
        p = self.prompts()
        self.assertEqual(len(p), 2)                                            # no bible call, 2 episodes
        self.assertIn("tập 3/4", p[0])
        self.assertIn("Tập 2: tóm tắt E2", p[0])                               # previous episodes as context
        self.assertEqual([e["title"] for e in out["episodes"]], ["E1", "E2", "E3", "E4"])
        self.assertEqual([s["id"] for s in out["episodes"][0]["scenes"]], [s["id"] for s in done[0]["scenes"]])
        self.assertEqual(out["script_warnings"], ["cũ"])
        self.assertEqual(out["script_status"], "ready")

    def test_resume_without_bible_starts_over(self) -> None:
        film = self.film(split="custom", episodes=1, scenes=2)
        self.lib.update_film(film["id"], episodes=[{"title": "cũ", "scenes": [{"id": "s000000", "shot": "x"}]}])
        self.client.chat.side_effect = [json.dumps({"logline": "L", "episodes": [{"n": 1}]}), scenes("Mới", 2)]
        out = writer.write_script(self.lib, self.client, film["id"], resume=True)
        self.assertEqual(len(self.prompts()), 2)
        self.assertEqual([e["title"] for e in out["episodes"]], ["Mới"])

    # ---- transient errors
    def test_transient_error_is_retried_after_a_pause(self) -> None:
        self.client.chat.side_effect = [ApiError(502, "等待助手首字响应超时"), '{"ok": 1}']
        self.assertEqual(writer._chat(self.client, "p"), {"ok": 1})
        self.assertEqual(self.client.chat.call_count, 2)
        self.assertEqual(self.slept, [15.0])

    def test_persistent_overload_ends_in_vietnamese(self) -> None:
        self.client.chat.side_effect = ApiError(502, "等待助手首字响应超时")
        with self.assertRaises(ApiError) as ctx:
            writer._chat(self.client, "p")
        self.assertEqual(self.client.chat.call_count, 3)
        self.assertEqual(self.slept, [15.0, 45.0])
        self.assertIn("Muse phản hồi quá chậm", str(ctx.exception))
        self.assertEqual(ctx.exception.status, 502)

    def test_non_transient_error_is_not_retried(self) -> None:
        self.client.chat.side_effect = ApiError(401, "会话认证失败")
        with self.assertRaises(ApiError) as ctx:
            writer._chat(self.client, "p")
        self.assertEqual(self.client.chat.call_count, 1)
        self.assertEqual(self.slept, [])
        self.assertIn("đăng xuất", str(ctx.exception))

    # ---- import
    def test_chunk_text_never_splits_a_line(self) -> None:
        lines = [f"LAN: câu thoại số {i:03d} của cảnh." for i in range(300)]
        text = "\n\n".join("\n".join(lines[i:i + 7]) for i in range(0, 300, 7))
        chunks = writer.chunk_text(text, size=400)
        self.assertGreater(len(chunks), 5)
        self.assertTrue(all(len(c) <= 400 for c in chunks))
        got = [ln for c in chunks for ln in c.splitlines() if ln.strip()]
        self.assertEqual(got, lines)                                           # every line intact, in order
        one_paragraph = "\n".join(lines[:60])                                  # a paragraph bigger than the limit
        parts = writer.chunk_text(one_paragraph, size=400)
        self.assertTrue(all(len(c) <= 400 for c in parts))
        self.assertEqual([ln for c in parts for ln in c.splitlines()], lines[:60])
        self.assertEqual(writer.chunk_text("  \n\n "), [])

    def test_import_splits_an_oversized_episode_into_parts(self) -> None:
        film = self.film(split="custom", episodes=1, scenes=2)
        self.client.chat.side_effect = [scenes("Gặp gỡ", 35)]
        out = writer.import_script(self.lib, self.client, film["id"], "Tập 1\n" + "LAN: Chào.\n" * 40)
        self.assertEqual([e["title"] for e in out["episodes"]], ["Gặp gỡ (phần 1)", "Gặp gỡ (phần 2)"])
        self.assertEqual([len(e["scenes"]) for e in out["episodes"]], [30, 5])
        self.assertEqual((out["episodes_planned"], out["scenes_per_episode"]), (2, 30))
        self.assertEqual(out["episodes"][1]["summary"], "")

    def test_import_long_episode_text_in_chunks(self) -> None:
        film = self.film(split="custom", episodes=1, scenes=2)
        text = "Tập 1\n" + "\n\n".join(f"Cảnh {i}. LAN: câu {i}." + " thêm" * 200 for i in range(12))
        chunks = writer.chunk_text(writer.split_script(text)[0])
        self.assertGreater(len(chunks), 1)
        self.client.chat.side_effect = [scenes("A", 3, 3 * k) for k in range(len(chunks))]
        out = writer.import_script(self.lib, self.client, film["id"], text)
        conversions = [p for p in self.prompts() if p.startswith("Chuyển đoạn kịch bản")]
        self.assertEqual(len(conversions), len(chunks))   # + one identity-bible call afterwards
        self.assertEqual(len(out["episodes"][0]["scenes"]), 3 * len(chunks))   # nothing dropped
        self.assertEqual(out["episodes"][0]["title"], "A")


class ErrorTextTest(unittest.TestCase):
    def test_vi_reason_and_is_transient(self) -> None:
        from muse_factory.errors import is_transient, vi_reason
        self.assertIn("quá chậm", vi_reason("HTTP 502: 等待助手首字响应超时"))
        self.assertIn("hết lượt", vi_reason("账号额度不足"))
        self.assertIn("từ chối", vi_reason("模型未生成媒体，仅返回文本: no"))
        self.assertIn("đăng xuất", vi_reason("HTTP 401: x"))
        self.assertIn("start.bat", vi_reason("HTTP 0: không kết nối được http://x"))
        self.assertEqual(vi_reason("lỗi lạ"), "lỗi lạ")
        self.assertEqual(vi_reason(""), "Lỗi không rõ")
        self.assertLessEqual(len(vi_reason("x" * 900)), 250)
        for status, msg, want in ((0, "x", True), (502, "x", True), (504, "x", True), (400, "x", False),
                                  (401, "x", False), (400, "等待超时", True), (404, "timed out", True)):
            self.assertIs(is_transient(ApiError(status, msg)), want, (status, msg))
        self.assertTrue(is_transient(TimeoutError("timed out")))
        self.assertFalse(is_transient(ValueError("bad")))


if __name__ == "__main__":
    unittest.main()
