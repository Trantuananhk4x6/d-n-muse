from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muse_factory import brain
from muse_factory.brain import Brain, category, risky_phrases


class BrainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.brain = Brain(Path(self.tmp.name) / "nao")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_categories(self) -> None:
        self.assertEqual(category("等待生成超时，未出现新的生成结果"), "timeout")
        self.assertEqual(category("找不到上传控件，已停止生成"), "page")
        self.assertEqual(category("模型未生成媒体，仅返回文本: I can't make that"), "refusal")
        self.assertEqual(category("模型未生成媒体，仅返回文本: Bạn muốn video dài bao lâu?"), "chatty")
        self.assertEqual(category("模型未生成媒体，仅返回文本: tài khoản đã hết lượt tạo video trong 24 giờ"), "quota")
        self.assertEqual(category("video tải về hỏng: lệch mặt"), "qc")

    def test_fix_is_kept_only_for_healed_renders(self) -> None:
        self.brain.done("a cat", "a cat", 100, healed=False)
        self.assertIsNone(self.brain.fix_for("a cat"))
        self.brain.done("ôm chặt", "đứng cạnh", 90, healed=True)
        self.assertEqual(Brain(self.brain.root).fix_for(" ôm chặt "), "đứng cạnh")   # survives a restart

    def test_digest_counts_lost_time_and_notes(self) -> None:
        self.brain.note("done", "a", seconds=120)
        self.brain.note("fail", "b", seconds=900, why="等待生成超时，未出现新的生成结果")
        self.brain.save_notes("Luôn quay dọc 9:16.")
        text = self.brain.write_digest().read_text(encoding="utf-8")
        self.assertIn("88% thời gian", text)
        self.assertIn("| Chờ quá lâu không ra video | 1 | 15 |", text)
        self.assertIn("Luôn quay dọc 9:16.", text)
        self.assertIn("Luôn quay dọc 9:16.", self.brain.hints())

    def test_hints_empty_without_lessons_and_module_hook(self) -> None:
        self.assertEqual(self.brain.hints(), "")
        self.assertEqual(brain.hints(), "")   # no studio brain
        with mock.patch.object(brain, "ACTIVE", self.brain):
            self.brain.save_notes("Không cảnh hôn.")
            self.assertIn("Không cảnh hôn.", brain.hints())

    def test_risky_phrases_need_distinct_refused_scenes(self) -> None:
        few = {f"cảnh {i} ôm chặt nhau" for i in range(3)}
        self.assertEqual(risky_phrases(few, {"đi dạo phố"}), [])
        refused = {f"{w} cảnh này hai người ôm chặt nhau" for w in "abcdefghij"}
        accepted = {f"{w} hai người đi dạo phố" for w in "abcdefghij"}
        phrases = [p for p, _r, _a in risky_phrases(refused, accepted)]
        self.assertIn("ôm chặt", phrases)
        self.assertNotIn("hai người", phrases)

    def test_backfill_reads_muse2api_history_once(self) -> None:
        tasks = Path(self.tmp.name) / "tasks.json"
        tasks.write_text(json.dumps([
            {"kind": "video", "status": "completed", "prompt": "a", "elapsed": 110, "created_at": 1},
            {"kind": "video", "status": "failed", "prompt": "b", "elapsed": 905, "created_at": 2,
             "error": "等待生成超时，未出现新的生成结果"},
            {"kind": "image", "status": "completed", "prompt": "c"},
            {"kind": "video", "status": "processing", "prompt": "d"}]), encoding="utf-8")
        self.assertEqual(self.brain.backfill(tasks), 2)
        self.assertEqual(self.brain.backfill(tasks), 0)
        info = self.brain.lessons()
        self.assertEqual(info["done"], 1)
        self.assertEqual(info["fails"], {"timeout": 1})


if __name__ == "__main__":
    unittest.main()
