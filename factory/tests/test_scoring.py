from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from muse_factory import scoring
from muse_factory.films import base_job, chosen_clip
from muse_factory.store import DONE, JobRow


def row(job: str, path: Path, status: str = DONE) -> JobRow:
    return JobRow(batch="phim-x", job_id=job, spec=None, status=status, remote_id=None,  # type: ignore[arg-type]
                  submitted_at=None, attempts=1, not_before=0.0, error=None, output=str(path), seconds=10.0)


def clip(folder: Path, name: str, face: dict | None = None, qc: dict | None = None) -> Path:
    path = folder / f"{name}.mp4"
    path.write_bytes(b"v")
    if face is not None:
        path.with_suffix(".face.json").write_text(json.dumps(face), encoding="utf-8")
    if qc is not None:
        path.with_suffix(".qc.json").write_text(json.dumps(qc), encoding="utf-8")
    return path


class ScoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_a_clean_same_person_clip_scores_full_marks(self) -> None:
        report = scoring.take_report(clip(self.dir, "a", {"median": 0.45}, {"noise": 0.0003, "flicker": 0.0, "cuts": 0}))
        self.assertEqual((report["score"], report["notes"]), (100, []))

    def test_drifted_face_and_flawed_picture_lose_points_with_reasons(self) -> None:
        report = scoring.take_report(clip(self.dir, "b", {"median": 0.2, "weak": True},
                                          {"noise": 0.009, "flicker": 0.3, "cuts": 2, "flaw": "x", "rejected": 1}))
        self.assertLess(report["score"], 25)
        self.assertEqual(report["picture"], 0)
        for reason in ("mặt đổi giữa clip", "hình nhiễu", "hình nhấp nháy", "nhảy hình giữa clip"):
            self.assertIn(reason, report["notes"])

    def test_unchecked_face_is_neutral(self) -> None:
        report = scoring.take_report(clip(self.dir, "c"))
        self.assertEqual((report["face"], report["picture"]), (36, 40))

    def test_episode_uses_the_best_take_unless_the_editor_picked(self) -> None:
        scene = {"id": "s000001", "takes": ["t01-s000001-b2", "t01-s000001-b3"]}
        base = base_job(1, scene)
        paths = {base: clip(self.dir, base, {"median": 0.2}),
                 "t01-s000001-b2": clip(self.dir, "t01-s000001-b2", {"median": 0.42}),
                 "t01-s000001-b3": clip(self.dir, "t01-s000001-b3", {"median": 0.3})}
        rows = {job: row(job, p) for job, p in paths.items()}
        self.assertEqual(chosen_clip(rows, 1, scene), paths["t01-s000001-b2"])           # best face wins
        self.assertEqual(chosen_clip(rows, 1, {**scene, "pick": base}), paths[base])     # the editor's choice stays
        rows["t01-s000001-b2"].status = "running"
        self.assertEqual(chosen_clip(rows, 1, scene), paths["t01-s000001-b3"])           # only finished takes count
        tie = {"id": "s000002", "takes": ["t01-s000002-b2"]}
        rows2 = {job: row(job, clip(self.dir, job)) for job in (base_job(1, tie), "t01-s000002-b2")}
        self.assertEqual(chosen_clip(rows2, 1, tie).stem, base_job(1, tie))              # a tie keeps the base take


class QueueTest(unittest.TestCase):
    def test_queue_lists_running_waiting_and_eta(self) -> None:
        import time
        from muse_factory.config import Settings
        from muse_factory.jobs import JobSpec
        from muse_factory.store import Store
        from muse_factory.studio import Studio
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            studio = Studio(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
            store = Store(studio.s.db_path)
            try:
                store.sync("phim-x", [JobSpec(job_id=f"t01-s00000{i}", prompt=f"cảnh {i}", aspect="9:16", duration=10)
                                      for i in range(5)])
                store.mark_running("phim-x", "t01-s000000", "r0", 1)
                store.mark_running("phim-x", "t01-s000001", "r1", 1)
                store.mark_done("phim-x", "t01-s000001", str(root / "a.mp4"), 10.0)
                store.db.execute("UPDATE jobs SET submitted_at=?, updated_at=? WHERE job_id='t01-s000001'",
                                 (time.time() - 200, time.time()))
                store.db.execute("UPDATE jobs SET submitted_at=? WHERE job_id='t01-s000000'", (time.time() - 50,))
                store.db.commit()
                self.assertAlmostEqual(store.render_seconds(), 200, delta=2)
            finally:
                store.close()
            studio.capacity = lambda: 2
            studio.running = lambda name: True
            q = studio.queue()
        self.assertEqual(q["render_seconds"], 200)
        self.assertEqual([r["job"] for r in q["running"]], ["t01-s000000"])
        self.assertAlmostEqual(q["running"][0]["progress"], 0.25, delta=0.02)
        b = q["batches"][0]
        self.assertEqual((b["running"], b["waiting"], b["done"], b["total"]), (1, 3, 1, 5))
        # 150 s left on the running one over 2 slots + 3 waiting = 2 rounds of 200 s
        self.assertAlmostEqual(q["eta"], 75 + 400, delta=3)
        self.assertEqual(b["eta"], q["eta"])


if __name__ == "__main__":
    unittest.main()
