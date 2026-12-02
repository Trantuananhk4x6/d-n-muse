from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muse_factory.errors import FactoryError, Verdict, classify
from muse_factory.jobs import load_jobs


def write_csv(text: str) -> Path:
    fh = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8-sig")
    fh.write(text)
    fh.close()
    return Path(fh.name)


class JobsTest(unittest.TestCase):
    def test_placeholders_defaults_and_groups(self) -> None:
        path = write_csv(
            "id,prompt,san_pham,group,order,images\n"
            "s1,\"Cận cảnh {san_pham} trên bàn gỗ\",Son đỏ,ad1,2,a.png|https://x/y.jpg\n"
            ",Toàn cảnh cửa hàng,,ad1,1,\n")
        jobs = load_jobs(path, "9:16", 10)
        self.assertEqual(jobs[0].prompt, "Cận cảnh Son đỏ trên bàn gỗ")
        self.assertEqual(jobs[0].images, ("a.png", "https://x/y.jpg"))
        self.assertEqual(jobs[1].job_id, "row0002")
        self.assertEqual((jobs[1].aspect, jobs[1].duration, jobs[1].group), ("9:16", 10, "ad1"))

    def test_semicolon_csv_from_excel(self) -> None:
        path = write_csv("prompt;aspect;duration\nmột con mèo;16:9;6\n")
        job = load_jobs(path)[0]
        self.assertEqual((job.aspect, job.duration), ("16:9", 6))

    def test_all_errors_reported_together(self) -> None:
        path = write_csv("id,prompt,aspect,duration\na,,9:16,10\nb,ok,4:5,10\nb,ok,9:16,30\nc,{mau},,\n")
        with self.assertRaises(FactoryError) as ctx:
            load_jobs(path)
        msg = str(ctx.exception)
        for expected in ("Dòng 2", "Dòng 3", "Dòng 4", "Dòng 5"):
            self.assertIn(expected, msg)

    def test_hash_ignores_group_and_order(self) -> None:
        a = load_jobs(write_csv("id,prompt,group,order\nx,cat,g1,1\n"))[0]
        b = load_jobs(write_csv("id,prompt,group,order\nx,cat,g2,5\n"))[0]
        c = load_jobs(write_csv("id,prompt\nx,dog\n"))[0]
        self.assertEqual(a.spec_hash(), b.spec_hash())
        self.assertNotEqual(a.spec_hash(), c.spec_hash())

    def test_hash_ignores_a_plain_wait_but_not_a_chain(self) -> None:
        from dataclasses import replace
        a = load_jobs(write_csv("id,prompt\nx,cat\n"))[0]
        self.assertEqual(replace(a, after="voice-pilot").spec_hash(), a.spec_hash())   # same video, just later
        self.assertNotEqual(replace(a, after="prev", chain=True).spec_hash(), a.spec_hash())


class ClassifyTest(unittest.TestCase):
    def test_known_messages(self) -> None:
        cases = {
            "没有可用账号，请先在管理页面导入 cookie": Verdict.FATAL,
            "HTTP 401: API key 无效": Verdict.FATAL,
            "账号额度不足": Verdict.WAIT_QUOTA,
            # the account's page lost its upload button (2026-12-02): temporary, try again
            "任务异常: 找不到上传控件，已停止生成": Verdict.RETRY,
            # reading the quota failed: the account is fine, never park it
            "额度查询失败: timeout": Verdict.RETRY,
            "会话有效；额度读取失败": Verdict.RETRY,
            # Muse answers in words when the account's daily videos are used up (2026-12-01)
            "任务异常: 模型未生成媒体，仅返回文本: Video này chưa làm được, Thomas ạ, tài khoản đã hết lượt "
            "tạo video trong 24 giờ qua nên mình không thể thử lại ngay được.": Verdict.WAIT_QUOTA,
            "模型未生成媒体，仅返回文本: You've reached your daily limit for videos.": Verdict.WAIT_QUOTA,
            "任务异常: 模型未生成媒体，仅返回文本: Video chưa tạo được, Thomas ạ — tài khoản đã chạm giới hạn "
            "video trong 24 giờ qua nên lúc này không tạo thêm được.": Verdict.WAIT_QUOTA,
            "模型未生成媒体，仅返回文本: Video chưa tạo được, Thomas ạ — tài khoản đã chạm giới hạn video trong 24 giờ "
            "qua nên lúc này không tạo thêm được, thử lại sau nhé.": Verdict.WAIT_QUOTA,
            "模型未生成媒体，仅返回文本: no": Verdict.REJECTED,
            # an account Muse will not make videos for in this region (2026-12-01), in Chinese and Vietnamese
            "模型未生成媒体，仅返回文本: 视频做不了，这个账号在你所在的国家/地区无法生成视频，是长期的限制，重试也没用。": Verdict.WAIT_QUOTA,
            "模型未生成媒体，仅返回文本: Video này mình không tạo được rồi, vì tạo video không khả dụng với tài khoản "
            "này ở khu vực của bạn.": Verdict.WAIT_QUOTA,
            "等待生成超时，未出现新的生成结果": Verdict.RETRY,
            "页面网关连接超时 (Connecting...)": Verdict.RETRY,
            "": Verdict.RETRY,
        }
        for message, verdict in cases.items():
            self.assertIs(classify(message), verdict, message)


if __name__ == "__main__":
    unittest.main()
