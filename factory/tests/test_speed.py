"""Speed: account-sized capacity, the Muse lane for chat/image chores, Runner hold, ad film creation."""

from __future__ import annotations

import os

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from muse_factory.client import ApiError, MuseClient
from muse_factory.config import Settings
from muse_factory.jobs import JobSpec
from muse_factory.runner import Runner
from muse_factory.store import Store
from muse_factory.studio import Studio

from fake_server import FakeMuse
from test_runner import FakeTime, ok_video

PNG = "data:image/png;base64,iVBORw0KGgo="


class RunnerHoldTest(unittest.TestCase):
    def test_nothing_is_submitted_while_hold_is_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, FakeMuse(polls_to_finish=1) as fake:
            root = Path(tmp)
            s = Settings(server=fake.url, api_key="k", poll_interval=5, max_inflight=2,
                         output_dir=root / "o", db_path=root / "o" / "f.db")
            store = Store(s.db_path)
            store.sync("b", [JobSpec("a", "one", "9:16", 10), JobSpec("b", "two", "9:16", 10)])
            clock = FakeTime()
            release = clock.now + 120
            client = MuseClient(fake.url, "k")
            submitted_at: list[float] = []
            original = client.create_video

            def spy(payload: dict) -> str:
                submitted_at.append(clock.now)
                return original(payload)
            client.create_video = spy  # type: ignore[method-assign]
            out = Runner(s, client, store, "b", refs_dir=root, log=lambda _m: None, verify=ok_video,
                         clock=clock.clock, sleep=clock.sleep, hold=lambda: clock.now < release).run()
            store.close()
        self.assertEqual(out.counts["done"], 2)
        self.assertEqual(len(submitted_at), 2)
        self.assertTrue(all(t >= release for t in submitted_at), submitted_at)


class StudioSpeedTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.settings = Settings(api_key="k", max_inflight=2, output_dir=root / "out", db_path=root / "out" / "f.db")
        self.studio = Studio(self.settings)
        self.studio.status = mock.Mock(spec=MuseClient)
        self.studio.status.no_video.return_value = set()   # every account may make videos
        self.studio.status.accounts.return_value = {"stats": {"healthy": 3, "enabled": 4}}
        self.studio.status.ready.return_value = {"accounts": 2}

    def tearDown(self) -> None:
        for chore in self.studio.chores.values():
            chore.join(10)
        self.tmp.cleanup()

    def expire(self) -> None:
        self.studio._capacity = (0.0, self.studio._capacity[1])

    def test_capacity_follows_healthy_accounts_and_is_cached(self) -> None:
        self.assertEqual(self.studio.capacity(), 3)
        self.assertEqual(self.studio.slots.limit, 3)
        self.studio.status.accounts.return_value = {"stats": {"healthy": 5}}
        self.assertEqual(self.studio.capacity(), 3)           # cached for 60 s
        self.expire()
        self.assertEqual(self.studio.capacity(), 5)
        self.expire()
        self.studio.status.accounts.return_value = {"stats": {"healthy": 0, "enabled": 0}}
        self.assertEqual(self.studio.capacity(), 2)           # falls back to /readyz accounts
        self.expire()
        self.studio.status.accounts.return_value = {"stats": {"healthy": 20}}
        self.assertEqual(self.studio.capacity(), 16)          # capped
        self.expire()
        self.studio.status.accounts.side_effect = ApiError(0, "down")
        self.assertEqual(self.studio.capacity(), 16)          # server down: keep the last known value
        self.assertEqual(self.studio.status.accounts.call_count, 5)

    def test_capacity_multiplies_jobs_per_account(self) -> None:
        self.studio.s = Settings(api_key="k", jobs_per_account=2)
        self.assertEqual(self.studio.capacity(), 6)           # 3 healthy accounts x 2 videos each
        self.assertEqual(self.studio.slots.limit, 6)

    def test_jobs_per_account_comes_from_dotenv(self) -> None:
        from muse_factory.config import load_settings
        root = Path(self.tmp.name)
        (root / ".env").write_text("MUSE2API_JOBS_PER_ACCOUNT=3", encoding="utf-8")
        with mock.patch.dict("os.environ", {}, clear=False):
            os.environ.pop("MUSE2API_JOBS_PER_ACCOUNT", None)
            self.assertEqual(load_settings(root).jobs_per_account, 3)
        self.assertEqual(Settings().jobs_per_account, 1)

    def test_failed_clips_are_revived_a_few_rounds_but_broken_input_is_not(self) -> None:
        store = Store(self.settings.db_path)
        try:
            store.sync("b", [JobSpec(job_id=j, prompt="p", aspect="9:16", duration=10) for j in ("busy", "bad")])
            store.mark_failed("b", "busy", "等待生成超时 (đã thử 3 lần)")
            store.mark_failed("b", "bad", "图片格式无效")
            said: list[str] = []
            self.assertEqual(self.studio._revive(store, "b", said.append), 1)
            rows = {r.job_id: r for r in store.rows("b")}
            self.assertEqual((rows["busy"].status, rows["busy"].attempts), ("pending", 0))
            self.assertGreater(rows["busy"].not_before, time.time())
            self.assertEqual(rows["bad"].status, "failed")
            self.assertIn("Tự dựng lại 1", said[0])
            for _ in range(Studio.REVIVE_ROUNDS):           # it fails again every time...
                store.mark_failed("b", "busy", "等待生成超时")
                self.studio._revive(store, "b", said.append)
            self.assertEqual({r.job_id for r in store.rows("b", "failed")}, {"busy", "bad"})
            self.assertEqual(self.studio._revive(store, "b", said.append), 0)   # ...until the rounds run out
        finally:
            store.close()

    def test_capacity_is_at_least_one(self) -> None:
        self.studio.status.accounts.return_value = {"stats": {}}
        self.studio.status.ready.return_value = {"accounts": 0}
        self.studio._capacity = (0.0, 0)
        self.assertEqual(self.studio.capacity(), 1)
        self.assertEqual(self.studio.slots.limit, 1)

    def test_hold_only_while_a_lane_needs_the_account(self) -> None:
        self.studio._capacity = (time.time(), 1)
        self.assertFalse(self.studio._hold())                 # no chat/image job waiting
        self.studio.lanes = 1
        self.assertTrue(self.studio._hold())                  # 1 account: everything waits for the chat
        self.studio._capacity = (time.time(), 2)
        self.assertFalse(self.studio._hold())                 # 2 accounts: one video may still run
        self.studio.slots.take()
        self.assertTrue(self.studio._hold())
        self.studio.lanes = 0
        self.assertFalse(self.studio._hold())

    def test_lane_waits_for_a_free_account_then_runs(self) -> None:
        self.studio._capacity = (time.time(), 1)
        self.studio.slots.take(force=True)                    # a video is rendering
        ran = threading.Event()
        thread = threading.Thread(target=self.studio._lane(ran.set), daemon=True)
        thread.start()
        time.sleep(0.3)
        self.assertFalse(ran.is_set())
        self.assertEqual(self.studio.lanes, 1)
        self.assertTrue(self.studio._hold())                  # runner must not start another video
        self.studio.slots.give()
        thread.join(6)
        self.assertTrue(ran.is_set())
        self.assertEqual(self.studio.lanes, 0)

    def test_lane_releases_on_error(self) -> None:
        self.studio._capacity = (time.time(), 1)

        def boom() -> None:
            raise ValueError("x")
        with self.assertRaises(ValueError):
            self.studio._lane(boom)()
        self.assertEqual(self.studio.lanes, 0)

    def test_only_muse_chores_take_the_lane(self) -> None:
        wrapped: list[str] = []
        real_lane = self.studio._lane

        def spy(fn):  # type: ignore[no-untyped-def]
            wrapped.append("x")
            return real_lane(fn)
        self.studio._lane = spy  # type: ignore[method-assign]
        self.studio._capacity = (time.time(), 1)
        for key in ("produce-f1", "analyse-s1", "script-f1", "identity-f1", "keyframes-f1", "angles-c1",
                    "publish-f1", "long-0101"):
            self.studio._chore(key, lambda: None)
        self.assertEqual(len(wrapped), 6)

    def test_add_film_ad_saves_product_photos_and_starts_ad_writer(self) -> None:
        self.studio._capacity = (time.time(), 1)
        calls: list[str] = []
        with mock.patch.object(self.studio, "_write_ad", side_effect=lambda fid: calls.append(fid)):
            res = self.studio.add_film({"title": "QC", "kind": "ad", "product_images": [PNG, PNG],
                                        "ad": {"product": "Son kem", "seconds": 15, "variants": 3}})
            for chore in list(self.studio.chores.values()):
                chore.join(10)
        film = self.studio.lib.film(res["id"])
        self.assertEqual(calls, [res["id"]])
        self.assertEqual(film["ad"]["product_images"], ["sanpham1.png", "sanpham2.png"])
        folder = self.studio.lib.film_dir(res["id"]) / "product"
        self.assertTrue((folder / "sanpham1.png").is_file() and (folder / "sanpham2.png").is_file())
        self.assertEqual(film["script_status"], "writing")
        self.assertEqual(film["episodes_planned"], 3)

    def test_film_view_lists_product_urls(self) -> None:
        self.studio._capacity = (time.time(), 1)
        with mock.patch.object(self.studio, "_write_ad", side_effect=lambda fid: None):
            res = self.studio.add_film({"title": "QC", "kind": "ad", "product_images": [PNG],
                                        "ad": {"product": "Son kem"}})
            for chore in list(self.studio.chores.values()):
                chore.join(10)
        with mock.patch.object(self.studio, "_identity_view", return_value={}):
            view = self.studio.film(res["id"])
        self.assertEqual(len(view["product_urls"]), 1)
        self.assertTrue(view["product_urls"][0].endswith("/product/sanpham1.png"))


if __name__ == "__main__":
    unittest.main()


class NoVideoCapacityTest(unittest.TestCase):
    def test_accounts_without_video_take_no_video_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            studio = Studio(Settings(server="http://127.0.0.1:9", api_key="k", output_dir=Path(tmp) / "out",
                                     db_path=Path(tmp) / "out" / "f.db", jobs_per_account=2))
            studio.status = mock.Mock(spec=MuseClient)
            studio.status.accounts.return_value = {"stats": {"healthy": 3}}
            studio.status.no_video.return_value = {"A1"}
            studio.guard = mock.Mock(wake=mock.Mock(return_value=[]))
            studio._capacity = (0.0, 1)
            self.assertEqual(studio.capacity(), 4)          # (3 healthy - 1 without video) x 2
