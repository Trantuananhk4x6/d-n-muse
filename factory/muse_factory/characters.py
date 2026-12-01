"""Characters: face photos -> multi-angle reference set (三视图), plus a locked voice.

Industry practice for consistent AI actors: generate a clean front portrait and a few
angles from the user's photos once, then attach the best of them to every shot the
character is in. The voice is locked the same way: a short voice sample rides along as
an audio reference ([音频1]) whenever the character speaks.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Callable

from .client import ApiError, MuseClient, reference_for_api
from .errors import FactoryError
from .library import Library, new_id as _new_id
from .media import extract_audio, probe

MAX_PHOTOS = 8
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")   # [图N] references
CROP_PREFIX = "mat-"   # tight face crops of the user's photos (made by faceqc)
VOICE_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}
ANGLE_MIN = 0.20       # faceqc score vs the real photos below which a drawn angle has drifted (not used)
# a prompt with speech in it: quoted words or a speaking verb (a "Name: ..." line is checked per person)
SPEECH = re.compile(r"[\"“”«»]|(?<!\w)(nói|kể|hát|thoại|hỏi|đáp|thì thầm|hét|gọi|chào|giới thiệu|"
                    r"thuyết minh|review|phỏng vấn|tâm sự|dặn)(?!\w)", re.IGNORECASE)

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
                  voice_desc: str = "") -> dict:
    """photos: (raw bytes, extension like '.jpg')."""
    name = name.strip()
    if not name:
        raise FactoryError("Nhân vật cần có tên")
    if not photos:
        raise FactoryError("Cần ít nhất 1 ảnh nhân vật")
    cid = _new_id()
    folder = lib.char_dir(cid)
    folder.mkdir(parents=True, exist_ok=True)
    char = {"id": cid, "name": name[:40], "description": description.strip()[:400],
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
    faces = {p: c for p, c in (char.get("faces") or {}).items() if p != name}
    (lib.char_dir(cid) / name).unlink(missing_ok=True)
    if (char.get("faces") or {}).get(name):
        (lib.char_dir(cid) / char["faces"][name]).unlink(missing_ok=True)
    return lib.update_character(cid, photos=photos, angles=angles, sheet=sheet, faces=faces)


WIDE_SIZES = ("toàn cảnh", "flycam", "từ trên xuống", "góc cao")


def crop_name(photo: str) -> str:
    """File name of the tight face crop made from one of the user's photos."""
    return f"{CROP_PREFIX}{Path(photo).stem}.jpg"


def face_refs(lib: Library, char: dict, count: int = 1, size: str = "") -> list[str]:
    """Best face references for a shot. The user's own photos come first: they are the real
    face, while the angles are Muse's redrawings and may have drifted. Each photo's tight face
    crop (when faceqc made one) goes right before it on close shots: an identity reference
    should carry only the face, the full photo then adds hair, body and clothes. Wide shots
    lead with the full photo. Angles only fill the remaining slots, the one fitting the shot
    first (full body for wide shots)."""
    folder = lib.char_dir(char["id"])
    by_view = {a["view"]: a["file"] for a in char.get("angles") or [] if not angle_drifted(char, a["file"])}
    crops = char.get("faces") or {}
    wide = any(w in (size or "").lower() for w in WIDE_SIZES)
    real: list[str | None] = []
    for photo in char.get("photos") or []:
        real += [photo, crops.get(photo)] if wide else [crops.get(photo), photo]
    sheet = None if angle_drifted(char, char.get("sheet") or "") else char.get("sheet")
    angles = ([by_view.get("toan-than"), sheet] if wide else [sheet]) + [
        by_view.get("nghieng-trai"), by_view.get("nghieng-phai"), by_view.get("toan-than")]
    order = [*real, *angles]
    seen: list[str] = []
    for name in order:
        if name and name not in seen and (folder / name).is_file():
            seen.append(name)
    return [str(folder / n) for n in seen[:count]]


# ---- character lock for any prompt (films, Tạo video, Hàng loạt, Kho mẫu) ---------------
# How much of the person a reference gives: "mat" = only the face (body, hair, clothes and pose come
# from the prompt / sample video: a face swap), "nguoi" = the whole person as in the photos.
LOCK_MODES = ("auto", "mat", "nguoi")
_FACE_ONLY = re.compile(r"(?<!\w)(chỉ\s+(thay|ghép|đổi|lấy|giữ)\s+(khuôn\s+)?mặt|(thay|ghép|đổi|swap)\s+(khuôn\s+)?mặt|"
                        r"face\s*swap|giữ\s+(nguyên\s+)?(người|trang phục|quần áo|dáng)\s+(trong|của|theo)\s+(video|clip|mẫu))",
                        re.IGNORECASE)
_WHOLE = re.compile(r"(?<!\w)((thay|đổi|ghép)\s+(cả|toàn bộ)\s+(người|nhân vật|thân)|cả\s+người|toàn\s+bộ\s+người|"
                    r"(mặc|trang phục|quần áo)\s+(như|giống|y như)\s+(trong\s+)?ảnh)", re.IGNORECASE)


def lock_mode(text: str, chosen: str = "auto") -> str:
    """"mat" | "nguoi" | "" (the default: person from the photos, clothes from a written look)."""
    if chosen in ("mat", "nguoi"):
        return chosen
    if _WHOLE.search(text or ""):
        return "nguoi"
    if _FACE_ONLY.search(text or ""):
        return "mat"
    return ""


def lock_line(name: str, tokens: str, look: str = "", mode: str = "") -> str:
    """The identity lock sentence for one person whose references are `tokens` ([图2][图3])."""
    if mode == "mat":     # face swap: only the face is locked; hair, body and clothes belong to the scene
        return (f"KHOÁ GƯƠNG MẶT {name}: gương mặt giống hệt gương mặt trong {tokens}, là cùng một người "
                f"(khung mặt, mắt, mũi, miệng, lông mày, cằm, nốt ruồi, màu da, tuổi; không làm đẹp, không trẻ "
                f"hoá, không đổi dân tộc). Từ {tokens} CHỈ lấy khuôn mặt; tóc, vóc dáng, trang phục, tư thế và "
                f"động tác theo mô tả cảnh hoặc video mẫu, không theo ảnh. Giữ nguyên gương mặt suốt bối cảnh.")
    outfit = f" Ngoại hình và trang phục cố định: {look}." if look and mode != "nguoi" else ""
    if mode == "nguoi":  # the whole person replaces whoever the scene had
        scope = (f" Lấy TOÀN BỘ con người trong {tokens}: mặt, tóc, vóc dáng, chiều cao, trang phục, phụ kiện "
                 f"y như ảnh{f' (thêm: {look})' if look else ''}; thay hoàn toàn người trong mô tả hoặc video mẫu, "
                 f"bỏ qua nền ảnh.")
    # reference scope: the photo gives the person; a written look overrides the photo's clothes
    elif look:
        scope = (f" Từ {tokens} chỉ lấy mặt, tóc, da, vóc dáng; quần áo theo mô tả trên, không theo quần áo "
                 f"hay nền trong ảnh.")
    else:
        scope = f" Từ {tokens} lấy mặt, tóc, da, vóc dáng và giữ quần áo như trong ảnh; bỏ qua nền ảnh."
    return (f"KHOÁ NHÂN VẬT {name}: giống hệt chủ thể trong {tokens}, là cùng một người/con vật "
            f"(cùng loài, khung mặt, mắt, mũi, miệng, lông mày, cằm, nốt ruồi, kiểu tóc/lông, màu da, "
            f"tuổi, vóc dáng; không làm đẹp, không trẻ hoá, không đổi dân tộc; con vật hay đồ vật thì "
            f"giữ nguyên, không biến thành người).{outfit}{scope} Giữ nguyên suốt bối cảnh.")


def find_cast(text: str, chars: list[dict]) -> list[dict]:
    """Library characters named in a prompt ("Lan", "@Lan"), in order of first mention.
    Whole words only and case-insensitive; a longer name wins over one it contains."""
    hits: list[tuple[int, dict]] = []
    taken: list[tuple[int, int]] = []
    for char in sorted(chars, key=lambda c: -len(c.get("name") or "")):
        name = (char.get("name") or "").strip()
        if len(name) < 2:
            continue
        for m in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE):
            if not any(a < m.end() and m.start() < b for a, b in taken):
                hits.append((m.start(), char))
                taken.append((m.start(), m.end()))
                break
    return [c for _, c in sorted(hits, key=lambda h: h[0])]


def cast_people(lib: Library, chars: list[dict], budget: int,
                size: str = "") -> list[tuple[str, str, tuple[str, ...]]]:
    """(name, look, face reference paths) per character, sharing `budget` reference slots:
    up to 3 each, at least 1; characters that no longer fit get no photo (text lock only)."""
    if not chars:
        return []
    per = max(1, min(3, budget // len(chars))) if budget > 0 else 0
    out, used = [], 0
    for char in chars:
        refs = face_refs(lib, char, per, size)[:max(0, budget - used)]
        used += len(refs)
        out.append((char["name"], char.get("description") or "", tuple(refs)))
    return out


def image_count(paths: tuple[str, ...] | list[str]) -> int:
    """How many [图N] tokens these reference files take (videos and audio count apart)."""
    return sum(1 for p in paths if Path(p).suffix.lower() in IMAGE_EXTS)


def lock_block(people: list[tuple[str, str, tuple[str, ...]]],
               offset: int = 0, mode: str = "") -> tuple[list[str], list[str]]:
    """Reference paths + prompt lines locking every person. `offset` = image references
    already in the request before these faces ([图1] taken by a chained frame -> offset 1).
    `mode` = lock_mode(): "mat" swaps only faces, "nguoi" the whole person."""
    paths: list[str] = []
    lines: list[str] = []
    for name, look, refs in people:
        if refs:
            tokens = "".join(f"[图{offset + len(paths) + k + 1}]" for k in range(len(refs)))
            paths.extend(refs)
            lines.append(lock_line(name, tokens, look, mode))
        else:
            lines.append(f"NHÂN VẬT {name}:" + (f" Ngoại hình và trang phục cố định: {look}." if look else "")
                         + " Giữ đúng như vậy ở mọi cảnh.")
    if len(people) > 1:
        sides = ", ".join(f"{n} {s}" for (n, *_), s in zip(people, ("bên trái", "bên phải", "ở giữa")))
        lines.append(f"VỊ TRÍ CỐ ĐỊNH: {sides} khung hình khi cùng xuất hiện; không đổi chỗ, không trộn hay "
                     "hoán đổi gương mặt giữa các nhân vật.")
    if people:
        lines.append("Mỗi nhân vật chỉ xuất hiện một lần, không nhân bản; gương mặt luôn lấy theo ảnh KHOÁ NHÂN "
                     "VẬT, giữ nguyên từ đầu đến cuối video, kể cả khi quay đầu hay ra xa.")
    return paths, lines


def angle_drifted(char: dict, name: str) -> bool:
    """A drawn angle that faceqc found unlike the real photos (never trusted as a face ref)."""
    score = (char.get("angle_scores") or {}).get(name)
    return isinstance(score, (int, float)) and score < ANGLE_MIN


def audio_count(paths: tuple[str, ...] | list[str]) -> int:
    """How many [音频N] tokens these reference files take."""
    return sum(1 for p in paths if Path(p).suffix.lower() in VOICE_EXTS)


def voice_ref(lib: Library, char: dict) -> str | None:
    if char.get("voice") and (lib.char_dir(char["id"]) / char["voice"]).is_file():
        return str(lib.char_dir(char["id"]) / char["voice"])
    return None


def voice_lock(lib: Library, chars: list[dict], text: str, offset: int = 0,
               budget: int = 1) -> tuple[list[str], list[str]]:
    """Voice reference + KHOÁ GIỌNG line for the first cast member with a locked voice, only
    when the prompt has speech in it (a silent shot with a voice sample makes Muse add talk).
    `offset` = audio references already in the request ([音频1] taken -> offset 1)."""
    if budget <= 0:
        return [], []
    for char in chars:
        path = voice_ref(lib, char)
        line = re.search(rf"(?<!\w)@?{re.escape(char['name'])}\s*:\s*\S", text or "", re.IGNORECASE)
        if path and (line or SPEECH.search(text or "")):
            token = f"[音频{offset + 1}]"
            return [path], [f"KHOÁ GIỌNG {char['name']}: khi {char['name']} nói, giọng giống hệt giọng trong "
                            f"{token} (âm sắc, cao độ, tốc độ, ngữ điệu, vùng miền); {token} chỉ là mẫu giọng, "
                            f"không phát lại nội dung của nó và không thêm lời ngoài mô tả."]
    return [], []


def make_angles(lib: Library, client: MuseClient, cid: str, views: list[str] | None = None,
                poll: Callable[[float], object] = time.sleep, timeout: float = 600) -> dict:
    """Generate the multi-angle reference set with Muse images (cheap: ~0-1 % each)."""
    char = lib.character(cid)
    folder = lib.char_dir(cid)
    photos = [folder / n for n in char.get("photos") or [] if (folder / n).is_file()][:4]
    if not photos:
        raise FactoryError("Nhân vật chưa có ảnh")
    wanted = [a for a in ANGLES if not views or a[0] in views]
    desc = f"Trang phục và đặc điểm: {char['description']}. " if char.get("description") else ""
    angles = {a["view"]: a for a in char.get("angles") or []}
    lib.update_character(cid, sheet_status="working", sheet_error=None, sheet_progress=f"0/{len(wanted)}")
    try:
        for i, (key, _label, view) in enumerate(wanted, start=1):
            refs = list(photos)
            front = angles.get("chinh-dien")
            if key != "chinh-dien" and front and (folder / front["file"]).is_file():
                refs = [folder / front["file"], *photos[:3]]  # keep angles consistent with the front view
            tokens = "".join(f"[图{n}]" for n in range(1, len(refs) + 1))
            task = client.create_image(ANGLE_PROMPT.format(view=view, tokens=tokens, desc=desc),
                                       [reference_for_api(str(p), folder) for p in refs],
                                       "9:16" if key == "toan-than" else "3:4")
            dest = folder / f"goc-{key}.webp"
            _wait_image(client, task, dest, poll, timeout)
            angles[key] = {"view": key, "file": dest.name}
            ordered = [angles[k] for k, *_ in ANGLES if k in angles]
            lib.update_character(cid, angles=ordered, sheet=angles.get("chinh-dien", ordered[0])["file"],
                                 sheet_progress=f"{i}/{len(wanted)}")
        return lib.update_character(cid, sheet_status="done", sheet_progress="")
    except (ApiError, FactoryError, OSError, ValueError) as exc:
        lib.update_character(cid, sheet_status="failed", sheet_error=str(exc)[:300], sheet_progress="")
        raise FactoryError(f"Chưa tạo được ảnh nhiều góc: {exc}") from None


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
