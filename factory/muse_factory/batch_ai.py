"""Batch writer: document items -> video prompts, and "make these prompts great" rewrites.

Text goes through client.chat, so Claude writes when its key is saved and Muse otherwise.
Nothing is lost when the writer fails or skips an item: that item keeps a plain prompt
built from its own text, so a document always yields at least one video per item.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .batch import MAX_REFS
from .client import ApiError, MuseClient
from .errors import FactoryError, vi_reason
from .media import require
from .writer import _chat

MAX_CHUNK_UNITS = 40      # items per writer call (the browser sends one chunk at a time)
MAX_POLISH_ROWS = 15
MAX_LOOKS = 12            # pictures the writer looks at per call (one per row / item)
LOOK_PX = 768
_TOKEN = re.compile(r"\[\s*(ảnh|anh|video|âm thanh|am thanh|nhạc|nhac)\s*(\d+)\s*\]", re.I)
_KIND_VI = {"image": "Ảnh", "video": "Video", "audio": "Âm thanh"}
_NORM = {"ảnh": "ảnh", "anh": "ảnh", "video": "video", "âm thanh": "âm thanh", "am thanh": "âm thanh",
         "nhạc": "âm thanh", "nhac": "âm thanh"}

CRAFT = """CÁCH VIẾT MỘT PROMPT XỊN (tiếng Việt, 50-110 chữ, một đoạn liền):
1. Mở bằng cú hút 1 giây đầu (hành động, chi tiết lạ, cận cảnh mạnh), không mở bằng "Video giới thiệu".
2. Chủ thể cụ thể (ai/cái gì, ngoại hình, chất liệu, màu), hành động rõ đang diễn ra, bối cảnh có chi tiết.
3. Ngôn ngữ máy quay: cỡ cảnh (cận, trung, toàn), góc máy, chuyển động máy (đẩy vào chậm, lia, orbit, gimbal bám theo).
4. Ánh sáng và màu phim (giờ vàng, ánh sáng studio mềm, neon, tông ấm/lạnh), cảm xúc chủ đạo.
5. Giữ đúng tên riêng, tên sản phẩm, giá, số liệu, slogan. Chữ cần hiện trên hình để trong ngoặc kép, tối đa 6 chữ.
6. Không phụ đề, không logo lạ, không nhiều cảnh rời rạc: một cảnh liền mạch vừa {duration} giây, khung {aspect}."""

IDEAS_PROMPT = """Bạn là đạo diễn video ngắn và quảng cáo hàng đầu. Từ các MỤC tài liệu dưới đây, viết prompt cho các video {duration} giây để AI dựng hàng loạt.
{brief}
GOM CÀNG NHIỀU VIDEO CÀNG TỐT:
- MỖI MỤC ít nhất 1 video. Mục có nhiều sản phẩm, nhiều ý hoặc nhiều cảnh riêng thì tách thành nhiều video (tối đa 4 video mỗi mục).
- Không gộp các mục với nhau. Chỉ bỏ mục rỗng nghĩa (mục lục, số trang, lời chào, thông tin liên hệ).
- Mục có ảnh: [Ảnh 1], [Ảnh 2]… là ảnh của CHÍNH mục đó. Dùng đúng các token đó trong prompt (ví dụ "chai serum trong [Ảnh 1] xoay chậm trên đá"). Không dùng token của mục khác, không bịa token.
{craft}
CÁC MỤC:
{items}
Trả về JSON: {{"videos": [{{"item": 1, "prompt": "..."}}]}}"""

POLISH_PROMPT = """Bạn là đạo diễn video ngắn và quảng cáo hàng đầu. Viết lại từng mô tả video dưới đây thành prompt xịn nhất để AI dựng video, giữ nguyên ý và nội dung chính.
{brief}
QUY TẮC TOKEN: giữ y nguyên mọi token [Ảnh N], [Video N], [Âm thanh N] đang có, không thêm token mới. Tư liệu đi kèm mỗi dòng được ghi trong ngoặc để bạn hiểu nó là gì.
Mô tả để trống thì tự viết từ tư liệu đi kèm.
{craft}
CÁC DÒNG:
{items}
Trả về JSON: {{"prompts": [{{"n": 1, "prompt": "..."}}]}}"""


def _look(folder: Path, item: dict) -> tuple[str, bytes] | None:
    """Small JPEG of a tray image (or a video's cover) so the writer can see what it is."""
    name = item.get("file") if item.get("kind") == "image" else item.get("thumb")
    if not name or not (folder / name).is_file():
        return None
    try:
        proc = subprocess.run([require("ffmpeg"), "-v", "error", "-i", str(folder / name), "-frames:v", "1",
                               "-vf", f"scale='min({LOOK_PX},iw)':-2", "-f", "image2pipe", "-c:v", "mjpeg",
                               "-q:v", "5", "-"], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError, FactoryError):
        proc = None
    if proc is not None and proc.returncode == 0 and proc.stdout:
        return "image/jpeg", proc.stdout
    # no ffmpeg / odd tiny picture: a small image file can still go as it is
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
    path = folder / name
    if path.suffix.lower() in mime and path.stat().st_size <= 3_500_000:
        return mime[path.suffix.lower()], path.read_bytes()
    return None


def _looks(groups: list[list[str]], media_index: dict[str, dict] | None,
           folder: Path | None) -> tuple[list[tuple[str, bytes]], dict[int, int]]:
    """First picture of each row/item -> (images for the writer, row number -> picture number)."""
    images: list[tuple[str, bytes]] = []
    seen: dict[int, int] = {}
    if not media_index or folder is None:
        return images, seen
    for n, ids in enumerate(groups, start=1):
        if len(images) >= MAX_LOOKS:
            break
        for mid in ids:
            item = media_index.get(str(mid))
            if item and item.get("kind") in ("image", "video") and (pic := _look(folder, item)):
                images.append(pic)
                seen[n] = len(images)
                break
    return images, seen


def _look_note(seen: dict[int, int]) -> str:
    if not seen:
        return ""
    return ("ẢNH XEM TRƯỚC: các ảnh gửi kèm theo thứ tự là "
            + ", ".join(f"ảnh thứ {k} = tư liệu đầu của dòng #{n}" for n, k in seen.items())
            + ". Nhìn kỹ để tả đúng sản phẩm, màu sắc, chất liệu, người, bối cảnh thật trong ảnh.")


def _tokens(text: str) -> set[tuple[str, int]]:
    return {(_NORM[m.group(1).lower()], int(m.group(2))) for m in _TOKEN.finditer(text or "")}


def _brief(text: str) -> str:
    text = " ".join(str(text or "").split())[:600]
    return f"YÊU CẦU CHUNG CỦA NGƯỜI DÙNG (ưu tiên làm theo): {text}" if text else ""


def _fallback(text: str, images: int) -> str:
    """No writer answer for this item: still one video, built from the item's own words."""
    words = " ".join(text.split())[:500]
    lead = f"Cận cảnh {' và '.join(f'[Ảnh {k}]' for k in range(1, min(images, 3) + 1))}, " if images else ""
    return (f"{lead}{words}. Máy quay đẩy vào chậm, ánh sáng điện ảnh mềm, màu phim ấm, "
            "chuyển động tự nhiên, không chèn chữ.").strip()


def _clean(prompt: str, images: int) -> str:
    """Drop image tokens that point past this item's pictures."""
    def keep(m: re.Match[str]) -> str:
        return m.group(0) if _NORM[m.group(1).lower()] != "ảnh" or int(m.group(2)) <= images else ""
    return re.sub(r"\s{2,}", " ", _TOKEN.sub(keep, prompt)).strip()


def ideas(client: MuseClient, units: list[dict], brief: str = "", aspect: str = "9:16",
          duration: int = 10, media_index: dict[str, dict] | None = None, folder: Path | None = None) -> dict:
    """One chunk of document items -> rows {prompt, media, aspect, duration} (>= 1 per item)."""
    units = [u for u in units if isinstance(u, dict)][:MAX_CHUNK_UNITS]
    if not units:
        raise FactoryError("Không có mục nào để viết")
    items = []
    for n, u in enumerate(units, start=1):
        pics = len(u.get("media") or [])
        tag = f" ({pics} ảnh: {', '.join(f'[Ảnh {k}]' for k in range(1, pics + 1))})" if pics else ""
        items.append(f"#{n}{tag}: {str(u.get('text') or '(chỉ có ảnh)')[:1500]}")
    warning = ""
    by_item: dict[int, list[str]] = {}
    images, seen = _looks([list(u.get("media") or []) for u in units], media_index, folder)
    try:
        data = _chat(client, IDEAS_PROMPT.format(duration=duration, brief=_brief(brief), aspect=aspect,
                                                 craft=CRAFT.format(duration=duration, aspect=aspect),
                                                 items="\n".join(items) + "\n" + _look_note(seen)),
                     images=images or None)
        for v in data.get("videos") or []:
            try:
                n, prompt = int(v.get("item")), str(v.get("prompt") or "").strip()
            except (TypeError, ValueError, AttributeError):
                continue
            if 1 <= n <= len(units) and prompt and len(by_item.get(n, [])) < 4:
                by_item.setdefault(n, []).append(prompt)
    except (ApiError, FactoryError) as exc:
        warning = f"Chưa viết được bằng AI ({vi_reason(str(exc))}), đã giữ nguyên chữ trong tài liệu."
    rows = []
    for n, u in enumerate(units, start=1):
        media = [str(i) for i in u.get("media") or []][:MAX_REFS]
        prompts = by_item.get(n) or [_fallback(str(u.get("text") or ""), len(media))]
        for prompt in prompts:
            rows.append({"prompt": _clean(prompt, len(media))[:4000], "media": media,
                         "aspect": aspect, "duration": duration, "count": 1})
    skipped = sum(1 for n in range(1, len(units) + 1) if n not in by_item)
    if skipped and not warning:
        warning = f"{skipped} mục AI bỏ sót đã được giữ bằng chữ gốc."
    return {"rows": rows, "warning": warning}


def polish(client: MuseClient, rows: list[dict], media_index: dict[str, dict], brief: str = "",
           aspect: str = "9:16", duration: int = 10, folder: Path | None = None) -> dict:
    """Rewrite up to MAX_POLISH_ROWS prompts. A rewrite that loses or invents a token is
    discarded and the original prompt is kept."""
    rows = [r for r in rows if isinstance(r, dict)][:MAX_POLISH_ROWS]
    if not rows:
        raise FactoryError("Chưa có dòng nào để viết lại")
    items = []
    for n, r in enumerate(rows, start=1):
        counts: dict[str, int] = {}
        refs = []
        for mid in r.get("media") or []:
            item = media_index.get(str(mid))
            if not item:
                continue
            kind = _KIND_VI.get(item.get("kind"), "Ảnh")
            counts[kind] = counts.get(kind, 0) + 1
            refs.append(f"[{kind} {counts[kind]}] = {item.get('name') or 'tư liệu'}")
        note = f" (tư liệu: {'; '.join(refs)})" if refs else ""
        items.append(f"#{n}{note}: {str(r.get('prompt') or '').strip()[:2000] or '(trống)'}")
    images, seen = _looks([list(r.get("media") or []) for r in rows], media_index, folder)
    data = _chat(client, POLISH_PROMPT.format(brief=_brief(brief), items="\n".join(items) + "\n" + _look_note(seen),
                                              craft=CRAFT.format(duration=duration, aspect=aspect)),
                 images=images or None)
    new: dict[int, str] = {}
    for p in data.get("prompts") or []:
        try:
            new[int(p.get("n"))] = str(p.get("prompt") or "").strip()
        except (TypeError, ValueError, AttributeError):
            continue
    out, kept = [], 0
    for n, r in enumerate(rows, start=1):
        old = str(r.get("prompt") or "").strip()
        text = new.get(n, "")
        if not text or (old and _tokens(text) != _tokens(old)):
            out.append(old)
            kept += 1
        else:
            out.append(text[:4000])
    return {"prompts": out, "kept": kept}

