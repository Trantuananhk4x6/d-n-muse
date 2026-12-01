"""Does the face morph at the start of a clip, and for how many frames?

For each clip: the first 1.5 s frame by frame (frame difference YDIF + face score against the
real photos and against the face in [图1]) compared with the clip's own steady state. Chained
clips are the subject; keyframe clips are the control group.

    python spikes/morph_test.py [--film ID] [--limit N]
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from _common import face_series, film_jobs, fmt, head_frames, med, save, setup, spread_frames
from muse_factory.likeness import expected_people
from muse_factory.media import clip_stats

HEAD_SECONDS = 1.5
JUMP = 3.0         # a frame difference this many times the clip's steady median is a jump
FACE_DROP = 0.10   # a face score this far under the clip's steady median is a different-looking face


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--film", default="")
    ap.add_argument("--limit", type=int, default=30)
    args = ap.parse_args()
    lib, qc = setup()
    jobs = [j for j in film_jobs(lib, args.film) if j.ref]
    jobs = [j for j in jobs if j.kind == "chain"][: args.limit] + [j for j in jobs if j.kind == "keyframe"][: args.limit]
    rows: list[dict] = []
    print(f"{'phim/cảnh':24} {'loại':8} {'khung nhảy':>14} {'mặt xấu đến':>11} {'f0':>6} {'f6':>6} {'f12':>6} "
          f"{'cuối':>6} {'ổn định':>7} {'f0~图1':>7} {'cuối~图1':>8}")
    with tempfile.TemporaryDirectory() as tmp:
        for n, job in enumerate(jobs):
            stats = clip_stats(job.clip)
            count = round(HEAD_SECONDS * (stats.fps or 24.0))
            motion = list(stats.motion)
            steady_motion = med(list(motion[count:])) or 0.0
            jumps = [i for i, v in enumerate(motion[:count]) if i and steady_motion and v > JUMP * steady_motion]
            people = expected_people(lib, job.film, job.scene)
            head = head_frames(job.clip, Path(tmp) / f"{n}h", count)
            rest = spread_frames(job.clip, Path(tmp) / f"{n}s", 2.0)
            series = face_series(qc, {**people, "__ref": [job.ref]}, head + rest)
            real = [min((row[p] for p in people if p in row), default=None) for row in series] if people else []
            steady_face = med(real[len(head):]) if real else None
            bad = [i + 1 for i, v in enumerate(real[: len(head)])
                   if v is not None and steady_face is not None and v < steady_face - FACE_DROP]
            to_ref = [row.get("__ref") for row in series[: len(head)]]
            pick = lambda xs, i: xs[i] if xs and i < len(xs) else None  # noqa: E731
            row = {"film": job.film["id"], "job": job.job, "kind": job.kind, "fps": stats.fps,
                   "steady_motion": steady_motion, "motion_head": [round(v, 2) for v in motion[:count]],
                   "jump_frames": jumps, "face_bad_until": max(bad, default=0), "face_head": real[: len(head)],
                   "face_steady": steady_face, "face_vs_ref_head": to_ref}
            rows.append(row)
            print(f"{row['film'] + '/' + row['job']:24} {row['kind']:8} {str(jumps[:4]):>14} {row['face_bad_until']:>11} "
                  f"{fmt(pick(real, 0)):>6} {fmt(pick(real, 6)):>6} {fmt(pick(real, 12)):>6} {fmt(pick(real, len(head) - 1)):>6} "
                  f"{fmt(steady_face):>7} {fmt(pick(to_ref, 0)):>7} {fmt(pick(to_ref, len(head) - 1)):>8}")
    summary = {}
    for kind in ("chain", "keyframe"):
        part = [r for r in rows if r["kind"] == kind]
        last_jump = [max(r["jump_frames"]) + 1 if r["jump_frames"] else 0 for r in part]
        summary[kind] = {
            "n": len(part), "clips_with_jump": sum(1 for v in last_jump if v),
            "jump_until_median": med([float(v) for v in last_jump if v]), "jump_until_max": max(last_jump, default=0),
            "clips_with_bad_face_head": sum(1 for r in part if r["face_bad_until"]),
            "bad_face_until_max": max((r["face_bad_until"] for r in part), default=0),
            "motion_f1_median": med([r["motion_head"][1] for r in part if len(r["motion_head"]) > 1]),
            "motion_steady_median": med([r["steady_motion"] for r in part]),
            "face_f0_median": med([r["face_head"][0] for r in part if r["face_head"]]),
            "face_steady_median": med([r["face_steady"] for r in part]),
            "face_vs_ref_f0_median": med([r["face_vs_ref_head"][0] for r in part if r["face_vs_ref_head"]]),
            "face_vs_ref_end_median": med([r["face_vs_ref_head"][-1] for r in part if r["face_vs_ref_head"]])}
        print(f"\n{kind}: {summary[kind]}")
    print("\nĐã lưu:", save("morph.json", {"summary": summary, "rows": rows}))


if __name__ == "__main__":
    main()
