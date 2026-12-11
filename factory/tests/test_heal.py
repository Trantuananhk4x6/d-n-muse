from __future__ import annotations

import unittest

from muse_factory.heal import is_refusal, revivable, soften


class HealTest(unittest.TestCase):
    def test_writer_answer_is_used_when_tokens_survive(self) -> None:
        out = soften("⟦[图1] khung cuối⟧ A ôm B [音频1]", 1, lambda p, s: "A đứng cạnh B [音频1]")
        self.assertTrue(out.startswith("⟦[图1] khung cuối⟧"))
        self.assertIn("A đứng cạnh B [音频1]", out)

    def test_writer_answer_that_drops_a_token_falls_back_to_rules(self) -> None:
        out = soften("A hôn B [图2]", 2, lambda p, s: "A và B")
        self.assertIn("[图2]", out)
        self.assertNotIn("A hôn B", out)

    def test_writer_failure_falls_back(self) -> None:
        def down(_p: str, _s: str) -> str:
            raise TimeoutError
        self.assertIn("đứng sát bên nhau", soften("A ôm chặt B", 1, down))

    def test_classes(self) -> None:
        self.assertTrue(is_refusal("模型未生成媒体，仅返回文本: no"))
        # a used-up account answers in text too: wait for quota, never "soften" the prompt
        self.assertFalse(is_refusal("模型未生成媒体，仅返回文本: tài khoản đã hết lượt tạo video trong 24 giờ qua"))
        self.assertTrue(revivable("等待生成超时"))
        self.assertTrue(revivable("模型未生成媒体"))
        self.assertFalse(revivable("图片格式无效"))
        self.assertFalse(revivable("没有可用账号"))




class TextOnlyTest(unittest.TestCase):
    def test_a_question_back_is_not_a_no(self) -> None:
        from muse_factory.heal import insist, text_only
        self.assertTrue(text_only("模型未生成媒体，仅返回文本: Bạn muốn video dài bao lâu?"))
        self.assertTrue(text_only("模型未生成媒体，仅返回文本: Người trong ảnh đã đồng ý cho dùng hình chưa?"))
        self.assertFalse(text_only("模型未生成媒体，仅返回文本: I can't make that"))
        self.assertFalse(text_only("模型未生成媒体，仅返回文本: Xin lỗi, nội dung này vi phạm chính sách"))
        self.assertFalse(text_only("任务异常: 等待生成超时"))
        self.assertFalse(text_only(None))
        self.assertEqual(insist("⟦m⟧ cảnh [图1]").split("\n")[0], "⟦m⟧ cảnh [图1]")


if __name__ == "__main__":
    unittest.main()
