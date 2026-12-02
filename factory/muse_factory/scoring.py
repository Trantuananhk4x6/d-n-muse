"""Take scoreboard: one 0-100 score per finished clip, from what the checks already measured.

Face (60): the clip's face likeness median from <clip>.face.json (likeness.check_clip),
  MATCH (same person) and above = full marks, FLOOR and below = none, linear between;
  a clip marked weak (drifted mid-clip) loses a further third.
Picture (40): <clip>.qc.json (qc.check): noise, flicker, inner cuts each cost points, a clip that
  was already rejected once for a soft flaw and kept loses some more.

Nothing here calls Muse or ffmpeg: it reads sidecars, so the whole film can be scored on every
page load. A clip with no face check (no people, checker down) scores its face part as neutral,
so it neither wins nor loses a take comparison on faces it never had measured.
"""

from __future__ import annotations

import json
from pathlib import Path

FACE_POINTS, PICTURE_POINTS = 60, 40
MATCH, FLOOR = 0.36, 0.12          # SFace cosine: same person / clearly someone else
NEUTRAL_FACE = 0.6                 # share of the face points for a clip without a face check
NOISE_FULL, NOISE_ZERO = 0.0015, 0.008
FLICKER_FULL, FLICKER_ZERO = 0.03, 0.25
CUT_COST = 8


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _ramp(value: float, full: float, zero: float) -> float:
    """1.0 at `full` (or better), 0.0 at `zero` (or worse), linear between."""
    if zero == full:
        return 1.0
    return max(0.0, min(1.0, (zero - value) / (zero - full)))


def take_report(clip: Path) -> dict:
    """{"score": 0-100, "face": points, "picture": points, "notes": [Vietnamese]} for one clip."""
    clip = Path(clip)
    face_data, qc_data = _read(clip.with_suffix(".face.json")), _read(clip.with_suffix(".qc.json"))
    notes: list[str] = []
    median = face_data.get("median")
    if isinstance(median, (int, float)):
        share = max(0.0, min(1.0, (median - FLOOR) / (MATCH - FLOOR)))
        if face_data.get("weak"):
            share *= 2 / 3
            notes.append("mặt đổi giữa clip")
        if median < MATCH:
            notes.append(f"mặt giống {round(median * 100)}%" if median >= FLOOR else "mặt khác người thật")
        face = FACE_POINTS * share
    else:
        face = FACE_POINTS * NEUTRAL_FACE
    picture = float(PICTURE_POINTS)
    noise, flicker, cuts = qc_data.get("noise"), qc_data.get("flicker"), qc_data.get("cuts")
    if isinstance(noise, (int, float)):
        lost = 15 * (1 - _ramp(noise, NOISE_FULL, NOISE_ZERO))
        picture -= lost
        if lost >= 5:
            notes.append("hình nhiễu")
    if isinstance(flicker, (int, float)):
        lost = 15 * (1 - _ramp(flicker, FLICKER_FULL, FLICKER_ZERO))
        picture -= lost
        if lost >= 5:
            notes.append("hình nhấp nháy")
    if isinstance(cuts, int) and cuts > 0:
        picture -= CUT_COST * cuts
        notes.append("nhảy hình giữa clip")
    if qc_data.get("flaw") and qc_data.get("rejected"):
        picture -= 5
    picture = max(0.0, picture)
    return {"score": round(face + picture), "face": round(face), "picture": round(picture), "notes": notes}


def best_of(clips: list[Path]) -> Path | None:
    """The highest-scoring clip; on a tie the earlier one (the base take) stays."""
    best: tuple[int, Path] | None = None
    for clip in clips:
        score = take_report(clip)["score"]
        if best is None or score > best[0]:
            best = (score, clip)
    return best[1] if best else None
