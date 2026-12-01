"""Remix ("Dựng từ video có sẵn"): the user's own video stays the backbone, and illustration shots
(rendered by Muse or taken from the user's own pictures / clips) are laid over it or inserted.

  cover  = the picture is replaced for a while, the ORIGINAL sound keeps playing (classic B-roll):
           the speaker's real voice, words and pacing are never regenerated.
  insert = an extra shot is spliced in at a point; the source pauses and continues after it.

Every piece is rendered to one house format (H.264 + PCM in .mov) on a frame grid, then joined with
the concat demuxer; the sound is encoded once at the end, so there are no clicks at the joins.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from .batch import list_media, media_dir
from .client import ApiError, MuseClient
from .config import Settings
from .errors import FactoryError
from .jobs import JobSpec
from .jsonfile import read_json, write_json
from .library import new_id
from .media import _ffmpeg, concat_files, probe, require
from .samples import detect_cuts

ROOT = "dung-lai"
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".m4v", ".mkv", ".avi"}
MAX_UPLOAD = 4 * 1024 ** 3
MAX_SOURCE_SECONDS = 30 * 60
MAX_ITEMS = 60
MAX_FRAMES = 20                 # frames the planner looks at
AI_MAX = 10.0                   # Muse renders 5 or 10 s
ASSET_MAX = 20.0
MIN_SECONDS = 1.0
CLIP_HEAD = 0.12                # skip the first frames of a generated clip (often a still)
ASPECTS = ("goc", "9:16", "16:9", "1:1")
SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}
DENSITY = {"it": (0.2, "few cutaways: about 20% of the running time"),
           "vua": (0.35, "a balanced edit: about 35% of the running time"),
           "nhieu": (0.5, "a dynamic edit: about half of the running time")}
_TAG = re.compile(r"\bTL\s?(\d{1,2})\b")
_LOCK = threading.RLock()

SYSTEM = (
    "You are a senior video editor. The user has a finished recording (usually a person talking) and "
    "wants a polished final video WITHOUT reshooting: you keep the original recording and its sound, "
    "and decide where illustration shots (B-roll) go. Answer with JSON only."
)


# ---- store -----------------------------------------------------------------
def folder(s: Settings, pid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{10}", pid):
        raise LookupError(pid)
    return s.output_dir / ROOT / pid


def load(s: Settings, pid: str) -> dict:
    path = folder(s, pid) / "project.json"
    if not path.is_file():
        raise LookupError(pid)
    return read_json(path)  # type: ignore[return-value]


def save(s: Settings, data: dict) -> dict:
    with _LOCK:
        data["updated"] = time.time()
        write_json(folder(s, data["id"]) / "project.json", data)
    return data


def update(s: Settings, pid: str, **changes: object) -> dict:
    with _LOCK:
        data = load(s, pid)
        data.update(changes)
        return save(s, data)


def all_projects(s: Settings) -> list[dict]:
    items = []
    for path in (s.output_dir / ROOT).glob("*/project.json"):
        try:
            items.append(read_json(path))
        except (OSError, ValueError):
            continue
    return sorted(items, key=lambda p: -p.get("created", 0))


def delete(s: Settings, pid: str) -> None:
    shutil.rmtree(folder(s, pid), ignore_errors=True)


def batch_name(pid: str) -> str:
    return f"dl-{pid}"


# ---- source ------------------------------------------------------------------
def save_source(s: Settings, filename: str, stream, size: int) -> dict:
    """Stream the user's video to disk and create the project (analysis runs afterwards)."""
    ext = Path(filename).suffix.lower()
    if ext not in VIDEO_EXTS:
        raise FactoryError("Video gốc phải là MP4, MOV, WEBM, MKV hoặc AVI")
    if not 0 < size <= MAX_UPLOAD:
        raise FactoryError("Video gốc tối đa 4 GB")
    pid = new_id()
    base = folder(s, pid)
    base.mkdir(parents=True, exist_ok=True)
    dest = base / f"source{ext}"
    left = size
    try:
        with dest.open("wb") as fh:
            while left > 0 and (chunk := stream.read(min(1 << 20, left))):
                fh.write(chunk)
                left -= len(chunk)
        if left:
            raise FactoryError("Tải lên bị ngắt giữa chừng")
        info = probe(dest)
    except (FactoryError, ValueError, OSError) as exc:
        shutil.rmtree(base, ignore_errors=True)
        raise FactoryError(str(exc) if isinstance(exc, FactoryError) else "Không đọc được video này") from None
    if info.seconds > MAX_SOURCE_SECONDS:
        shutil.rmtree(base, ignore_errors=True)
        raise FactoryError("Video gốc tối đa 30 phút")
    name = re.sub(r"[^0-9A-Za-zÀ-ỹ ._-]+", "", Path(filename).stem)[:80] or "Video gốc"
    return save(s, {
        "id": pid, "created": time.time(), "title": name, "status": "analysing", "step": "Đang đọc video",
        "error": None, "note": None,
        "source": {"file": dest.name, "seconds": round(info.seconds, 3), "width": info.width,
                   "height": info.height, "fps": info.fps or 30.0, "has_audio": info.has_audio},
        "aspect": "goc", "density": "vua", "script": "", "refs": [], "items": [],
        "frames": [], "cuts": [], "pauses": [], "final": None})


def detect_pauses(video: Path, noise: str = "-32dB", least: float = 0.35) -> list[tuple[float, float]]:
    """Silences in the sound track = natural places to start or end a cutaway."""
    proc = subprocess.run(
        [require("ffmpeg"), "-hide_banner", "-i", str(video), "-vn", "-af",
         f"silencedetect=noise={noise}:d={least}", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    starts = [float(x) for x in re.findall(r"silence_start: (-?[0-9.]+)", proc.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([0-9.]+)", proc.stderr)]
    return [(round(max(0.0, a), 2), round(b, 2)) for a, b in zip(starts, ends) if b > a]


def analyse(s: Settings, pid: str) -> dict:
    """Preview copy, frames for the planner + film strip, shot changes and pauses."""
    p = load(s, pid)
    base = folder(s, pid)
    src = base / p["source"]["file"]
    seconds = p["source"]["seconds"]
    try:
        update(s, pid, step="Tạo bản xem trước")
        _ffmpeg(["-i", str(src), "-vf", "scale='min(960,iw)':-2", "-c:v", "libx264", "-preset", "veryfast",
                 "-crf", "26", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
                 str(base / "preview.mp4")], max(600, seconds * 4), "bản xem trước")
        update(s, pid, step="Trích khung hình")
        step = max(1.0, seconds / MAX_FRAMES)
        frames_dir = base / "frames"
        shutil.rmtree(frames_dir, ignore_errors=True)
        frames_dir.mkdir()
        _ffmpeg(["-i", str(src), "-vf", f"fps=1/{step:.3f},scale=384:-2", "-q:v", "5",
                 str(frames_dir / "f-%03d.jpg")], max(600, seconds * 3), "khung hình")
        frames = [{"t": round(min(seconds, i * step), 2), "file": f"frames/{f.name}"}
                  for i, f in enumerate(sorted(frames_dir.glob("f-*.jpg"))[:MAX_FRAMES + 2])]
        update(s, pid, step="Tìm chỗ ngắt cảnh và quãng nghỉ")
        cuts = [round(c, 2) for c in detect_cuts(src)][:400]
        pauses = detect_pauses(src)[:600] if p["source"]["has_audio"] else []
    except (FactoryError, OSError, subprocess.TimeoutExpired) as exc:
        update(s, pid, status="failed", step="", error=str(exc)[:300])
        raise FactoryError(str(exc)) from None
    return update(s, pid, status="ready", step="", frames=frames, cuts=cuts, pauses=pauses)


# ---- brief + items -----------------------------------------------------------
def clean_refs(s: Settings, refs: object) -> list[dict]:
    """The user's own material (pictures, clips): tags TL1, TL2... stay stable across edits."""
    media = list_media(s)
    raw = [r for r in refs or [] if isinstance(r, dict) and str(r.get("id") or "") in media]  # type: ignore[union-attr]
    used = {int(m.group(1)) for r in raw if (m := _TAG.fullmatch(str(r.get("tag") or "")))}
    out: list[dict] = []
    seen: set[str] = set()
    for r in raw[:20]:
        mid = str(r["id"])
        if mid in seen or media[mid].get("kind") not in ("image", "video"):
            continue
        seen.add(mid)
        tag = str(r.get("tag") or "")
        if not _TAG.fullmatch(tag) or tag in {o["tag"] for o in out}:
            n = 1
            while n in used:
                n += 1
            used.add(n)
            tag = f"TL{n}"
        out.append({"tag": tag, "id": mid, "kind": media[mid]["kind"],
                    "name": str(r.get("name") or media[mid].get("name") or "").strip()[:60],
                    "seconds": media[mid].get("seconds")})
    return out


def clean_brief(s: Settings, body: dict) -> dict:
    out: dict = {}
    if "script" in body:
        out["script"] = str(body.get("script") or "").strip()[:8000]
    if "aspect" in body:
        out["aspect"] = str(body["aspect"]) if str(body["aspect"]) in ASPECTS else "goc"
    if "density" in body:
        out["density"] = str(body["density"]) if str(body["density"]) in DENSITY else "vua"
    if "refs" in body:
        out["refs"] = clean_refs(s, body.get("refs"))
    if "title" in body and str(body["title"]).strip():
        out["title"] = str(body["title"]).strip()[:80]
        out["title_set"] = True
    return out


def _grid(p: dict) -> float:
    return 1.0 / out_fps(p)


def _snap(value: float, grid: float) -> float:
    return round(round(value / grid) * grid, 4)


def _num(value: object, default: float) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def clean_items(p: dict, items: object) -> list[dict]:
    """Validate the edit list: times on the frame grid, inside the source, covers never overlap."""
    if not isinstance(items, list):
        raise FactoryError("Danh sách cảnh không hợp lệ")
    total = p["source"]["seconds"]
    grid = _grid(p)
    refs = {r["tag"]: r for r in p.get("refs") or []}
    old = {i["key"] for i in p.get("items") or []}
    out: list[dict] = []
    for raw in items[:MAX_ITEMS]:
        if not isinstance(raw, dict):
            continue
        kind = "asset" if raw.get("kind") == "asset" else "ai"
        mode = "insert" if raw.get("mode") == "insert" else "cover"
        asset = str(raw.get("asset") or "").replace(" ", "")
        prompt = str(raw.get("prompt") or "").strip()[:1500]
        if kind == "asset" and asset not in refs:
            if not prompt:
                continue
            kind = "ai"                                   # its material was removed: Muse draws it instead
        if kind == "ai" and not prompt:
            continue
        limit = ASSET_MAX if kind == "asset" else AI_MAX
        seconds = max(MIN_SECONDS, min(limit, _num(raw.get("seconds"), 4.0)))
        at = max(0.0, min(total, _num(raw.get("at"), 0.0)))
        if mode == "cover":
            at = min(at, max(0.0, total - MIN_SECONDS))
            seconds = min(seconds, total - at)
        key = str(raw.get("key") or "")
        if key not in old or key in {o["key"] for o in out}:
            key = f"c{secrets.token_hex(3)}"
        tags = [str(t).replace(" ", "") for t in raw.get("refs") or []]
        tags += [f"TL{n}" for n in _TAG.findall(prompt)]
        out.append({"key": key, "kind": kind, "mode": mode, "at": _snap(at, grid), "seconds": _snap(seconds, grid),
                    "title": str(raw.get("title") or "").strip()[:60], "prompt": prompt,
                    "asset": asset if kind == "asset" else "",
                    "refs": [t for t in dict.fromkeys(tags) if t in refs][:6] if kind == "ai" else []})
    out.sort(key=lambda i: (i["at"], i["mode"] == "cover"))
    end = 0.0
    kept: list[dict] = []
    for item in out:                                      # covers may not overlap: push or shorten
        if item["mode"] == "cover":
            if item["at"] < end:
                shift = end - item["at"]
                item["at"], item["seconds"] = _snap(end, grid), _snap(item["seconds"] - shift, grid)
            if item["seconds"] < MIN_SECONDS - 1e-6 or item["at"] + item["seconds"] > total + grid:
                continue
            end = item["at"] + item["seconds"]
        kept.append(item)
    for n, item in enumerate(kept, start=1):
        item["title"] = item["title"] or f"Cảnh chèn {n}"
    return kept


# ---- planning ------------------------------------------------------------------
def _clock(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


def speech_spans(p: dict) -> list[tuple[float, float]]:
    total = p["source"]["seconds"]
    spans, t = [], 0.0
    for a, b in p.get("pauses") or []:
        if a - t > 0.3:
            spans.append((round(t, 2), round(a, 2)))
        t = max(t, b)
    if total - t > 0.3:
        spans.append((round(t, 2), round(total, 2)))
    return spans


def plan_request(p: dict, shown: list[float]) -> str:
    src = p["source"]
    share, mood = DENSITY[p.get("density") or "vua"]
    lines = [
        f"Source video: {src['seconds']:.1f} s, {src['width']}x{src['height']}"
        + ("" if src["has_audio"] else ", no sound") + ".",
        "Frames attached, in order, taken at seconds: " + (", ".join(f"{t:.0f}" for t in shown) or "(none)") + ".",
    ]
    spans = speech_spans(p)
    if spans:
        lines.append("Sound is present (speech or music) in these spans, pauses lie between them: "
                     + "; ".join(f"{a:.1f}-{b:.1f}" for a, b in spans[:80]) + ".")
    if p.get("cuts"):
        lines.append("Shot changes already in the source at: " + ", ".join(f"{c:.1f}" for c in p["cuts"][:60]) + ".")
    lines.append("What the user wants / script of what is said (map it onto the spans in order to estimate "
                 "WHEN each idea is spoken):\n" + (p.get("script") or "(not given: infer the topic from the frames)"))
    if p.get("refs"):
        lines.append("The user's own material:")
        for r in p["refs"]:
            what = "picture" if r["kind"] == "image" else f"video clip, {r.get('seconds') or '?'} s"
            lines.append(f"- {r['tag']}: {what}" + (f", {r['name']}" if r["name"] else ""))
    lines.append(
        f"Plan {mood}. Rules:\n"
        "- mode \"cover\": the picture is replaced from `at` for `seconds` while the ORIGINAL sound continues. "
        "This is the default. Start and end covers at pauses or sentence ends when possible; 2.5-6 s each; "
        "never overlapping; leave at least 2 s of the original picture between two covers.\n"
        "- Keep the original picture for the first 2-3 s (the viewer must see who speaks) and for the closing line.\n"
        "- mode \"insert\": an extra shot spliced in at `at` (source pauses). Only for an intro, an outro or a scene "
        "the script explicitly asks to add.\n"
        "- kind \"asset\": use the user's material (set \"asset\": \"TL1\") wherever it fits what is being said; "
        "prefer it over generating. A video asset is cut to `seconds`; a picture gets a slow camera move.\n"
        "- kind \"ai\": a generated illustration shot, 2.5-10 s. Write `prompt` in Vietnamese: ONE continuous, "
        "concrete, silent shot that illustrates exactly what is being said at that moment (subject, action, "
        "setting, camera move, light), matching the look and colour of the source frames. No dialogue, no "
        "on-screen text. Do not show the speaker's face unless a reference of them is listed in `refs`. "
        "List in `refs` the TL tags whose look must be kept (product, person, place).\n"
        f"- Covers together take roughly {int(share * 100)}% of the video. Every shot must add information, "
        "not decoration.\n"
        'Return JSON: {"title": "short Vietnamese title", "items": [{"at": 12.4, "seconds": 4, "mode": "cover", '
        '"kind": "ai", "asset": "", "refs": [], "title": "3-6 words", "prompt": "..."}]}')
    return "\n".join(lines)


def _json_block(text: str) -> object:
    text = re.sub(r"^```\w*\s*|\s*```$", "", text.strip())
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        raise ValueError("no json")
    return json.JSONDecoder().raw_decode(text[start:])[0]


def parse_plan(text: str, p: dict) -> tuple[list[dict], str]:
    data = _json_block(text)
    items = data.get("items") if isinstance(data, dict) else data
    out = clean_items({**p, "items": []}, items if isinstance(items, list) else [])
    if not out:
        raise ValueError("empty plan")
    return out, (str(data.get("title") or "").strip()[:80] if isinstance(data, dict) else "")


def fallback_plan(p: dict) -> list[dict]:
    """No usable answer from the writer: evenly spread cutaways that start at pauses."""
    total = p["source"]["seconds"]
    share, _ = DENSITY[p.get("density") or "vua"]
    length = 4.0
    count = max(1, min(MAX_ITEMS, int(total * share / length)))
    gap = (total - 3.0) / (count + 0.5)
    pauses = [b for _, b in p.get("pauses") or []]
    script = re.split(r"(?<=[.!?…])\s+|\n+", p.get("script") or "")
    script = [x.strip() for x in script if x.strip()]
    assets = [r["tag"] for r in p.get("refs") or []]
    items = []
    for n in range(count):
        at = 3.0 + n * gap
        near = [x for x in pauses if abs(x - at) <= gap / 3]
        at = min(near, key=lambda x: abs(x - at)) if near else at
        if at + length > total - 1.0:
            break
        idea = script[min(len(script) - 1, int(at / total * len(script)))] if script else ""
        if assets and n < len(assets):
            items.append({"at": at, "seconds": length, "mode": "cover", "kind": "asset", "asset": assets[n]})
        else:
            items.append({"at": at, "seconds": length, "mode": "cover", "kind": "ai",
                          "prompt": f"Cảnh minh hoạ không lời: {idea or 'nội dung đang được nhắc tới'}. "
                                    "Một cú máy liền mạch, ánh sáng tự nhiên, chuyển động chậm."})
    return clean_items({**p, "items": []}, items)


def plan(s: Settings, client: MuseClient, p: dict) -> tuple[list[dict], str]:
    """The writer looks at frames of the source (with their times) and lays out the cutaways."""
    base = folder(s, p["id"])
    images: list[tuple[str, bytes]] = []
    shown: list[float] = []
    for f in (p.get("frames") or [])[:MAX_FRAMES]:
        path = base / f["file"]
        if path.is_file():
            images.append(("image/jpeg", path.read_bytes()))
            shown.append(f["t"])
    try:
        return parse_plan(client.chat(plan_request(p, shown), SYSTEM, images=images or None), p)
    except (ApiError, FactoryError, ValueError, json.JSONDecodeError):
        if not images:
            raise
    return parse_plan(client.chat(plan_request(p, []), SYSTEM), p)   # a writer that cannot take pictures


# ---- geometry ------------------------------------------------------------------
def out_size(p: dict) -> tuple[int, int]:
    aspect = p.get("aspect") or "goc"
    if aspect in SIZES:
        return SIZES[aspect]
    w, h = p["source"]["width"], p["source"]["height"]
    k = min(1.0, 1920 / max(w, h))
    return max(2, int(w * k) // 2 * 2), max(2, int(h * k) // 2 * 2)


def out_fps(p: dict) -> int:
    fps = round(p["source"].get("fps") or 30)
    return fps if fps in (24, 25, 30) else 30


def muse_aspect(p: dict) -> str:
    w, h = out_size(p)
    return "9:16" if w / h < 0.8 else "16:9" if w / h > 1.25 else "1:1"


# ---- Muse jobs -----------------------------------------------------------------
def _ref_path(s: Settings, ref: dict) -> Path | None:
    item = list_media(s).get(ref["id"])
    path = media_dir(s) / item["file"] if item else None
    return path if path and path.is_file() else None


def item_prompt(s: Settings, p: dict, item: dict) -> tuple[str, list[str]]:
    """Prompt for a generated cutaway: TL tags -> [图N] / [视频N] tokens, files in token order."""
    by_tag = {r["tag"]: r for r in p.get("refs") or []}
    files: list[str] = []
    tokens: dict[str, str] = {}
    locks: list[str] = []
    counts = {"image": 0, "video": 0}
    ordered = sorted((t for t in item.get("refs") or [] if t in by_tag), key=lambda t: by_tag[t]["kind"] != "image")
    for tag in ordered:
        ref = by_tag[tag]
        path = _ref_path(s, ref)
        if not path:
            continue
        counts[ref["kind"]] += 1
        tok = f"[{'图' if ref['kind'] == 'image' else '视频'}{counts[ref['kind']]}]"
        files.append(str(path))
        tokens[tag] = f"{ref['name'] or 'tư liệu'} {tok}"
        locks.append(f"giữ đúng hình dáng, màu sắc và chi tiết của {ref['name'] or 'tư liệu'} như {tok}")
    body = _TAG.sub(lambda m: tokens.get(f"TL{m.group(1)}", by_tag.get(f"TL{m.group(1)}", {}).get("name") or ""),
                    item["prompt"]).strip().rstrip(".")
    parts = [body + "."]
    if locks:
        parts.append("Tham chiếu: " + "; ".join(locks) + ".")
    parts.append("Đây là cảnh minh hoạ chèn vào một video có sẵn: một cú máy liền mạch, chuyển động mượt và chậm, "
                 "không cắt cảnh, không lời thoại, không ai nói vào ống kính, không chữ, phụ đề hay logo; "
                 "ánh sáng và màu sắc tự nhiên, giải phẫu tay và khuôn mặt chính xác.")
    return " ".join(parts), files


def video_specs(s: Settings, p: dict) -> list[JobSpec]:
    specs = []
    for n, item in enumerate(p.get("items") or [], start=1):
        if item["kind"] != "ai":
            continue
        prompt, files = item_prompt(s, p, item)
        specs.append(JobSpec(job_id=item["key"], prompt=prompt, aspect=muse_aspect(p),
                             duration=5 if item["seconds"] <= 5 else 10, images=tuple(files), order=n))
    return specs


# ---- assembling ----------------------------------------------------------------
def timeline(p: dict, ready: set[str]) -> list[dict]:
    """Source pieces and cutaways in playing order. Items whose clip is not available are skipped,
    so the original picture simply stays there."""
    total = p["source"]["seconds"]
    refs = {r["tag"] for r in p.get("refs") or []}
    pieces: list[dict] = []
    t = 0.0
    for item in p.get("items") or []:
        usable = item["key"] in ready if item["kind"] == "ai" else item.get("asset") in refs
        if not usable or item["at"] < t - 1e-6:
            continue
        if item["at"] - t > 0.02:
            pieces.append({"type": "source", "start": t, "seconds": round(item["at"] - t, 4)})
        pieces.append({"type": item["mode"], "start": item["at"], "seconds": item["seconds"], "key": item["key"]})
        t = item["at"] + (item["seconds"] if item["mode"] == "cover" else 0.0)
    if total - t > 0.02:
        pieces.append({"type": "source", "start": t, "seconds": round(total - t, 4)})
    return pieces


def _dims(path: Path) -> tuple[int, int]:
    """Displayed width x height of a picture or video (rotation applied)."""
    proc = subprocess.run([require("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=width,height:stream_side_data=rotation", "-of", "json", str(path)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    try:
        stream = json.loads(proc.stdout)["streams"][0]
        w, h = int(stream["width"]), int(stream["height"])
        turn = abs(int(float((stream.get("side_data_list") or [{}])[0].get("rotation") or 0)))
    except (ValueError, KeyError, IndexError, TypeError):
        return 16, 9
    return (h, w) if turn in (90, 270) else (w, h)


def _piece(dest: Path, seconds: float, size: tuple[int, int], fps: int, *,
           visual: Path, visual_start: float = 0.0, still: bool = False,
           sound: Path | None = None, sound_start: float = 0.0, fade: bool = False) -> Path:
    """One piece in the house format, exactly `seconds` long in picture and sound."""
    w, h = size
    args: list[str] = []
    sw, sh = _dims(visual)
    fits = 0.8 <= (sw / sh) / (w / h) <= 1.25
    if still:
        args += ["-loop", "1", "-framerate", str(fps), "-t", f"{seconds + 1:.3f}", "-i", str(visual)]
    else:
        args += ["-ss", f"{visual_start:.3f}", "-i", str(visual)]
    if not fits:   # a very different shape: show all of it over a blurred copy instead of cropping faces off
        vf = (f"split[bg][fg];[bg]scale={w // 4}:{h // 4}:force_original_aspect_ratio=increase,"
              f"crop={w // 4}:{h // 4},boxblur=6:2,scale={w}:{h},eq=brightness=-0.12[bg2];"
              f"[fg]scale={w}:{h}:force_original_aspect_ratio=decrease[fg2];[bg2][fg2]overlay=(W-w)/2:(H-h)/2")
    elif still:    # a picture: slow sideways drift (rendered at 2x so the move stays smooth)
        vf = (f"scale={int(w * 2.2) // 2 * 2}:{int(h * 2.2) // 2 * 2}:force_original_aspect_ratio=increase,"
              f"crop={w * 2}:{h * 2}:x='(iw-ow)*t/{seconds + 1:.3f}':y='(ih-oh)/2',scale={w}:{h}")
    else:
        vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    vf += f",setsar=1,fps={fps},format=yuv420p,tpad=stop_mode=clone:stop_duration={seconds + 1:.3f}"
    if sound is not None:
        args += ["-ss", f"{sound_start:.3f}", "-t", f"{seconds:.3f}", "-i", str(sound)]
    else:
        args += ["-f", "lavfi", "-t", f"{seconds:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
    af = "aresample=48000,aformat=channel_layouts=stereo"
    if fade:
        af += f",afade=t=in:d=0.05,afade=t=out:st={max(0.0, seconds - 0.08):.3f}:d=0.08"
    af += ",apad"
    tmp = dest.with_name(dest.stem + ".tmp.mov")
    try:
        _ffmpeg([*args, "-map", "0:v:0", "-map", "1:a:0", "-vf", vf, "-af", af, "-t", f"{seconds:.3f}",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", str(fps),
                 "-video_track_timescale", "90000", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", str(tmp)],
                max(300, seconds * 20), "dựng đoạn")
    except FactoryError:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(dest)
    return dest


def _stamp(path: Path) -> str:
    st = path.stat()
    return f"{path.name}:{st.st_size}:{int(st.st_mtime)}"


def assemble(s: Settings, pid: str, clips: dict[str, Path],
             progress: Callable[[str], object] = lambda _m: None) -> dict:
    """Render every piece (cached by content) and join them into final.mp4."""
    p = load(s, pid)
    base = folder(s, pid)
    src = base / p["source"]["file"]
    size, fps = out_size(p), out_fps(p)
    sound = src if p["source"]["has_audio"] else None
    refs = {r["tag"]: r for r in p.get("refs") or []}
    items = {i["key"]: i for i in p.get("items") or []}
    pieces = timeline(p, {k for k, path in clips.items() if path.is_file()})
    cache = base / "pieces"
    cache.mkdir(exist_ok=True)
    files: list[Path] = []
    used = 0
    for n, piece in enumerate(pieces, start=1):
        progress(f"Ghép đoạn {n}/{len(pieces)}")
        seconds, start = piece["seconds"], piece["start"]
        kw: dict = {}
        if piece["type"] == "source":
            kw = {"visual": src, "visual_start": start, "sound": sound, "sound_start": start}
        else:
            item = items[piece["key"]]
            if item["kind"] == "ai":
                visual, still, head = clips[item["key"]], False, CLIP_HEAD
            else:
                ref = refs[item["asset"]]
                path = _ref_path(s, ref)
                if path is None:
                    continue
                visual, still, head = path, ref["kind"] == "image", 0.0
            kw = {"visual": visual, "visual_start": head, "still": still}
            if piece["type"] == "cover":
                kw.update(sound=sound, sound_start=start)
            elif not still and probe(visual).has_audio and item["kind"] == "asset":
                kw.update(sound=visual, sound_start=head, fade=True)   # an inserted clip brings its own sound
            used += 1
        sig = hashlib.sha1(json.dumps(["v2", piece["type"], seconds, start, size, fps, _stamp(kw["visual"]),
                                       kw.get("still", False), str(kw.get("sound")), kw.get("sound_start", 0)],
                                      default=str).encode()).hexdigest()[:16]
        dest = cache / f"{sig}.mov"
        files.append(dest if dest.is_file() else _piece(dest, seconds, size, fps, **kw))
    if not files:
        raise FactoryError("Không có đoạn nào để ghép")
    progress("Nối và cân âm lượng")
    final = base / f"final-{int(time.time())}.mp4"
    concat_files(files, final, loudnorm=bool(sound))
    for stale in set(cache.glob("*.mov")) - set(files):
        stale.unlink(missing_ok=True)
    old = p.get("final")
    if old and old != final.name:
        (base / old).unlink(missing_ok=True)
    skipped = len([i for i in p.get("items") or []]) - used
    return update(s, pid, status="done", step="", final=final.name, error=None,
                  note=f"{skipped} cảnh chèn chưa dựng được nên giữ hình gốc ở đó." if skipped else None)
