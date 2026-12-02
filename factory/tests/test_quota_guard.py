"""QuotaGuard: park only the account that ran out of video quota, wake it when its window ends."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muse_factory.client import ApiError
from muse_factory.quota_guard import RECHECK, QuotaGuard
from muse_factory.studio import account_health

NOW = 1_800_000_000.0
LIMIT = "任务异常: 模型未生成媒体，仅返回文本: tài khoản đã hết lượt tạo video trong 24 giờ qua."


class FakeClient:
    def __init__(self, accounts: list[dict]):
        self.list = accounts
        self.calls: list[tuple[str, bool]] = []

    def accounts(self) -> dict:
        return {"accounts": self.list}

    def set_account_enabled(self, aid: str, on: bool) -> dict:
        self.calls.append((aid, on))
        for a in self.list:
            if a["id"] == aid:
                a["enabled"] = on
                return a
        raise ApiError(404, "账号不存在")


def acc(aid: str, note: str = "", checked: float = NOW - 60) -> dict:
    return {"id": aid, "label": aid, "enabled": True, "ok": True, "essential_ok": True, "note": note,
            "checked_at": checked, "expires_at": NOW + 3 * 86400}


class QuotaGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.now = NOW
        self.path = Path(self.tmp.name) / "tam-nghi.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def guard(self, client: FakeClient) -> QuotaGuard:
        return QuotaGuard(client, self.path, account_health, 1800.0, clock=lambda: self.now)  # type: ignore[arg-type]

    def test_parks_the_empty_account_and_keeps_rendering_on_the_others(self) -> None:
        client = FakeClient([acc("a"), acc("b", LIMIT), acc("c", "任务异常: 等待生成超时")])
        g = self.guard(client)
        self.assertEqual(g.sweep(), RECHECK)
        self.assertEqual(client.calls, [("b", False)])
        self.assertAlmostEqual(g.parked()["b"], NOW - 60 + 24 * 3600)

    def test_a_failed_quota_read_never_parks_and_a_misparked_account_comes_back(self) -> None:
        client = FakeClient([acc("a", "额度查询失败: timeout"), acc("b", "会话有效；额度读取失败")])
        g = self.guard(client)
        g.sweep()
        self.assertEqual((client.calls, g.parked()), ([], {}))
        self.path.write_text('{"a": %f}' % (NOW + 3 * 3600), encoding="utf-8")   # parked by the old misreading
        client.list[0]["enabled"] = False
        g.sweep()
        self.assertEqual((client.calls, g.parked()), ([("a", True)], {}))

    def test_a_region_blocked_account_is_said_so_and_rechecked_daily(self) -> None:
        note = ("任务异常: 模型未生成媒体，仅返回文本: tính năng tạo video hiện không khả dụng cho tài khoản này "
                "ở khu vực của bạn. Đây là giới hạn cố định")
        client = FakeClient([acc("a"), acc("b", note)])
        g = self.guard(client)
        g.sweep()
        self.assertAlmostEqual(g.parked()["b"], NOW + 24 * 3600)
        health = account_health(client.list[1] | {"enabled": True}, NOW)
        self.assertEqual(health["state"], "limit")
        self.assertIn("khu vực", health["reason"])
        self.assertNotIn("Hết lượt", health["reason"])

    def test_all_empty_waits_until_the_first_comes_back_at_most_default(self) -> None:
        client = FakeClient([acc("a", LIMIT, checked=NOW - 23.5 * 3600), acc("b", LIMIT)])
        self.assertAlmostEqual(self.guard(client).sweep(), 1800.0)       # 30 min left < default? no: capped
        self.path.unlink()
        client = FakeClient([acc("a", LIMIT, checked=NOW - 23.9 * 3600)])
        self.assertAlmostEqual(self.guard(client).sweep(), 0.1 * 3600, places=0)

    def test_wakes_after_the_window_and_gives_the_account_a_real_try(self) -> None:
        client = FakeClient([acc("a"), acc("b", LIMIT)])
        g = self.guard(client)
        g.sweep()
        self.assertEqual(g.wake(), [])
        self.now += 24 * 3600
        self.assertEqual(g.wake(), ["b"])
        self.assertEqual(client.calls[-1], ("b", True))
        self.assertEqual(g.parked(), {})
        client.list[1]["checked_at"] = NOW - 60        # note unchanged since: not parked again at once
        client.list[1]["note"] = LIMIT.replace("24 giờ", "tuần")
        g.sweep()
        self.assertNotIn("b", g.parked())

    def test_turned_on_by_hand_is_left_alone(self) -> None:
        client = FakeClient([acc("a"), acc("b", LIMIT)])
        g = self.guard(client)
        g.sweep()
        client.list[1]["enabled"] = True                 # the user switched it back on
        g.sweep()
        self.assertEqual(g.parked(), {})
        self.assertEqual(client.calls, [("b", False)])  # not switched off again

    def test_deleted_account_is_dropped(self) -> None:
        client = FakeClient([acc("a"), acc("b", LIMIT)])
        g = self.guard(client)
        g.sweep()
        client.list.pop()
        self.now += 25 * 3600
        self.assertEqual(g.wake(), ["b"])
        self.assertEqual(g.parked(), {})


if __name__ == "__main__":
    unittest.main()
