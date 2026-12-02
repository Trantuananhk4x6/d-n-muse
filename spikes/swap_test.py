"""Does the real-face swap make rendered clips look like the character?

For rendered film clips whose scene shows a character with face_consent: swap into a copy
(spikes/out/swap/, the clip in output/ is not touched) and score the faces before and after with
faceqc (SFace, a different model from the swapper's ArcFace, so this is not the swapper grading
itself). Acceptance: median after >= 0.36. Characters without consent are refused.

    python spikes/swap_test.py [--film ID] [--limit N] [--no-enhance]
"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from _common import OUT, film_jobs, fmt, med, save, setup
from muse_factory import faceswap
from muse_factory.likeness import sample_frames


def faces_median(qc, people: dict[str, list[Path]], clip: Path, tmp: Path) -> float | None:
    frames = sample_frames(clip, tmp)
    found = qc.score(people, frames).get("faces") or []
    return med([f["score"] for f in found]) if found else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--film", default="")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--no-enhance", action="store_true")
    args = ap.parse_args()
    lib, qc = setup()
    fs = faceswap.FaceSwap()
    if not fs.available():
        raise SystemExit("faceswap (127.0.0.1:18640) chưa chạy.")
    rows: list[dict] = []
    refused: set[str] = set()
    for job in film_jobs(lib, args.film):
        if len(rows) >= args.limit:
            break
        cast = faceswap.clip_cast(lib, job.clip)
        refused |= {p["name"] for p in cast if not p["swap"]}
        if not any(p["swap"] for p in cast):
            continue
        people = {p["name"]: p["refs"] for p in cast}
        dest = OUT / "swap" / job.film["id"] / f"{job.job}.mp4"
        with tempfile.TemporaryDirectory() as tmp:
            before = faces_median(qc, people, job.clip, Path(tmp) / "a")
            summary = faceswap.swap_clip(lib, fs, job.clip, dest=dest, enhance=not args.no_enhance, cast=cast)
            after = faces_median(qc, people, dest, Path(tmp) / "b") if dest.is_file() else None
        row = {"film": job.film["id"], "job": job.job, "before": before, "after": after, **(summary or {})}
        rows.append(row)
        print(f"{row['film']}/{row['job']:16} trước {fmt(before)}  sau {fmt(after)}  "
              f"{row.get('swapped_frames', 0)}/{row.get('frames', 0)} khung  {row.get('seconds', 0)} s")
    summary = {"n": len(rows), "before_median": med([r["before"] for r in rows]),
               "after_median": med([r["after"] for r in rows]),
               "seconds_median": med([r.get("seconds") for r in rows]),
               "refused_no_consent": sorted(refused)}
    print("\nTổng:", summary)
    if refused:
        print("Chưa có cờ đồng ý (không ghép):", ", ".join(sorted(refused)))
    print("Đã lưu:", save("swap.json", {"summary": summary, "rows": rows}))


if __name__ == "__main__":
    main()
