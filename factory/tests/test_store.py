from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from muse_factory.jobs import JobSpec
from muse_factory.store import DONE, FAILED, PENDING, RUNNING, Store


def spec(job: str, prompt: str = "p") -> JobSpec:
    return JobSpec(job_id=job, prompt=prompt, aspect="9:16", duration=10)


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "f.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def status(self, job: str) -> str:
        return {r.job_id: r for r in self.store.rows("b")}[job].status

    def test_keep_done_marks_stale_instead_of_rerendering(self) -> None:
        self.store.sync("b", [spec("a"), spec("x")])
        self.store.mark_done("b", "a", "out/a.mp4", 10.0)
        old_hash = self.store.hashes("b")["a"]
        counts = self.store.sync("b", [spec("a", "đã sửa"), spec("x", "đã sửa")], keep_done=True)
        self.assertEqual((counts["stale"], counts["changed"]), (1, 1))   # pending x is simply updated
        row = {r.job_id: r for r in self.store.rows("b")}["a"]
        self.assertEqual((row.status, row.output, row.spec.prompt), (DONE, "out/a.mp4", "p"))
        self.assertEqual(self.store.hashes("b")["a"], old_hash)
        self.assertNotEqual(self.store.hashes("b")["a"], spec("a", "đã sửa").spec_hash())
        # default behaviour (CLI): an edited job is rendered again
        counts = self.store.sync("b", [spec("a", "đã sửa")])
        self.assertEqual(counts["changed"], 1)
        self.assertEqual(self.status("a"), PENDING)

    def test_redo_resets_one_job_and_inserts_new_ones(self) -> None:
        self.store.sync("b", [spec("a"), spec("c")])
        self.store.mark_done("b", "a", "out/a.mp4", 10.0)
        self.store.mark_done("b", "c", "out/c.mp4", 10.0)
        self.store.redo("b", spec("a", "bản mới"))
        rows = {r.job_id: r for r in self.store.rows("b")}
        self.assertEqual((rows["a"].status, rows["a"].output, rows["a"].spec.prompt), (PENDING, None, "bản mới"))
        self.assertEqual(rows["c"].status, DONE)
        self.store.redo("b", spec("t01-s123456-b2"))
        self.assertEqual(self.status("t01-s123456-b2"), PENDING)
        # a running job is left alone
        self.store.mark_running("b", "c", "remote", 1)
        self.store.redo("b", spec("c", "đổi"))
        self.assertEqual(self.status("c"), RUNNING)

    def test_prune_drops_only_unrendered_jobs_that_are_gone(self) -> None:
        self.store.sync("b", [spec(j) for j in "abcde"])
        self.store.mark_done("b", "a", "out/a.mp4", 1.0)
        self.store.mark_failed("b", "c", "lỗi")
        self.store.mark_running("b", "d", "r", 1)
        dropped = self.store.prune("b", keep={"e"})
        self.assertEqual(dropped, 2)                             # b (pending) and c (failed)
        self.assertEqual({r.job_id for r in self.store.rows("b")}, {"a", "d", "e"})
        self.assertEqual(self.store.counts("b")[FAILED], 0)

    def test_hashes_are_per_batch(self) -> None:
        self.store.sync("b", [spec("a")])
        self.store.sync("other", [spec("a", "khác")])
        self.assertNotEqual(self.store.hashes("b")["a"], self.store.hashes("other")["a"])


if __name__ == "__main__":
    unittest.main()
