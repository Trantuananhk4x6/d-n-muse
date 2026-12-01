"""Sample library ("kho mẫu"): folders of reference videos that the studio learns from.

Each uploaded video is analysed once (duration, shot cuts, pacing), cut into <=10 s
segments at shot boundaries, and can then be
  * recreated segment by segment as a real video ("video thô -> video thật"), with your
    characters' faces swapped in, then joined back into one video, or
  * used as a style reference for films (a segment is attached as [视频1]).
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import kinds
from .errors import FactoryError
from .jsonfile import read_json, write_json
from .jobs import JobSpec
from .media import probe, require

SEGMENT_MAX = 10.0
SEGMENT_MIN = 4.0       # never cut a segment shorter than this when snapping to a shot change
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".m4v", ".mkv"}
_SAFE = re.compile(r"[^0-9A-Za-zÀ-ỹ ._-]+")


def _id() -> str:
    return time.strftime("%m%d") + secrets.token_hex(3)


def aspect_of(width: int, height: int) -> str:
    if not width or not height:
        return "9:16"
    ratio = width / height
    return "9:16" if ratio < 0.8 else "16:9" if ratio > 1.25 else "1:1"


def plan_segments(duration: float, cuts: list[float]) -> list[tuple[float, float]]:
    """Split [0, duration] into pieces of at most 10 s, preferring to end each piece on a
    shot change so a segment rarely starts mid-shot."""
    bounds = [0.0]
    while duration - bounds[-1] > SEGMENT_MAX:
        start = bounds[-1]
        limit = start + SEGMENT_MAX
        inside = [c for c in cuts if start + SEGMENT_MIN <= c <= limit]
        bounds.append(max(inside) if inside else limit)
    bounds.append(duration)
    segs = [(round(a, 3), round(b, 3)) for a, b in zip(bounds, bounds[1:]) if b - a > 0.05]
    if len(segs) > 1 and segs[-1][1] - segs[-1][0] < 1.0:  # a sliver at the end: fold it in
        last = segs.pop()
        if last[1] - segs[-1][0] <= SEGMENT_MAX + 0.5:
            segs[-1] = (segs[-1][0], last[1])
        else:
            segs.append(last)
    return segs


def detect_cuts(video: Path, threshold: float = 0.3) -> list[float]:
    proc = subprocess.run(
        [require("ffmpeg"), "-hide_banner", "-i", str(video), "-filter:v",
         f"select='gt(scene,{threshold})',showinfo", "-an", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    return [float(t) for t in re.findall(r"pts_time:([0-9.]+)", proc.stderr)]


def _run(args: list[str], timeout: float = 900) -> None:
    proc = subprocess.run([require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)
    if proc.returncode != 0:
        raise FactoryError(f"ffmpeg lỗi: {proc.stderr.strip()[-400:]}")


class SampleLibrary:
    def __init__(self, root: Path):
        self.root = root / "mau"
        self.lock = threading.RLock()

    # ---- json helpers
    def _read(self, path: Path) -> dict:
        try:
            return read_json(path)  # type: ignore[return-value]
        except FileNotFoundError:
            raise LookupError(path.parent.name) from None

    def _write(self, path: Path, data: dict) -> dict:
        with self.lock:
            write_json(path, data)
        return data

    # ---- folders
    def folder_dir(self, fid: str) -> Path:
        if not re.fullmatch(r"[0-9a-z]+", fid):
            raise LookupError(fid)
        return self.root / fid

    def folders(self) -> list[dict]:
        out = []
        for path in sorted(self.root.glob("*/folder.json")):
            try:
                out.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return sorted(out, key=lambda f: -f.get("created", 0))

    def folder(self, fid: str) -> dict:
        return self._read(self.folder_dir(fid) / "folder.json")

    def new_folder(self, name: str, notes: str = "") -> dict:
        name = name.strip()
        if not name:
            raise FactoryError("Bộ mẫu cần có tên")
        fid = _id()
        return self._write(self.folder_dir(fid) / "folder.json",
                           {"id": fid, "name": name[:60], "notes": notes.strip()[:1500],
                            "created": time.time()})

    def update_folder(self, fid: str, **changes: object) -> dict:
        with self.lock:
            data = self.folder(fid)
            data.update({k: v for k, v in changes.items() if v is not None})
            return self._write(self.folder_dir(fid) / "folder.json", data)

    def delete_folder(self, fid: str) -> None:
        self.folder(fid)
        shutil.rmtree(self.folder_dir(fid), ignore_errors=True)

    # ---- samples
    def sample_dir(self, fid: str, sid: str) -> Path:
        if not re.fullmatch(r"[0-9a-z]+", sid):
            raise LookupError(sid)
        return self.folder_dir(fid) / sid

    def samples(self, fid: str) -> list[dict]:
        out = []
        for path in sorted(self.folder_dir(fid).glob("*/sample.json")):
            try:
                out.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return sorted(out, key=lambda s: -s.get("created", 0))

    def sample(self, fid: str, sid: str) -> dict:
        return self._read(self.sample_dir(fid, sid) / "sample.json")

    def update_sample(self, fid: str, sid: str, **changes: object) -> dict:
        with self.lock:
            data = self.sample(fid, sid)
            data.update(changes)
            return self._write(self.sample_dir(fid, sid) / "sample.json", data)

    def delete_sample(self, fid: str, sid: str) -> None:
        self.sample(fid, sid)
        shutil.rmtree(self.sample_dir(fid, sid), ignore_errors=True)

    def add_sample(self, fid: str, filename: str, stream, size: int) -> dict:
        """Store an uploaded video (streamed, any size) and register it for analysis."""
        self.folder(fid)
        ext = Path(filename).suffix.lower()
        if ext not in VIDEO_EXTS:
            raise FactoryError("Chỉ nhận video MP4, MOV, WEBM, M4V, MKV")
        if size <= 0 or size > 2 * 1024 ** 3:
            raise FactoryError("Video phải nhỏ hơn 2 GB")
        sid = _id()
        folder = self.sample_dir(fid, sid)
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"source{ext}"
        left = size
        with dest.open("wb") as fh:
            while left > 0:
                chunk = stream.read(min(1 << 20, left))
                if not chunk:
                    break
                fh.write(chunk)
                left -= len(chunk)
        if left:
            shutil.rmtree(folder, ignore_errors=True)
            raise FactoryError("Tải lên bị ngắt giữa chừng")
        name = _SAFE.sub("", Path(filename).stem)[:80] or "video"
        return self._write(folder / "sample.json", {
            "id": sid, "folder": fid, "name": name, "file": dest.name, "status": "analyzing",
            "error": None, "created": time.time(), "segments": [], "remakes": []})

    def analyse(self, fid: str, sid: str) -> dict:
        """Probe, find shot cuts, cut <=10 s segments, make thumbnail + contact sheet."""
        folder = self.sample_dir(fid, sid)
        data = self.sample(fid, sid)
        src = folder / data["file"]
        try:
            info = probe(src)
            if info.seconds < 1:
                raise FactoryError("Video quá ngắn")
            cuts = detect_cuts(src)
            segs = plan_segments(info.seconds, cuts)
            seg_dir = folder / "segments"
            if seg_dir.exists():
                shutil.rmtree(seg_dir)
            seg_dir.mkdir()
            segments = []
            for i, (start, end) in enumerate(segs, start=1):
                out = seg_dir / f"seg{i:03d}.mp4"
                _run(["-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(src),
                      "-vf", "scale='min(720,iw)':-2", "-c:v", "libx264", "-preset", "veryfast",
                      "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)])
                segments.append({"file": f"segments/{out.name}", "start": start, "end": end})
            mid = min(info.seconds / 2, 3.0)
            _run(["-ss", f"{mid:.2f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=360:-2",
                  "-q:v", "3", str(folder / "thumb.jpg")])
            step = max(1.0, info.seconds / 12)
            _run(["-i", str(src), "-vf", f"fps=1/{step:.3f},scale=160:-2,tile=6x2", "-frames:v", "1",
                  "-q:v", "4", str(folder / "sheet.jpg")])
            shots = len(cuts) + 1
            return self.update_sample(fid, sid, status="ready", error=None,
                                      duration=round(info.seconds, 2), width=info.width,
                                      height=info.height, has_audio=info.has_audio,
                                      aspect=aspect_of(info.width, info.height), cuts=cuts,
                                      shots=shots, avg_shot=round(info.seconds / shots, 1),
                                      segments=segments)
        except (FactoryError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            self.update_sample(fid, sid, status="failed", error=str(exc)[:300])
            raise FactoryError(f"Không phân tích được video: {exc}") from None

    def style_text(self, fid: str) -> str:
        """Notes + measured pacing for prompts: the 'learned' style of a folder."""
        folder = self.folder(fid)
        ready = [s for s in self.samples(fid) if s.get("status") == "ready"]
        parts = []
        if folder.get("notes"):
            note = folder["notes"].strip()
            parts.append(note if note[-1:] in ".!?…" else note + ".")
        if ready:
            avg = sum(s["avg_shot"] for s in ready) / len(ready)
            pace = "cắt cảnh nhanh" if avg < 3 else "nhịp vừa" if avg < 7 else "cảnh dài, nhịp chậm"
            parts.append(f"Nhịp dựng như video mẫu: trung bình {avg:.1f} giây mỗi cú máy ({pace}).")
        return " ".join(parts)

    def follow_segments(self, fid: str) -> list[tuple[str, float]]:
        """Every analysed shot of a folder in upload order, with its length: the shot list a
        film follows one scene per shot ("Làm theo từng cảnh mẫu")."""
        out = []
        for s in sorted(self.samples(fid), key=lambda x: x.get("created", 0)):
            if s.get("status") == "ready":
                folder = self.sample_dir(fid, s["id"])
                out += [(str(folder / seg["file"]), float(seg["end"]) - float(seg["start"]))
                        for seg in s["segments"] if (folder / seg["file"]).is_file()]
        return out

    def style_segments(self, fid: str) -> list[str]:
        out = []
        for s in self.samples(fid):
            if s.get("status") == "ready":
                folder = self.sample_dir(fid, s["id"])
                out += [str(folder / seg["file"]) for seg in s["segments"]]
        return out


# ---- recreate a sample segment by segment ---------------------------------------
NO_COPY = ("Không chèn chữ, phụ đề hay logo; không sao chép chữ, logo hay hình mờ của video mẫu.")


def remake_specs(lib: SampleLibrary, fid: str, sid: str, faces: list[tuple[str, ...]],
                 instruction: str, keep_dialogue: bool, chain: bool) -> list[JobSpec]:
    """One JobSpec per segment. faces: (name, description, face image path[, kind])."""
    sample = lib.sample(fid, sid)
    if sample.get("status") != "ready" or not sample.get("segments"):
        raise FactoryError("Video mẫu chưa phân tích xong")
    folder = lib.sample_dir(fid, sid)
    total = len(sample["segments"])
    specs: list[JobSpec] = []
    prev = ""
    for i, seg in enumerate(sample["segments"], start=1):
        job_id = f"d{i:03d}"
        linked = chain and bool(prev)
        lines = [f"Tái tạo đoạn {i}/{total} của video mẫu [视频1] thành cảnh quay thật, sắc nét, "
                 f"chân thực như quay bằng máy quay điện ảnh."]
        if linked:
            lines.append("⟦[图1] là khung hình cuối của đoạn trước: nối tiếp liền mạch từ đúng khung đó.⟧")
        lines.append("GIỮ NGUYÊN như [视频1]: bố cục, góc máy, chuyển động máy, nhịp, hành động, "
                     "thời lượng, ánh sáng và màu.")
        if instruction.strip():
            lines.append(f"THAY ĐỔI: {instruction.strip()}")
        images = []
        first = 2 if linked else 1
        for name, desc, path, *rest in faces[:3]:
            images.append(path)
            kind = kinds.guess(name, desc, rest[0] if rest else "")
            if kind != kinds.HUMAN:
                tok = f"[图{first + len(images) - 1}]"
                lines.append(kinds.lock_line(kind, name, tok, desc, kinds.scope_line(kind, tok)))
                continue
            look = f" ({desc})" if desc else ""
            lines.append(f"KHOÁ NHÂN VẬT {name}{look}: giống hệt chủ thể trong [图{first + len(images) - 1}] "
                         f"(cùng loài, gương mặt, màu sắc; con vật hay đồ vật thì giữ nguyên, không biến thành "
                         f"người); không đổi mặt, kiểu tóc, tuổi.")
        lines.append("THOẠI: giữ nguyên lời thoại, giọng và khẩu hình như [视频1]." if keep_dialogue
                     else "THOẠI: không lặp lại lời thoại của video mẫu.")
        lines.append(NO_COPY)
        seconds = max(1, min(10, round(seg["end"] - seg["start"])))
        specs.append(JobSpec(job_id=job_id, prompt=" ".join(lines), aspect=sample["aspect"],
                             duration=seconds, images=tuple(images) + (str(folder / seg["file"]),),
                             group="ban-moi", order=i, after=prev if linked else "", chain=linked))
        prev = job_id
    return specs
