"""Batch builder: a shared media tray (images, source videos, audio) + rows -> JobSpecs.

Muse takes up to 10 references per video (images, videos <= 120 s, audio), 40 MB each,
100 MB in total, and the prompt can point at them as [图N] / [视频N] / [音频N], numbered per
kind in upload order. In the studio people write the Vietnamese tokens [Ảnh N] / [Video N] /
[Âm thanh N]; they are translated here.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

from .config import Settings
from .errors import FactoryError
from .jobs import ASPECTS, JobSpec
from .jsonfile import read_json, write_json
from .media import _ffmpeg, require

MEDIA_DIR = "tu-lieu/kho"              # under output/ and 3 levels deep, so /files/ serves previews
MAX_REFS = 10                          # muse2api MAX_REFERENCE_IMAGES
MAX_REF_BYTES = 40 * 1024 * 1024       # per file
MAX_TOTAL_BYTES = 100 * 1024 * 1024    # per video request
MAX_REF_SECONDS = 120                  # longer source videos / audio are cut to this
MAX_UPLOAD = 4 * 1024 ** 3
MAX_ROWS = 500
KINDS = {
    **{e: "image" for e in (".jpg", ".jpeg", ".png", ".webp")},
    **{e: "video" for e in (".mp4", ".mov", ".webm", ".m4v", ".mkv", ".avi")},
    **{e: "audio" for e in (".mp3", ".wav", ".m4a", ".aac", ".ogg")},
}
TOKENS = {"image": "图", "video": "视频", "audio": "音频"}
_VI_TOKEN = re.compile(r"\[\s*(ảnh|anh|video|âm thanh|am thanh|nhạc|nhac)\s*(\d+)\s*\]", re.I)
_VI_KIND = {"ảnh": "image", "anh": "image", "video": "video", "âm thanh": "audio", "am thanh": "audio",
            "nhạc": "audio", "nhac": "audio"}
_SAFE = re.compile(r"[^0-9A-Za-zÀ-ỹ ._-]+")


def media_dir(s: Settings) -> Path:
    return s.output_dir.joinpath(*MEDIA_DIR.split("/"))


def _index_path(s: Settings) -> Path:
    return media_dir(s) / "index.json"


def list_media(s: Settings) -> dict[str, dict]:
    path = _index_path(s)
    if not path.is_file():
        return {}
    data = read_json(path)
    return data if isinstance(data, dict) else {}


def _seconds(path: Path) -> float:
    proc = subprocess.run([require("ffprobe"), "-v", "error", "-show_entries", "format=duration",
                           "-of", "default=nw=1:nk=1", str(path)],
                          capture_output=True, text=True, timeout=60)
    try:
        return float(proc.stdout.strip())
    except ValueError:
        raise FactoryError(f"Không đọc được thời lượng của {path.name}") from None


def _fit_video(src: Path, dest: Path, seconds: float) -> None:
    """Cut to 120 s and shrink to <= 1280 px so the clip fits Muse's 40 MB / 120 s limits."""
    for crf in (26, 32):
        _ffmpeg(["-i", str(src), "-t", str(min(seconds, MAX_REF_SECONDS)),
                 "-vf", "scale='if(gt(iw,ih),min(1280,iw),-2)':'if(gt(iw,ih),-2,min(1280,ih))'",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(dest)],
                max(300, seconds * 3), "thu gọn video")
        if dest.stat().st_size <= MAX_REF_BYTES:
            return
    raise FactoryError("Video quá nặng kể cả sau khi thu gọn, hãy cắt ngắn bớt")


def save_media(s: Settings, filename: str, stream, size: int) -> dict:
    """Stream one upload to the tray, dedupe by content, fit it to Muse's limits."""
    ext = Path(filename).suffix.lower()
    kind = KINDS.get(ext)
    if not kind:
        raise FactoryError("Chỉ nhận ảnh (JPG, PNG, WEBP), video (MP4, MOV, WEBM, MKV) hoặc âm thanh (MP3, WAV, M4A)")
    if not 0 < size <= MAX_UPLOAD:
        raise FactoryError("Mỗi file tối đa 4 GB")
    folder = media_dir(s)
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f"upload-{time.time_ns()}{ext}.part"
    digest = hashlib.sha256()
    left = size
    try:
        with part.open("wb") as fh:
            while left > 0 and (chunk := stream.read(min(1 << 20, left))):
                fh.write(chunk)
                digest.update(chunk)
                left -= len(chunk)
        if left:
            raise FactoryError("Tải lên bị ngắt giữa chừng")
        mid = digest.hexdigest()[:16]
        index = list_media(s)
        if mid in index and (folder / index[mid]["file"]).is_file():
            return index[mid]
        item = {"id": mid, "name": _SAFE.sub("", Path(filename).stem)[:80] or kind, "kind": kind,
                "created": time.time(), "seconds": None, "thumb": None}
        if kind == "image":
            if size > MAX_REF_BYTES:
                raise FactoryError("Ảnh tối đa 40 MB")
            dest = folder / f"{mid}{'.jpg' if ext == '.jpeg' else ext}"
            part.replace(dest)
            item["thumb"] = dest.name
        else:
            seconds = _seconds(part)
            item["seconds"] = round(min(seconds, MAX_REF_SECONDS), 1)
            if kind == "video":
                dest = folder / f"{mid}.mp4"
                if seconds > MAX_REF_SECONDS or size > MAX_REF_BYTES or ext not in (".mp4", ".mov", ".webm", ".m4v"):
                    _fit_video(part, dest, seconds)
                else:
                    dest = folder / f"{mid}{ext}"
                    part.replace(dest)
                thumb = folder / f"{mid}-thumb.jpg"
                _ffmpeg(["-ss", f"{min(1.0, seconds / 2):.2f}", "-i", str(dest), "-frames:v", "1",
                         "-vf", "scale=320:-2", "-q:v", "4", str(thumb)], 60, "ảnh bìa video")
                item["thumb"] = thumb.name
            else:
                dest = folder / f"{mid}{ext}"
                if seconds > MAX_REF_SECONDS or size > MAX_REF_BYTES:
                    dest = folder / f"{mid}.mp3"
                    _ffmpeg(["-i", str(part), "-t", str(MAX_REF_SECONDS), "-vn", "-c:a", "libmp3lame",
                             "-b:a", "128k", str(dest)], 300, "cắt âm thanh")
                else:
                    part.replace(dest)
        item["file"] = dest.name
        item["bytes"] = dest.stat().st_size
        index = list_media(s)               # re-read: another upload may have finished meanwhile
        index[mid] = item
        write_json(_index_path(s), index)
        return item
    finally:
        part.unlink(missing_ok=True)


def delete_media(s: Settings, ids: list[str]) -> int:
    """Remove files from the tray. Batches already built keep working only until re-run."""
    index = list_media(s)
    folder = media_dir(s)
    gone = 0
    for mid in ids:
        item = index.pop(str(mid), None)
        if not item:
            continue
        for name in {item.get("file"), item.get("thumb")} - {None}:
            (folder / name).unlink(missing_ok=True)
        gone += 1
    write_json(_index_path(s), index)
    return gone


def to_muse_tokens(prompt: str, image_shift: int = 0) -> str:
    """[Ảnh 2] -> [图2] (+shift when a chained frame takes [图1]), [Video 1] -> [视频1], [Âm thanh 1] -> [音频1]."""
    def repl(m: re.Match[str]) -> str:
        kind = _VI_KIND[m.group(1).lower()]
        n = int(m.group(2)) + (image_shift if kind == "image" else 0)
        return f"[{TOKENS[kind]}{n}]"
    return _VI_TOKEN.sub(repl, prompt)


def _int(value: object, low: int, high: int, default: int) -> int:
    try:
        return max(low, min(high, int(float(value))))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


# (prompt, image offset, free reference slots, audio offset) -> (paths, lines, character ids)
CastLock = Callable[[str, int, int, int], tuple[list[str], list[str], list[str]]]


def build_specs(s: Settings, rows: list, *, join: bool = False, chain: bool = False,
                lock: CastLock | None = None, cast_out: dict[str, list[str]] | None = None) -> list[JobSpec]:
    """Rows from the batch editor -> JobSpecs.

    row = {prompt, media: [ids], aspect, duration (1-10), count (1-4)}
    join: every version's rows are glued in order into one video (group ban-N).
    chain (needs join): each row starts from the last frame of the previous row.
    lock: library characters for a row (Studio: names in the prompt, else the batch cast); their
    face photos go after the row's own media and a KHOÁ NHÂN VẬT paragraph after the prompt.
    cast_out receives job_id -> character ids (for the face likeness check).
    """
    if not isinstance(rows, list) or not rows:
        raise FactoryError("Chưa có dòng nào")
    if len(rows) > MAX_ROWS:
        raise FactoryError(f"Một lô tối đa {MAX_ROWS} dòng")
    index = list_media(s)
    folder = media_dir(s)
    chain = chain and join
    errors: list[str] = []
    specs: list[JobSpec] = []
    prev: dict[int, str] = {}              # version -> previous job id (for chaining)
    for n, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            errors.append(f"Dòng {n}: không hợp lệ")
            continue
        prompt = str(row.get("prompt") or "").strip()
        ids = [str(i) for i in row.get("media") or []]
        missing = [i for i in ids if i not in index or not (folder / index[i]["file"]).is_file()]
        aspect = str(row.get("aspect") or s.default_aspect)
        if not prompt:
            errors.append(f"Dòng {n}: chưa có mô tả")
        if missing:
            errors.append(f"Dòng {n}: thiếu {len(missing)} tư liệu (đã bị xoá?)")
        if aspect not in ASPECTS:
            errors.append(f"Dòng {n}: khung hình {aspect} không hợp lệ")
        limit = MAX_REFS - (1 if chain and n > 1 else 0)
        if len(ids) > limit:
            errors.append(f"Dòng {n}: tối đa {limit} tư liệu mỗi video")
        total = sum(index[i].get("bytes") or 0 for i in ids if i in index)
        if total > MAX_TOTAL_BYTES:
            errors.append(f"Dòng {n}: tổng tư liệu {total // 2**20} MB, Muse nhận tối đa 100 MB mỗi video")
        if errors and errors[-1].startswith(f"Dòng {n}:"):
            continue
        duration = _int(row.get("duration"), 1, 10, s.default_duration)
        count = 1 if chain else _int(row.get("count"), 1, 4, 1)
        paths = tuple(str(folder / index[i]["file"]) for i in ids)
        for v in range(1, count + 1):
            job_id = f"d{n:03d}" + (f"-b{v}" if count > 1 else "")
            linked = chain and v in prev
            text = to_muse_tokens(prompt, image_shift=1 if linked else 0)
            faces: list[str] = []
            if lock is not None:
                own = sum(1 for i in ids if index[i].get("kind") == "image")
                sounds = sum(1 for i in ids if index[i].get("kind") == "audio")
                faces, lines, cids = lock(prompt, own + (1 if linked else 0), limit - len(ids), sounds)
                if lines:
                    text += "\n\n" + "\n".join(lines)
                if cast_out is not None and cids:
                    cast_out[job_id] = cids
            if linked:
                text = ("⟦[图1] là khung hình cuối của cảnh trước: bắt đầu từ đúng khung đó, "
                        "liền mạch bối cảnh, ánh sáng và nhân vật.⟧ " + text)
            specs.append(JobSpec(
                job_id=job_id, prompt=text, aspect=aspect, duration=duration, images=paths + tuple(faces),
                group=f"ban-{v}" if join else "", order=n,
                extra="" if count == 1 else f"Phiên bản {v}",
                after=prev[v] if linked else "", chain=linked))
            prev[v] = job_id
    if errors:
        raise FactoryError("Lô có lỗi:\n  " + "\n  ".join(errors[:30]))
    return specs
