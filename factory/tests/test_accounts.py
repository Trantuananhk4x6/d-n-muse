"""Tài khoản page: health of each Muse account (broken / out of quota / warn) and delete."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muse_factory.client import ApiError
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.studio import Studio, account_health

NOW = 1_800_000_000.0
LIMIT_NOTE = ("任务异常: 模型未生成媒体，仅返回文本: Video chưa tạo được — tài khoản đã chạm giới hạn video "
              "trong 24 giờ qua nên lúc này không tạo thêm được.")


def acc(**over: object) -> dict:
    base = {"id": "a1", "label": "Muse 1", "enabled": True, "ok": True, "essential_ok": True, "note": "",
            "checked_at": NOW - 600, "expires_at": NOW + 3 * 86400,
            "quota": {"weekly_used_pct": 20, "weekly_reset": "Dec 7"}}
    return {**base, **over}


class HealthTest(unittest.TestCase):
    def state(self, **over: object) -> tuple[str, str]:
        h = account_health(acc(**over), NOW)
        return h["state"], h["reason"]

    def test_healthy(self) -> None:
        self.assertEqual(self.state()[0], "ok")
        self.assertEqual(self.state(note="会话正常 (VM: RUNNING)")[0], "ok")
        self.assertEqual(self.state(note="会话有效；额度读取失败")[0], "ok")   # 额度 here is not a quota hit

    def test_broken(self) -> None:
        self.assertEqual(self.state(ok=False, note="会话认证失败")[0], "broken")
        self.assertEqual(self.state(essential_ok=False)[0], "broken")
        state, reason = self.state(expires_at=NOW - 60)
        self.assertEqual(state, "broken")
        self.assertIn("hết hạn", reason)

    def test_daily_limit_until_24_hours_after_the_note(self) -> None:
        state, reason = self.state(note=LIMIT_NOTE)
        self.assertEqual(state, "limit")
        self.assertIn("dùng lại khoảng", reason)
        self.assertEqual(self.state(note=LIMIT_NOTE, checked_at=NOW - 25 * 3600)[0], "ok")   # window passed
        self.assertEqual(self.state(quota={"weekly_used_pct": 100, "weekly_reset": "Dec 7"})[1],
                         "Hết lượt tuần, làm mới ngày 7/12.")

    def test_warnings(self) -> None:
        state, reason = self.state(note="任务异常: 等待生成超时，未出现新的生成结果")
        self.assertEqual(state, "warn")
        self.assertIn("Quá thời gian chờ Muse", reason)
        self.assertEqual(self.state(note="任务异常: 等待生成超时", checked_at=NOW - 7 * 3600)[0], "ok")   # old
        self.assertEqual(self.state(expires_at=NOW + 3600)[0], "warn")
        self.assertEqual(self.state(enabled=False)[0], "off")


class _Client:
    def __init__(self, accounts: list[dict], missing: bool = False):
        self.data = {"accounts": accounts}
        self.missing = missing
        self.deleted: list[str] = []

    def accounts(self) -> dict:
        return self.data

    def delete_account(self, aid: str) -> dict:
        if self.missing:
            raise ApiError(404, "账号不存在")
        self.deleted.append(aid)
        return {"deleted": True}


class StudioAccountsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.studio = Studio(Settings(server="http://127.0.0.1:9", api_key="k", output_dir=root, db_path=root / "f.db"))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_alerts_list_only_accounts_that_cannot_render(self) -> None:
        self.studio.client = _Client([acc(), acc(id="a2", label="Muse 2", note=LIMIT_NOTE),
                                      acc(id="a3", label="Muse 3", ok=False, note="会话认证失败")])  # type: ignore[assignment]
        alerts = self.studio.account_alerts()
        self.assertEqual([(a["label"], a["state"]) for a in alerts], [("Muse 2", "limit"), ("Muse 3", "broken")])
        self.assertIn("health", self.studio.accounts()["accounts"][0])

    def test_delete(self) -> None:
        client = _Client([])
        self.studio.client = client  # type: ignore[assignment]
        self.assertEqual(self.studio.delete_account("a2496a86ffa8"), {"deleted": "a2496a86ffa8"})
        self.assertEqual(client.deleted, ["a2496a86ffa8"])
        with self.assertRaises(FactoryError):
            self.studio.delete_account("../x")
        self.studio.client = _Client([], missing=True)  # type: ignore[assignment]
        with self.assertRaisesRegex(FactoryError, "không còn"):
            self.studio.delete_account("gone")


if __name__ == "__main__":
    unittest.main()
