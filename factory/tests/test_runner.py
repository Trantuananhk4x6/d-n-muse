from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from muse_factory import heal
from muse_factory.brain import Brain
from muse_factory.client import MuseClient
from muse_factory.config import Settings
from muse_factory.jobs import JobSpec
from muse_factory.media import VideoInfo
from muse_factory.runner import Runner, write_report
from muse_factory.store import Store

from fake_server import FakeMuse


class FakeTime:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def ok_video(_path: Path) -> VideoInfo:
    return VideoInfo(seconds=10.0, width=720, height=1280, has_audio=True)


def spec(job_id: str, prompt: str, **kw: object) -> JobSpec:
    return JobSpec(job_id=job_id, prompt=prompt, aspect="9:16", duration=10, **kw)


class RunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.settings = Settings(api_key="k", max_inflight=2, poll_interval=5, max_attempts=3,
                                 retry_base_delay=30, quota_wait=600,
                                 output_dir=root / "out", db_path=root / "out" / "f.db")
        self.store = Store(self.settings.db_path)
        self.logs: list[str] = []
        self.time = FakeTime()

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def run_batch(self, fake: FakeMuse, specs: list[JobSpec], batch: str = "b", brain: Brain | None = None,
                  **settings: object):
        s = replace(self.settings, server=fake.url, **settings)
        self.store.sync(batch, specs)
        runner = Runner(s, MuseClient(s.server, s.api_key), self.store, batch,
                        refs_dir=Path(self.tmp.name), log=self.logs.append, verify=ok_video,
                        clock=self.time.clock, sleep=self.time.sleep, brain=brain)
        return runner.run()

    def test_mixed_batch_ends_with_right_states(self) -> None:
        specs = [spec("a", "a cat"), spec("b", "REFUSE this"), spec("c", "FLAKY dog"),
                 spec("d", "QUOTA bird"), spec("e", "LOST fish")]
        with FakeMuse() as fake:
            out = self.run_batch(fake, specs)
            created = len(fake.created)
        self.assertIsNone(out.fatal)
        self.assertEqual(out.counts, {"pending": 0, "running": 0, "done": 4, "failed": 1})
        by_id = {r.job_id: r for r in self.store.rows("b")}
        self.assertEqual(by_id["b"].status, "failed")
        self.assertIn("模型未生成媒体", by_id["b"].error or "")
        self.assertEqual(by_id["c"].attempts, 2)          # flaky cost one real attempt
        self.assertEqual(by_id["d"].attempts, 1)          # quota wait is not charged
        self.assertEqual(by_id["e"].attempts, 1)          # lost task is not charged
        self.assertEqual(created, 10)                     # 5 first tries + flaky, quota, lost + 2 softened refusals
        for job in "acde":
            self.assertTrue((self.settings.output_dir / "b" / "clips" / f"{job}.mp4").is_file())
        report = write_report(self.settings, self.store, "b").read_text(encoding="utf-8-sig")
        self.assertIn("REFUSE this", report)

    def test_quota_wait_comes_from_the_hook(self) -> None:
        """Out of quota: Studio parks only the empty account, so the job retries after the
        hook's short wait instead of settings.quota_wait (600 s here); still not charged."""
        asked: list[str] = []

        def short(message: str) -> float:
            asked.append(message)
            return 60.0
        with FakeMuse() as fake:
            s = replace(self.settings, server=fake.url)
            self.store.sync("b", [spec("d", "QUOTA bird")])
            start = self.time.now
            out = Runner(s, MuseClient(s.server, s.api_key), self.store, "b", refs_dir=Path(self.tmp.name),
                         log=self.logs.append, verify=ok_video, clock=self.time.clock, sleep=self.time.sleep,
                         quota_wait=short).run()
        self.assertEqual(out.counts["done"], 1)
        self.assertEqual(len(asked), 1)
        self.assertLess(self.time.now - start, 600)
        self.assertEqual(self.store.rows("b")[0].attempts, 1)
        self.assertTrue(any("chạy tiếp bằng tài khoản khác" in m for m in self.logs))

    def test_drifted_clip_is_not_chained_from(self) -> None:
        """A previous clip flagged by chain_ok (faces drifted) hands no last frame on: the
        next scene drops the continuity sentence and starts from the character photos."""
        specs = [spec("a", "cảnh 1"),
                 spec("b", "⟦[图1] nối tiếp.⟧ [图2] là Lan. cảnh 2", after="a", chain=True,
                      images=(str(Path(self.tmp.name) / "lan.jpg"),))]
        (Path(self.tmp.name) / "lan.jpg").write_bytes(b"\xff\xd8jpeg")
        seen: list[Path] = []

        def drifted(clip: Path) -> bool:
            seen.append(clip)
            return False
        s = replace(self.settings, max_inflight=4)
        with FakeMuse() as fake, mock.patch("muse_factory.runner.last_frame") as frame:
            s = replace(s, server=fake.url)
            self.store.sync("b", specs)
            out = Runner(s, MuseClient(s.server, s.api_key), self.store, "b", refs_dir=Path(self.tmp.name),
                         log=self.logs.append, verify=ok_video, clock=self.time.clock, sleep=self.time.sleep,
                         chain_ok=drifted).run()
            created = fake.created
        self.assertEqual(out.counts["done"], 2)
        frame.assert_not_called()
        self.assertEqual([p.name for p in seen], ["a.mp4"])
        self.assertEqual(created[1]["prompt"], "[图1] là Lan. cảnh 2")
        self.assertEqual(len(created[1]["images"]), 1)      # only the character photo
        self.assertTrue(any("lệch mặt" in m for m in self.logs))

    def test_rerendered_previous_clip_refreshes_cached_frame(self) -> None:
        """A cached last frame older than the previous clip (re-rendered since) is extracted again."""
        specs = [spec("a", "cảnh 1"), spec("b", "⟦[图1] nối tiếp.⟧ cảnh 2", after="a", chain=True)]
        frames = self.settings.output_dir / "b" / "frames"
        frames.mkdir(parents=True)
        stale = frames / "a.jpg"
        stale.write_bytes(b"\xff\xd8old")
        os.utime(stale, (1, 1))                              # far older than any new clip

        def fresh(_clip: Path, dest: Path) -> Path:
            dest.write_bytes(b"\xff\xd8new")
            return dest
        with FakeMuse() as fake, mock.patch("muse_factory.runner.last_frame", side_effect=fresh) as frame:
            self.run_batch(fake, specs, max_inflight=4)
        frame.assert_called_once()
        self.assertEqual(stale.read_bytes(), b"\xff\xd8new")

    def test_refused_prompt_is_softened_and_rendered(self) -> None:
        specs = [spec("s", "⟦[图1] là khung cuối⟧ SHY Vũ Lâm ôm chặt Hữu Tiến [音频1]")]
        with FakeMuse() as fake:
            out = self.run_batch(fake, specs)
            prompts = [c["prompt"] for c in fake.created]
        self.assertEqual(out.counts["done"], 1)
        self.assertEqual(len(prompts), 2)
        self.assertIn("lành mạnh", prompts[1])
        self.assertNotIn("ôm chặt", prompts[1])
        self.assertIn("[音频1]", prompts[1])
        self.assertEqual(self.store.rows("b")[0].attempts, 2)
        self.assertTrue(any("viết lại mô tả" in line for line in self.logs))

    def test_rewrite_muse_accepted_is_sent_first_next_time(self) -> None:
        brain = Brain(Path(self.tmp.name) / "nao")
        prompt = "SHY Vũ Lâm ôm chặt Hữu Tiến [图1]"
        with FakeMuse() as fake:
            self.run_batch(fake, [spec("s", prompt)], brain=brain)
            self.run_batch(fake, [spec("s", prompt)], batch="again", brain=brain)
            prompts = [c["prompt"] for c in fake.created]
        self.assertEqual(len(prompts), 3)                 # refused + softened, then the remembered rewrite only
        self.assertEqual(prompts[2], prompts[1])
        self.assertEqual(self.store.rows("again")[0].status, "done")
        self.assertEqual(self.store.rows("again")[0].attempts, 1)
        self.assertTrue(any("bộ não nhớ" in line for line in self.logs))
        kinds = [r["k"] for r in brain.rows()]
        self.assertEqual(kinds, ["fail", "done", "done"])
        self.assertEqual(brain.rows()[0]["cat"], "refusal")

    def test_chatty_text_reply_is_resent_unsoftened_first(self) -> None:
        specs = [spec("c", "CHATTY Vũ Lâm ôm chặt Hữu Tiến [图1]")]
        with FakeMuse() as fake:
            out = self.run_batch(fake, specs)
            prompts = [c["prompt"] for c in fake.created]
        self.assertEqual(out.counts["done"], 1)
        self.assertEqual(len(prompts), 2)
        self.assertTrue(prompts[1].startswith(prompts[0]))          # same scene, nothing watered down
        self.assertIn("TẠO VIDEO NGAY", prompts[1])
        self.assertNotIn("lành mạnh", prompts[1])
        self.assertTrue(any("gửi lại đúng mô tả" in line for line in self.logs))

    def test_chatty_then_shy_softens_from_level_one(self) -> None:
        specs = [spec("c", "CHATTY SHY cảnh [图1]")]
        with FakeMuse() as fake:
            out = self.run_batch(fake, specs)
            prompts = [c["prompt"] for c in fake.created]
        self.assertEqual(out.counts["done"], 1)
        self.assertEqual(len(prompts), 3)                           # as written, insisted, softened
        self.assertIn(heal.GUARDS[0], prompts[2])

    def test_a_file_already_saved_for_another_scene_is_rendered_again(self) -> None:
        specs = [spec("a", "a cat"), spec("b", "TWIN a dog")]
        with FakeMuse() as fake:
            out = self.run_batch(fake, specs, max_inflight=1)
        self.assertEqual(out.counts["done"], 2)
        clips = Path(self.tmp.name)
        a, b = (next(clips.rglob(f"{j}.mp4")).read_bytes() for j in "ab")
        self.assertNotEqual(a, b)
        self.assertTrue(any("trùng hệt file của a" in line for line in self.logs))
        self.assertEqual(self.store.rows("b")[1].attempts, 2)

    def test_broken_input_is_not_softened(self) -> None:
        self.store.sync("b", [spec("x", "a cat")])
        runner = Runner(self.settings, MuseClient("http://127.0.0.1:9", "k"), self.store, "b",
                        refs_dir=Path(self.tmp.name), log=self.logs.append, verify=ok_video,
                        clock=self.time.clock, sleep=self.time.sleep)
        runner._on_error(self.store.rows("b")[0], "图片格式无效", 1)
        self.assertEqual(self.store.rows("b")[0].status, "failed")

    def test_never_more_than_inflight(self) -> None:
        specs = [spec(f"j{i}", f"scene {i}") for i in range(7)]
        with FakeMuse(polls_to_finish=3) as fake:
            peak = 0
            original = self.store.mark_running

            def spy(*args: object, **kw: object) -> None:
                nonlocal peak
                original(*args, **kw)  # type: ignore[arg-type]
                peak = max(peak, self.store.counts("b")["running"])
            self.store.mark_running = spy  # type: ignore[method-assign]
            out = self.run_batch(fake, specs, max_inflight=3)
        self.assertEqual(out.counts["done"], 7)
        self.assertLessEqual(peak, 3)

    def test_rerun_skips_finished_jobs(self) -> None:
        with FakeMuse() as fake:
            self.run_batch(fake, [spec("a", "one"), spec("b", "two")])
            self.run_batch(fake, [spec("a", "one"), spec("b", "two"), spec("c", "three")])
            self.assertEqual(len(fake.created), 3)

    def test_changed_prompt_renders_again(self) -> None:
        with FakeMuse() as fake:
            self.run_batch(fake, [spec("a", "one")])
            self.run_batch(fake, [spec("a", "one, but sunset")])
            self.assertEqual([c["prompt"] for c in fake.created], ["one", "one, but sunset"])

    def test_wrong_key_stops_batch_without_burning_attempts(self) -> None:
        with FakeMuse(api_key="right") as fake:
            out = self.run_batch(fake, [spec("a", "x"), spec("b", "y")], api_key="wrong")
        self.assertIsNotNone(out.fatal)
        self.assertEqual(out.counts["pending"], 2)
        self.assertTrue(all(r.attempts == 0 for r in self.store.rows("b")))

    def test_resume_polls_running_job_instead_of_resubmitting(self) -> None:
        with FakeMuse(polls_to_finish=1) as fake:
            self.store.sync("b", [spec("a", "resume me")])
            client = MuseClient(fake.url, "k")
            remote = client.create_video({"prompt": "resume me"})
            self.store.mark_running("b", "a", remote, 1)
            out = self.run_batch(fake, [spec("a", "resume me")])
            self.assertEqual(len(fake.created), 1)
        self.assertEqual(out.counts["done"], 1)

    def test_queued_on_server_waits_without_resending_or_charging(self) -> None:
        # 6 polls x 600 s queued = an hour waiting for a free account: past job_timeout (1800 s), but
        # the job never started, so it is neither re-sent (a duplicate in Muse's queue) nor charged
        with FakeMuse(polls_to_finish=1, queued_polls=6) as fake:
            out = self.run_batch(fake, [spec("a", "STUCK in queue")], poll_interval=600, job_timeout=1800)
            self.assertEqual(len(fake.created), 1)
        self.assertEqual(out.counts["done"], 1)
        self.assertEqual(self.store.rows("b")[0].attempts, 1)

    def test_busy_server_failure_is_not_charged(self) -> None:
        with FakeMuse(polls_to_finish=1) as fake:
            out = self.run_batch(fake, [spec("a", "BUSY then fine")], max_attempts=1)
            self.assertEqual(len(fake.created), 2)        # sent again even with a single attempt allowed
        self.assertEqual(out.counts["done"], 1)

    def test_local_reference_image_sent_as_data_url(self) -> None:
        img = Path(self.tmp.name) / "p.png"
        img.write_bytes(b"\x89PNG fake")
        with FakeMuse() as fake:
            self.run_batch(fake, [spec("a", "product", images=("p.png",))])
            sent = fake.created[0]["images"][0]
        self.assertTrue(sent.startswith("data:image/png;base64,"))

    def test_missing_reference_fails_only_that_job(self) -> None:
        with FakeMuse() as fake:
            out = self.run_batch(fake, [spec("a", "x", images=("nope.png",)), spec("b", "y")])
        self.assertEqual(out.counts["failed"], 1)
        self.assertEqual(out.counts["done"], 1)


if __name__ == "__main__":
    unittest.main()
