"""Score every angle picture Muse drew against the real photos, and count the ones that are
sent as face references although they score under faces.MATCH (0.36).

    python spikes/angle_audit.py
"""

from __future__ import annotations

from pathlib import Path

from _common import fmt, save, setup
from muse_factory import faces
from muse_factory.characters import face_refs
from muse_factory.films import FACE_REFS


def main() -> None:
    lib, qc = setup()
    rows: list[dict] = []
    for char in lib.characters():
        folder = lib.char_dir(char["id"])
        real = faces.subject_refs(char.get("analysis"), folder, "face") or [
            folder / p for p in char.get("photos") or [] if (folder / p).is_file()]
        used = {Path(p).name for size in ("", "toàn cảnh") for p in face_refs(lib, char, FACE_REFS, size)}
        print(f"\n{char['name']} ({char['id']}): {len(real)} ảnh thật, ảnh mẫu đang gửi: {sorted(used)}")
        for angle in char.get("angles") or []:
            path = folder / angle["file"]
            if not path.is_file():
                continue
            try:
                now = faces.image_score(qc, real, path)
            except (OSError, ValueError) as exc:
                now = None
                print("  lỗi chấm:", exc)
            row = {"character": char["name"], "cid": char["id"], "view": angle["view"], "file": angle["file"],
                   "stored": angle.get("score"), "score": now, "used": angle["file"] in used,
                   "human": bool((char.get("analysis") or {}).get("human"))}
            rows.append(row)
            verdict = "không thấy mặt" if now is None else ("đạt" if now >= faces.MATCH else "DƯỚI 0.36")
            print(f"  {angle['view']:14} lưu {fmt(angle.get('score'))}  chấm lại {fmt(now)}  "
                  f"{'DÙNG' if row['used'] else '    '}  {verdict}")
    scored = [r for r in rows if r["score"] is not None]
    summary = {"angles": len(rows), "scored": len(scored), "no_face": len(rows) - len(scored),
               "under_match": sum(1 for r in scored if r["score"] < faces.MATCH),
               "under_loose": sum(1 for r in scored if r["score"] < faces.LOOSE),
               "used": sum(1 for r in rows if r["used"]),
               "used_under_match": sum(1 for r in scored if r["used"] and r["score"] < faces.MATCH),
               "used_unscored": sum(1 for r in rows if r["used"] and r["score"] is None),
               "min": min((r["score"] for r in scored), default=None),
               "max": max((r["score"] for r in scored), default=None)}
    print("\nTổng:", summary)
    print("Đã lưu:", save("angle_audit.json", {"summary": summary, "rows": rows}))


if __name__ == "__main__":
    main()
