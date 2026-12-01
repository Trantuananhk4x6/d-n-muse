"""Characters: face photos -> multi-angle reference set (三视图), plus a locked voice.

Industry practice for consistent AI actors: generate a clean front portrait and a few
angles from the user's photos once, then attach the best of them to every shot the
character is in. The voice is locked the same way: a short voice sample rides along as
an audio reference ([音频1]) whenever the character speaks.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from . import kinds
from .client import ApiError, MuseClient, reference_for_api
from .errors import FactoryError
from .library import Library, new_id as _new_id
from .media import extract_audio, probe

MAX_PHOTOS = 8
VOICE_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}

# (key, label, prompt) -- the first one becomes the main "sheet" portrait
ANGLES = [
    ("chinh-dien", "Chính diện", "cận cảnh chính diện, nhìn thẳng vào ống kính"),
    ("nghieng-trai", "Nghiêng trái", "cận cảnh nghiêng ba phần tư sang trái"),
    ("nghieng-phai", "Nghiêng phải", "cận cảnh nghiêng ba phần tư sang phải"),
    ("toan-than", "Toàn thân", "toàn thân, thấy rõ toàn bộ hình dáng (và trang phục nếu có)"),
]

# Subject-agnostic: a cat stays a cat, an object stays that object -- never turned into a person.
ANGLE_PROMPT = (
    "Chụp lại CHÍNH chủ thể trong {tokens} ở góc mới: {view}. Đây là ảnh tham chiếu nhận diện, không phải "
    "ảnh nghệ thuật: chỉ đổi góc máy, mọi thứ khác giữ y hệt ảnh gốc. Người thì vẫn đúng người đó: cùng khung "
    "mặt, khoảng cách mắt, hình mũi, môi, lông mày, đường chân tóc, nốt ruồi, màu da, tuổi, vóc dáng; không "
    "làm đẹp, không làm mịn da, không trang điểm thêm, không trẻ hoá, không đổi dân tộc. Con vật vẫn đúng "
    "loài và hoa văn đó, đồ vật vẫn là đồ vật đó; tuyệt đối không biến thành người hay loài khác. {desc}"
    "Trang phục giữ như ảnh gốc, vải thật có nếp nhăn và đường may. Ảnh chụp máy ảnh thật, da có lỗ chân "
    "lông, ánh sáng mềm tự nhiên, nền xám nhạt trơn, sắc nét. Đúng giải phẫu: hai tay, năm ngón mỗi bàn tay. "
    "Một chủ thể duy nhất, không chữ, không logo, không phụ kiện lạ."
)


def new_character(lib: Library, name: str, description: str, photos: list[tuple[bytes, str]],
                  voice_desc: str = "", kind: str = "") -> dict:
    """photos: (raw bytes, extension like '.jpg'). kind: kinds.KINDS, "" = guess from name/description."""
    name = name.strip()
    if not name:
        raise FactoryError("Nhân vật cần có tên")
    if not photos:
        raise FactoryError("Cần ít nhất 1 ảnh nhân vật")
    cid = _new_id()
    folder = lib.char_dir(cid)
    folder.mkdir(parents=True, exist_ok=True)
    char = {"id": cid, "name": name[:40], "description": description.strip()[:400],
            "kind": kinds.guess(name, description, kind),
            "voice_desc": voice_desc.strip()[:200], "photos": [], "angles": [], "sheet": None,
            "sheet_status": "idle", "sheet_error": None, "sheet_progress": "", "voice": None,
            "voice_from": "", "consent": True, "created": time.time()}
    lib.save_character(char)
    return add_photos(lib, cid, photos)


def add_photos(lib: Library, cid: str, photos: list[tuple[bytes, str]]) -> dict:
    char = lib.character(cid)
    folder = lib.char_dir(cid)
    names = list(char.get("photos") or [])
    if len(names) + len(photos) > MAX_PHOTOS:
        raise FactoryError(f"Tối đa {MAX_PHOTOS} ảnh mỗi nhân vật")
    n = max([int(x[5:].split(".")[0]) for x in names if x[5:].split(".")[0].isdigit()] + [0])
    for raw, ext in photos:
        n += 1
        dest = folder / f"photo{n}{ext}"
        dest.write_bytes(raw)
        names.append(dest.name)
    return lib.update_character(cid, photos=names)


def delete_image(lib: Library, cid: str, name: str) -> dict:
    char = lib.character(cid)
    photos = [p for p in char.get("photos") or [] if p != name]
    angles = [a for a in char.get("angles") or [] if a["file"] != name]
    if not photos and not angles:
        raise FactoryError("Nhân vật phải còn ít nhất 1 ảnh")
    sheet = char.get("sheet") if char.get("sheet") != name else (angles[0]["file"] if angles else None)
    (lib.char_dir(cid) / name).unlink(missing_ok=True)
    return lib.update_character(cid, photos=photos, angles=angles, sheet=sheet)


WIDE_SIZES = ("toàn cảnh", "flycam", "từ trên xuống", "góc cao")


def face_refs(lib: Library, char: dict, count: int = 1, size: str = "") -> list[str]:
    """Best face references for a shot. The user's own photos come first: they are the real
    face, while the angles are Muse's redrawings and may have drifted. Angles only fill the
    remaining slots, the one fitting the shot first (full body for wide shots)."""
    folder = lib.char_dir(char["id"])
    by_view = {a["view"]: a["file"] for a in char.get("angles") or []}
    photos = list(char.get("photos") or [])
    wide = any(w in (size or "").lower() for w in WIDE_SIZES)
    angles = ([by_view.get("toan-than"), char.get("sheet")] if wide else [char.get("sheet")]) + [
        by_view.get("nghieng-trai"), by_view.get("nghieng-phai"), by_view.get("toan-than")]
    order = [*photos, *angles]
    seen: list[str] = []
    for name in order:
        if name and name not in seen and (folder / name).is_file():
            seen.append(name)
    return [str(folder / n) for n in seen[:count]]


def voice_ref(lib: Library, char: dict) -> str | None:
    if char.get("voice") and (lib.char_dir(char["id"]) / char["voice"]).is_file():
        return str(lib.char_dir(char["id"]) / char["voice"])
    return None


def make_angles(lib: Library, client: MuseClient, cid: str, views: list[str] | None = None,
                poll: Callable[[float], object] = time.sleep, timeout: float = 600) -> dict:
    """Generate the multi-angle reference set with Muse images (cheap: ~0-1 % each)."""
    char = lib.character(cid)
    folder = lib.char_dir(cid)
    photos = [folder / n for n in char.get("photos") or [] if (folder / n).is_file()][:4]
    if not photos:
        raise FactoryError("Nhân vật chưa có ảnh")
    wanted = [a for a in ANGLES if not views or a[0] in views]
    kind = kinds.of(char)
    desc = (f"{'Trang phục và đặc điểm' if kind == kinds.HUMAN else 'Đặc điểm'}: {char['description']}. "
            if char.get("description") else "")
    template = {kinds.ANIMAL: kinds.ANIMAL_ANGLE_PROMPT, kinds.OBJECT: kinds.OBJECT_ANGLE_PROMPT}.get(kind, ANGLE_PROMPT)
    views_for = kinds.VIEWS.get(kind) or {}
    angles = {a["view"]: a for a in char.get("angles") or []}
    lib.update_character(cid, sheet_status="working", sheet_error=None, sheet_progress=f"0/{len(wanted)}")
    try:
        for i, (key, _label, view) in enumerate(wanted, start=1):
            refs = list(photos)
            front = angles.get("chinh-dien")
            if key != "chinh-dien" and front and (folder / front["file"]).is_file():
                refs = [folder / front["file"], *photos[:3]]  # keep angles consistent with the front view
            tokens = "".join(f"[图{n}]" for n in range(1, len(refs) + 1))
            task = client.create_image(template.format(view=views_for.get(key, view), tokens=tokens, desc=desc),
                                       [reference_for_api(str(p), folder) for p in refs],
                                       _angle_aspect(kind, key))
            dest = folder / f"goc-{key}.webp"
            _wait_image(client, task, dest, poll, timeout)
            angles[key] = {"view": key, "file": dest.name}
            ordered = [angles[k] for k, *_ in ANGLES if k in angles]
            lib.update_character(cid, angles=ordered, sheet=angles.get("chinh-dien", ordered[0])["file"],
                                 sheet_progress=f"{i}/{len(wanted)}")
        return lib.update_character(cid, sheet_status="done", sheet_progress="", angles_kind=kind)
    except (ApiError, FactoryError, OSError, ValueError) as exc:
        lib.update_character(cid, sheet_status="failed", sheet_error=str(exc)[:300], sheet_progress="")
        raise FactoryError(f"Chưa tạo được ảnh nhiều góc: {exc}") from None


def _angle_aspect(kind: str, key: str) -> str:
    """People stand tall (9:16 full body); a four-legged animal seen from the side is wide."""
    if key == "toan-than" and kind == kinds.HUMAN:
        return "9:16"
    if kind == kinds.ANIMAL and key in ("nghieng-trai", "toan-than"):
        return "4:3"
    return "3:4"


def _wait_image(client: MuseClient, task: str, dest: Path, poll: Callable[[float], object],
                timeout: float) -> Path:
    deadline = time.time() + timeout
    while time.time() < deadline:
        res = client.get_image(task)
        if res.get("status") == "completed":
            url = ((res.get("data") or [{}])[0]).get("url")
            if not url:
                raise FactoryError("Muse không trả ảnh")
            client.download(url, dest)
            return dest
        if res.get("status") == "failed":
            raise FactoryError(str(res.get("error") or "Muse không vẽ được"))
        poll(4)
    raise FactoryError("Quá lâu chưa vẽ xong")


# ---- voice lock -----------------------------------------------------------------------
def set_voice(lib: Library, cid: str, raw: bytes, ext: str) -> dict:
    """Upload a 5-20 s voice sample."""
    ext = ext.lower()
    if ext not in VOICE_EXTS:
        raise FactoryError("Giọng mẫu phải là MP3, WAV, M4A, AAC hoặc OGG")
    lib.character(cid)
    folder = lib.char_dir(cid)
    for old in folder.glob("giong.*"):
        old.unlink(missing_ok=True)
    dest = folder / f"giong{ext}"
    dest.write_bytes(raw)
    return lib.update_character(cid, voice=dest.name, voice_from="Tải lên")


def voice_from_clip(lib: Library, cid: str, clip: Path, label: str) -> dict:
    """Lock the voice the character had in a rendered scene (whole clip audio, max 10 s)."""
    lib.character(cid)
    info = probe(clip)
    if not info.has_audio:
        raise FactoryError("Cảnh này không có tiếng")
    folder = lib.char_dir(cid)
    for old in folder.glob("giong.*"):
        old.unlink(missing_ok=True)
    dest = extract_audio(clip, folder / "giong.mp3", 0.0, min(info.seconds, 10.0))
    return lib.update_character(cid, voice=dest.name, voice_from=label)


def clear_voice(lib: Library, cid: str) -> dict:
    lib.character(cid)
    for old in lib.char_dir(cid).glob("giong.*"):
        old.unlink(missing_ok=True)
    return lib.update_character(cid, voice=None, voice_from="")
