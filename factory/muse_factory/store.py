"""SQLite job state so a batch can stop and resume without paying for a video twice."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from .jobs import JobSpec

PENDING, RUNNING, DONE, FAILED = "pending", "running", "done", "failed"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    batch       TEXT NOT NULL,
    job_id      TEXT NOT NULL,
    spec_hash   TEXT NOT NULL,
    spec_json   TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',
    remote_id   TEXT,
    submitted_at REAL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    not_before  REAL NOT NULL DEFAULT 0,
    error       TEXT,
    output      TEXT,
    seconds     REAL,
    updated_at  REAL NOT NULL,
    PRIMARY KEY (batch, job_id)
);
"""


@dataclass
class JobRow:
    batch: str
    job_id: str
    spec: JobSpec
    status: str
    remote_id: str | None
    submitted_at: float | None
    attempts: int
    not_before: float
    error: str | None
    output: str | None
    seconds: float | None


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # many threads (runners, web requests, background chores) open the DB at once:
        # wait for locks instead of failing, and only switch to WAL once (it needs an exclusive lock)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        for attempt in range(20):  # switching journal mode ignores busy_timeout: retry, then give up
            try:
                if self.db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                    self.db.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError:
                time.sleep(0.02 * (attempt + 1))  # another thread holds the file; WAL is optional
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():
            self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    # ---- loading a batch -------------------------------------------------
    def sync(self, batch: str, specs: list[JobSpec], keep_done: bool = False) -> dict[str, int]:
        """Insert new jobs, reset jobs whose content changed, keep finished ones.
        keep_done: an edited but already finished job is left as is ("stale"); the editor
        decides with `redo` whether it is worth another render."""
        counts = {"new": 0, "changed": 0, "kept": 0, "stale": 0}
        now = time.time()
        with self.db:
            for spec in specs:
                old = self.db.execute(
                    "SELECT spec_hash, status FROM jobs WHERE batch=? AND job_id=?",
                    (batch, spec.job_id)).fetchone()
                if old is None:
                    self.db.execute(
                        "INSERT INTO jobs (batch, job_id, spec_hash, spec_json, updated_at)"
                        " VALUES (?,?,?,?,?)",
                        (batch, spec.job_id, spec.spec_hash(), spec.to_json(), now))
                    counts["new"] += 1
                elif old["spec_hash"] != spec.spec_hash() and keep_done and old["status"] == DONE:
                    counts["stale"] += 1
                elif old["spec_hash"] != spec.spec_hash() and old["status"] != RUNNING:
                    self.db.execute(
                        "UPDATE jobs SET spec_hash=?, spec_json=?, status='pending', remote_id=NULL,"
                        " attempts=0, not_before=0, error=NULL, output=NULL, seconds=NULL,"
                        " updated_at=? WHERE batch=? AND job_id=?",
                        (spec.spec_hash(), spec.to_json(), now, batch, spec.job_id))
                    counts["changed"] += 1
                else:
                    if old["spec_hash"] == spec.spec_hash():
                        # group/order may change without re-rendering
                        self.db.execute("UPDATE jobs SET spec_json=? WHERE batch=? AND job_id=?",
                                        (spec.to_json(), batch, spec.job_id))
                    counts["kept"] += 1
        return counts

    def redo(self, batch: str, spec: JobSpec) -> None:
        """Render one job again with its current spec (keeps nothing of the old result)."""
        with self.db:
            cur = self.db.execute(
                "UPDATE jobs SET spec_hash=?, spec_json=?, status='pending', remote_id=NULL, attempts=0,"
                " not_before=0, error=NULL, output=NULL, seconds=NULL, updated_at=?"
                " WHERE batch=? AND job_id=? AND status!='running'",
                (spec.spec_hash(), spec.to_json(), time.time(), batch, spec.job_id))
            if cur.rowcount == 0 and not self.db.execute(
                    "SELECT 1 FROM jobs WHERE batch=? AND job_id=?", (batch, spec.job_id)).fetchone():
                self.db.execute("INSERT INTO jobs (batch, job_id, spec_hash, spec_json, updated_at)"
                                " VALUES (?,?,?,?,?)",
                                (batch, spec.job_id, spec.spec_hash(), spec.to_json(), time.time()))

    def rename(self, batch: str, old: str, spec: JobSpec) -> bool:
        """Move a finished job to a new id (scene ids became stable) and adopt the current
        spec so it does not show up as edited."""
        with self.db:
            if self.db.execute("SELECT 1 FROM jobs WHERE batch=? AND job_id=?", (batch, spec.job_id)).fetchone():
                return False
            cur = self.db.execute(
                "UPDATE jobs SET job_id=?, spec_hash=?, spec_json=?, updated_at=? WHERE batch=? AND job_id=?",
                (spec.job_id, spec.spec_hash(), spec.to_json(), time.time(), batch, old))
        return cur.rowcount == 1

    def prune(self, batch: str, keep: set[str]) -> int:
        """Drop not-yet-rendered jobs whose scene no longer exists."""
        with self.db:
            rows = self.db.execute("SELECT job_id FROM jobs WHERE batch=? AND status IN ('pending','failed')",
                                   (batch,)).fetchall()
            gone = [r[0] for r in rows if r[0] not in keep]
            self.db.executemany("DELETE FROM jobs WHERE batch=? AND job_id=?", [(batch, g) for g in gone])
        return len(gone)

    def hashes(self, batch: str) -> dict[str, str]:
        return {r[0]: r[1] for r in self.db.execute(
            "SELECT job_id, spec_hash FROM jobs WHERE batch=?", (batch,))}

    def reset_failed(self, batch: str) -> int:
        with self.db:
            cur = self.db.execute(
                "UPDATE jobs SET status='pending', attempts=0, not_before=0, error=NULL,"
                " updated_at=? WHERE batch=? AND status='failed'", (time.time(), batch))
        return cur.rowcount

    # ---- queries -----------------------------------------------------------
    def rows(self, batch: str, status: str | None = None) -> list[JobRow]:
        sql = "SELECT * FROM jobs WHERE batch=?"
        args: tuple = (batch,)
        if status:
            sql += " AND status=?"
            args += (status,)
        return [_row(r) for r in self.db.execute(sql + " ORDER BY job_id", args)]

    def ready_candidates(self, batch: str, now: float, limit: int = 200) -> list[JobRow]:
        rows = self.db.execute(
            "SELECT * FROM jobs WHERE batch=? AND status='pending' AND not_before<=?"
            " ORDER BY attempts, job_id LIMIT ?", (batch, now, limit)).fetchall()
        return [_row(r) for r in rows]

    def status_map(self, batch: str) -> dict[str, tuple[str, str | None]]:
        return {r[0]: (r[1], r[2]) for r in self.db.execute(
            "SELECT job_id, status, output FROM jobs WHERE batch=?", (batch,))}

    def earliest_pending(self, batch: str) -> float | None:
        r = self.db.execute("SELECT MIN(not_before) FROM jobs WHERE batch=? AND status='pending'",
                            (batch,)).fetchone()
        return r[0]

    def counts(self, batch: str) -> dict[str, int]:
        out = {PENDING: 0, RUNNING: 0, DONE: 0, FAILED: 0}
        for status, n in self.db.execute(
                "SELECT status, COUNT(*) FROM jobs WHERE batch=? GROUP BY status", (batch,)):
            out[status] = n
        return out

    def batches(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT DISTINCT batch FROM jobs ORDER BY batch")]

    # ---- transitions -------------------------------------------------------
    def render_seconds(self, limit: int = 40) -> float | None:
        """Median wall time of the latest finished renders (send -> done), for queue ETAs."""
        rows = self.db.execute(
            "SELECT updated_at - submitted_at FROM jobs WHERE status='done' AND submitted_at IS NOT NULL"
            " ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        times = sorted(r[0] for r in rows if r[0] is not None and 20 <= r[0] <= 3600)
        return times[len(times) // 2] if times else None

    def _set(self, batch: str, job_id: str, **cols: object) -> None:
        cols["updated_at"] = time.time()
        sets = ", ".join(f"{k}=?" for k in cols)
        with self.db:
            self.db.execute(f"UPDATE jobs SET {sets} WHERE batch=? AND job_id=?",
                            (*cols.values(), batch, job_id))

    def mark_running(self, batch: str, job_id: str, remote_id: str, attempts: int) -> None:
        self._set(batch, job_id, status=RUNNING, remote_id=remote_id,
                  submitted_at=time.time(), attempts=attempts, error=None)

    def mark_done(self, batch: str, job_id: str, output: str, seconds: float) -> None:
        self._set(batch, job_id, status=DONE, output=output, seconds=seconds, error=None)

    def mark_retry(self, batch: str, job_id: str, error: str, not_before: float,
                   attempts: int | None = None) -> None:
        cols: dict[str, object] = {"status": PENDING, "remote_id": None, "error": error,
                                   "not_before": not_before}
        if attempts is not None:
            cols["attempts"] = attempts
        self._set(batch, job_id, **cols)

    def mark_failed(self, batch: str, job_id: str, error: str) -> None:
        self._set(batch, job_id, status=FAILED, remote_id=None, error=error)


def _row(r: sqlite3.Row) -> JobRow:
    return JobRow(batch=r["batch"], job_id=r["job_id"], spec=JobSpec.from_json(r["spec_json"]),
                  status=r["status"], remote_id=r["remote_id"], submitted_at=r["submitted_at"],
                  attempts=r["attempts"], not_before=r["not_before"], error=r["error"],
                  output=r["output"], seconds=r["seconds"])
