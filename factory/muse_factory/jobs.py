"""Read a jobs CSV into validated JobSpec rows.

Columns (header names are case-insensitive, Vietnamese aliases accepted):
  id        optional, unique; default = row number
  prompt    required; may use {column} placeholders filled from the same row
  aspect    9:16 | 16:9 | 1:1           (default from settings)
  duration  5..10 seconds                (default from settings)
  images    reference image paths/URLs, separated by |
  group     clips with the same group are joined into one final video
  order     order inside the group (number)
  extra     extra instruction appended to the prompt
Any other column is a variable for the {placeholders}.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .errors import FactoryError

ASPECTS = {"9:16", "16:9", "1:1"}
ALIASES = {
    "id": "id", "ma": "id", "mã": "id",
    "prompt": "prompt", "noi_dung": "prompt", "nội dung": "prompt",
    "aspect": "aspect", "ty_le": "aspect", "tỉ lệ": "aspect", "khung": "aspect",
    "duration": "duration", "thoi_luong": "duration", "giây": "duration",
    "images": "images", "image": "images", "anh": "images", "ảnh": "images",
    "group": "group", "nhom": "group", "nhóm": "group",
    "order": "order", "thu_tu": "order", "thứ tự": "order",
    "extra": "extra", "ghi_chu": "extra",
}
_SAFE_ID = re.compile(r"[^0-9A-Za-z._-]+")
_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


@dataclass(frozen=True)
class JobSpec:
    job_id: str
    prompt: str
    aspect: str
    duration: int
    images: tuple[str, ...] = ()
    group: str = ""
    order: int = 0
    extra: str = ""
    after: str = ""       # job_id that must finish first (same batch)
    chain: bool = False   # start from the last frame of `after` (scene continuity)

    def spec_hash(self) -> str:
        """Changes only when something that affects the generated video changes."""
        core = {k: v for k, v in asdict(self).items() if k not in ("job_id", "group", "order")}
        for key in ("after", "chain"):  # absent when unset: keeps hashes of older jobs stable
            if not core[key]:
                del core[key]
        if not self.chain:   # only waiting for another job (e.g. its voice): the video itself is the same
            core.pop("after", None)
        return hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()[:16]

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @staticmethod
    def from_json(text: str) -> "JobSpec":
        data = json.loads(text)
        data["images"] = tuple(data.get("images") or ())
        return JobSpec(**data)

    def payload(self) -> dict:
        """Request body for POST /v1/videos (images resolved later by the runner)."""
        body: dict = {"prompt": self.prompt, "aspect_ratio": self.aspect,
                      "duration": self.duration}
        if self.extra:
            body["extra"] = self.extra
        return body


def _fill(template: str, row: dict[str, str], line: int) -> str:
    def repl(match: re.Match[str]) -> str:
        key = match.group(1).strip().lower()
        if key not in row:
            raise FactoryError(f"Dòng {line}: prompt dùng {{{match.group(1)}}} nhưng CSV không có cột đó")
        return row[key]
    return _PLACEHOLDER.sub(repl, template).strip()


def load_jobs(csv_path: Path, default_aspect: str = "9:16", default_duration: int = 10) -> list[JobSpec]:
    if not csv_path.is_file():
        raise FactoryError(f"Không thấy file CSV: {csv_path}")
    with csv_path.open(encoding="utf-8-sig", newline="") as fh:
        sample = fh.read(4096)
        fh.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.DictReader(fh, dialect=dialect))

    specs: list[JobSpec] = []
    errors: list[str] = []
    seen: set[str] = set()
    for index, raw in enumerate(rows, start=2):  # line 1 is the header
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        if not any(row.values()):
            continue
        std = {ALIASES.get(k, k): v for k, v in row.items()}
        try:
            specs.append(_build(std, row, index, default_aspect, default_duration, seen))
        except FactoryError as exc:
            errors.append(str(exc))
    if errors:
        raise FactoryError("CSV có lỗi:\n  " + "\n  ".join(errors))
    if not specs:
        raise FactoryError(f"CSV không có dòng nào: {csv_path}")
    return specs


def _build(std: dict[str, str], row: dict[str, str], line: int,
           default_aspect: str, default_duration: int, seen: set[str]) -> JobSpec:
    if not std.get("prompt"):
        raise FactoryError(f"Dòng {line}: thiếu prompt")
    job_id = _SAFE_ID.sub("-", std.get("id") or f"row{line - 1:04d}").strip("-")
    if not job_id or job_id in seen:
        raise FactoryError(f"Dòng {line}: id '{std.get('id')}' trống hoặc bị trùng")
    seen.add(job_id)

    aspect = (std.get("aspect") or default_aspect).replace("x", ":").replace("/", ":")
    if aspect not in ASPECTS:
        raise FactoryError(f"Dòng {line}: aspect '{aspect}' không hợp lệ (chọn 9:16, 16:9, 1:1)")
    try:
        duration = int(float(std.get("duration") or default_duration))
        order = int(float(std.get("order") or 0))
    except ValueError:
        raise FactoryError(f"Dòng {line}: duration/order phải là số") from None
    if not 1 <= duration <= 10:
        raise FactoryError(f"Dòng {line}: duration {duration}s ngoài khoảng 1-10 (Muse tối đa 10s)")

    images = tuple(p.strip() for p in (std.get("images") or "").split("|") if p.strip())
    return JobSpec(
        job_id=job_id,
        prompt=_fill(std["prompt"], row, line),
        aspect=aspect,
        duration=duration,
        images=images,
        group=_SAFE_ID.sub("-", std.get("group") or "").strip("-"),
        order=order,
        extra=_fill(std.get("extra") or "", row, line),
    )
