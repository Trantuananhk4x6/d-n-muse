"""Does Muse use [图1] as the REAL first frame, or only as a reference picture?

For every rendered scene with a start image: SSIM(frame 0, [图1]) against two yardsticks
(frame 0 vs frame 1 = "the same picture"; frame 0 vs another scene's start image = "unrelated"),
plus SFace: the face in frame 0 against the face in [图1], and both against the real photos.

    python spikes/first_frame_test.py [--film ID] [--limit N]
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from _common import face_series, film_jobs, fmt, head_frames, med, save, setup, ssim
from muse_factory.likeness import expected_people

FIELDS = ("ssim_ref", "ssim_next", "ssim_other", "face_f0_ref", "face_ref_real", "face_f0_real")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--film", default="")
    ap.add_argument("--limit", type=int, default=40)
    args = ap.parse_args()
    lib, qc = setup()
    jobs = [j for j in film_jobs(lib, args.film) if j.ref][: args.limit]
    rows: list[dict] = []
    print(f"{'phim/cảnh':24} {'[图1]':8} {'SSIM f0':>7} {'f0~f1':>6} {'lạ':>6} {'f0~图1':>7} {'图1~thật':>8} {'f0~thật':>8}")
    with tempfile.TemporaryDirectory() as tmp:
        for n, job in enumerate(jobs):
            frames = head_frames(job.clip, Path(tmp) / str(n), 2)
            if len(frames) < 2:
                continue
            other = next((o.ref for o in jobs if o.ref and o.kind == job.kind and o.film["id"] == job.film["id"]
                          and o.scene.get("location") != job.scene.get("location")), None)
            people = expected_people(lib, job.film, job.scene)
            real = face_series(qc, people, [job.ref, frames[0]]) if people else [{}, {}]
            row = {"film": job.film["id"], "job": job.job, "kind": job.kind,
                   "ssim_ref": ssim(frames[0], job.ref), "ssim_next": ssim(frames[0], frames[1]),
                   "ssim_other": ssim(frames[0], other) if other else None,
                   "face_f0_ref": face_series(qc, {"ref": [job.ref]}, [frames[0]])[0].get("ref"),
                   "face_ref_real": min(real[0].values()) if real[0] else None,
                   "face_f0_real": min(real[1].values()) if real[1] else None}
            rows.append(row)
            print(f"{row['film'] + '/' + row['job']:24} {row['kind']:8} " + " ".join(f"{fmt(row[k]):>7}" for k in FIELDS))
    summary = {}
    for kind in ("keyframe", "chain"):
        part = [r for r in rows if r["kind"] == kind]
        got = [r["ssim_ref"] for r in part if r["ssim_ref"] is not None]
        summary[kind] = {"n": len(part), **{k: med([r[k] for r in part]) for k in FIELDS},
                         "ssim_ref_min": min(got, default=None), "ssim_ref_max": max(got, default=None)}
        print(f"\n{kind}: {summary[kind]}")
    print("\nĐã lưu:", save("first_frame.json", {"summary": summary, "rows": rows}))


if __name__ == "__main__":
    main()
