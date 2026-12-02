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

from . import faces, kinds
from .client import ApiError, MuseClient, reference_for_api
from .errors import FactoryError
from .library import Library, new_id as _new_id
from .media import extract_audio, probe

MAX_PHOTOS = 8
FACE_REFS = 4         # face photos per person at most: several real photos lock a face better than one
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")   # [图N] references
VOICE_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}
# a prompt with speech in it: quoted words or a speaking verb (a "Name: ..." line is checked per person)
SPEECH = re.compile(r"[\"“”«»]|(?<!\w)(nói|kể|hát|thoại|hỏi|đáp|thì thầm|hét|gọi|chào|giới thiệu|"
                    r"thuyết minh|review|phỏng vấn|tâm sự|dặn)(?!\w)", re.IGNORECASE)

# (key, label, prompt) -- the first one becomes the main "sheet" portrait; full body stays last (tall)
ANGLES = [
    ("chinh-dien", "Chính diện", "cận cảnh chính diện, nhìn thẳng vào ống kính, biểu cảm tự nhiên"),
    ("cuoi", "Vui vẻ", "cận cảnh chính diện, biểu cảm vui tươi tự nhiên (người thì cười tươi)"),
    ("nghieng-trai", "Nghiêng trái", "cận cảnh nghiêng ba phần tư sang trái"),
    ("nghieng-phai", "Nghiêng phải", "cận cảnh nghiêng ba phần tư sang phải"),
    ("ngang-trai", "Ngang trái", "cận cảnh nghiêng hẳn 90 độ sang trái, thấy rõ đường nét sống mũi, cằm, tai"),
    ("ngang-phai", "Ngang phải", "cận cảnh nghiêng hẳn 90 độ sang phải, thấy rõ đường nét sống mũi, cằm, tai"),
    ("nua-nguoi", "Nửa người", "trung cảnh từ thắt lưng trở lên, chính diện, thấy rõ vai và trang phục"),
    ("toan-than", "Toàn thân", "toàn thân, thấy rõ toàn bộ hình dáng (và trang phục nếu có)"),
]
UNSCORED = ("ngang-trai", "ngang-phai")   # full profiles: face recognition cannot judge them
ANGLE_TRIES = 3     # human faces: redraw an angle until it scores as the same person (keep the best)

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
    """Best face references for a shot.

    Analysed human characters (faces.analyze): clean crops of the real face come first (face,
    then head and shoulders), then angles that still score as the same person; raw photos only
    when they hold no one else. Otherwise the user's own photos come first: they are the real
    face, while the angles are Muse's redrawings and may have drifted. Wide shots lead with the
    full-body angle."""
    folder = lib.char_dir(char["id"])
    by_view = {a["view"]: a["file"] for a in char.get("angles") or []
               if a.get("score") is None or a["score"] >= faces.LOOSE}       # drifted angles never ride along
    photos = list(char.get("photos") or [])
    wide = any(w in (size or "").lower() for w in WIDE_SIZES)
    analysis = char.get("analysis") or {}
    crops = {k: [p.name for p in faces.subject_refs(analysis, folder, k)] for k in ("face", "bust")}
    if crops["face"]:
        solo = [r["file"] for r in sorted(analysis.get("photos") or [], key=lambda r: -r["quality"])
                if r["faces"] == 1 and r["size"]]
        # two different real photos beat one photo twice (face + bust of the same shot)
        close = [*crops["face"][:2], *crops["bust"][:1], by_view.get("chinh-dien"), *crops["face"][2:3],
                 by_view.get("nghieng-trai"), by_view.get("nghieng-phai"), by_view.get("cuoi"),
                 *crops["bust"][1:2], by_view.get("nua-nguoi"), by_view.get("toan-than"), *solo]
        order = [by_view.get("toan-than"), crops["face"][0], by_view.get("nua-nguoi"), *close] if wide else close
    else:
        angles = ([by_view.get("toan-than"), char.get("sheet")] if wide else [char.get("sheet")]) + [
            by_view.get(k) for k in ("nghieng-trai", "nghieng-phai", "toan-than", "cuoi", "nua-nguoi",
                                     "ngang-trai", "ngang-phai")]
        order = [*photos, *angles]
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
    Whole words, written as a name (same capitals): Vietnamese names are ordinary words too
    ("ngữ điệu linh hoạt", "thông minh", "lan toả"), so only "@linh" matches in any case.
    A longer name wins over one it contains."""
    hits: list[tuple[int, dict]] = []
    taken: list[tuple[int, int]] = []
    for char in sorted(chars, key=lambda c: -len(c.get("name") or "")):
        name = (char.get("name") or "").strip()
        if len(name) < 2:
            continue
        pattern = rf"(?<!\w)(?:{re.escape(name)}|@(?i:{re.escape(name)}))(?!\w)"
        for m in re.finditer(pattern, text):
            if not any(a < m.end() and m.start() < b for a, b in taken):
                hits.append((m.start(), char))
                taken.append((m.start(), m.end()))
                break
    return [c for _, c in sorted(hits, key=lambda h: h[0])]


def cast_people(lib: Library, chars: list[dict], budget: int,
                size: str = "") -> list[tuple[str, str, tuple[str, ...], str]]:
    """(name, look, face reference paths, kind) per character, sharing `budget` reference slots:
    up to FACE_REFS each, at least 1; characters that no longer fit get no photo (text lock only)."""
    if not chars:
        return []
    per = max(1, min(FACE_REFS, budget // len(chars))) if budget > 0 else 0
    out, used = [], 0
    for char in chars:
        refs = face_refs(lib, char, per, size)[:max(0, budget - used)]
        used += len(refs)
        out.append((char["name"], char.get("description") or "", tuple(refs), kinds.of(char)))
    return out


def image_count(paths: tuple[str, ...] | list[str]) -> int:
    """How many [图N] tokens these reference files take (videos and audio count apart)."""
    return sum(1 for p in paths if Path(p).suffix.lower() in IMAGE_EXTS)


def lock_block(people: list[tuple[str, ...]],
               offset: int = 0, mode: str = "") -> tuple[list[str], list[str]]:
    """Reference paths + prompt lines locking every person. `offset` = image references
    already in the request before these faces ([图1] taken by a chained frame -> offset 1).
    `mode` = lock_mode(): "mat" swaps only faces, "nguoi" the whole person."""
    paths: list[str] = []
    lines: list[str] = []
    for name, look, refs, *rest in people:
        kind = rest[0] if rest else kinds.HUMAN
        if refs:
            tokens = "".join(f"[图{offset + len(paths) + k + 1}]" for k in range(len(refs)))
            paths.extend(refs)
            lines.append(lock_line(name, tokens, look, mode) if kind == kinds.HUMAN else
                         kinds.lock_line(kind, name, tokens, look, kinds.scope_line(kind, tokens)))
        elif kind != kinds.HUMAN:
            lines.append(kinds.plain_line(kind, name, look))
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
                poll: Callable[[float], object] = time.sleep, timeout: float = 600,
                qc: faces.Detector | None = None) -> dict:
    """Generate the multi-angle reference set with Muse images (cheap: ~0-1 % each).

    With the face checker (qc) and an analysed human face, each angle is drawn from the clean
    face crops and scored against them; a drifted one is redrawn (ANGLE_TRIES, best kept), and
    its score is stored so face_refs can leave weak angles out."""
    char = lib.character(cid)
    folder = lib.char_dir(cid)
    photos = [folder / n for n in char.get("photos") or [] if (folder / n).is_file()][:4]
    if not photos:
        raise FactoryError("Nhân vật chưa có ảnh")
    analysis = char.get("analysis") or {}
    crop_face = faces.subject_refs(analysis, folder, "face")
    if crop_face:   # the real face, cut clean: no other people, no warehouse behind
        photos = [*crop_face[:2], *faces.subject_refs(analysis, folder, "bust")[:1], *crop_face[2:3]]
    judge = qc if crop_face and qc is not None and qc.available() else None
    kind = kinds.of(char)
    desc = (f"{'Trang phục và đặc điểm' if kind == kinds.HUMAN else 'Đặc điểm'}: {char['description']}. "
            if char.get("description") else "")
    template = {kinds.ANIMAL: kinds.ANIMAL_ANGLE_PROMPT, kinds.OBJECT: kinds.OBJECT_ANGLE_PROMPT}.get(kind, ANGLE_PROMPT)
    views_for = kinds.VIEWS.get(kind) or {}
    # animals and objects get their own handful of views (no smile, no shoulders-up portrait)
    wanted = [a for a in ANGLES if (not views or a[0] in views) and (not views_for or a[0] in views_for)]
    angles = {a["view"]: a for a in char.get("angles") or []}
    lib.update_character(cid, sheet_status="working", sheet_error=None, sheet_progress=f"0/{len(wanted)}")
    try:
        for i, (key, _label, view) in enumerate(wanted, start=1):
            refs = list(photos)
            front = angles.get("chinh-dien")
            if key != "chinh-dien" and front and (folder / front["file"]).is_file() and (
                    front.get("score") is None or front["score"] >= faces.MATCH):
                refs = [folder / front["file"], *photos[:3]]  # keep angles consistent with the front view
            tokens = "".join(f"[图{n}]" for n in range(1, len(refs) + 1))
            dest = folder / f"goc-{key}.webp"
            best: tuple[float, Path] | None = None
            for attempt in range(1, (ANGLE_TRIES if judge else 1) + 1):
                if attempt > 1:
                    lib.update_character(cid, sheet_progress=f"{i}/{len(wanted)}: vẽ lại lần {attempt} cho giống hơn")
                task = client.create_image(template.format(view=views_for.get(key, view), tokens=tokens, desc=desc),
                                           [reference_for_api(str(p), folder) for p in refs],
                                           _angle_aspect(kind, key))
                out = dest if not judge else folder / f"goc-{key}-thu{attempt}.webp"
                _wait_image(client, task, out, poll, timeout)
                score = None if key in UNSCORED else _score(judge, crop_face, out)
                if score is None:           # no judge or no face to judge (profile, far away): keep it
                    best = (-1.0, out)
                    break
                if best is None or score > best[0]:
                    best = (score, out)
                if score >= faces.MATCH:
                    break
            assert best is not None
            if best[1] != dest:
                best[1].replace(dest)
            for extra in folder.glob(f"goc-{key}-thu*.webp"):
                extra.unlink(missing_ok=True)
            angles[key] = {"view": key, "file": dest.name, **({"score": round(best[0], 3)} if best[0] >= 0 else {})}
            ordered = [angles[k] for k, *_ in ANGLES if k in angles]
            lib.update_character(cid, angles=ordered, sheet=angles.get("chinh-dien", ordered[0])["file"],
                                 sheet_progress=f"{i}/{len(wanted)}")
        return lib.update_character(cid, sheet_status="done", sheet_progress="", angles_kind=kind)
    except (ApiError, FactoryError, OSError, ValueError) as exc:
        lib.update_character(cid, sheet_status="failed", sheet_error=str(exc)[:300], sheet_progress="")
        raise FactoryError(f"Chưa tạo được ảnh nhiều góc: {exc}") from None


def _score(qc: faces.Detector | None, refs: list[Path], image: Path) -> float | None:
    if qc is None:
        return None
    try:
        return faces.image_score(qc, refs, image)
    except (OSError, ValueError):     # the checker failing must never block drawing
        return None


def analyze_character(lib: Library, qc: faces.Detector, cid: str, chosen: tuple[int, int] | None = None) -> dict:
    """Find the character's face in its photos, cut clean crops, then score the existing angles
    against them (no Muse call). Animals and objects come back with human=False, unchanged.
    A face the user picked stays picked when the photos are analysed again."""
    char = lib.character(cid)
    folder = lib.char_dir(cid)
    prev = char.get("analysis") or {}
    if chosen is None and prev.get("picked") and prev.get("subject"):
        chosen = (int(prev["subject"][0]), int(prev["subject"][1]))
    if not qc.available():   # keep whatever was analysed before; the crops are still on disk
        return lib.update_character(cid, analysis={**prev, "status": "offline", "human": bool(prev.get("human"))})
    try:
        analysis = faces.analyze(folder, list(char.get("photos") or []), qc, chosen)
    except (OSError, ValueError) as exc:
        analysis = {"status": "failed", "human": False, "error": str(exc)[:200], "crops": [], "photos": [],
                    "candidates": [], "warnings": [], "subject": None, "checked": time.time()}
    analysis["picked"] = chosen is not None and analysis.get("subject") == list(chosen)
    angles = [dict(a) for a in char.get("angles") or []]
    refs = faces.subject_refs(analysis, folder, "face")
    for a in angles:
        a.pop("score", None)
        score = (_score(qc, refs, folder / a["file"])
                 if refs and a["view"] not in UNSCORED and (folder / a["file"]).is_file() else None)
        if score is not None:
            a["score"] = round(score, 3)
    return lib.update_character(cid, analysis=analysis, angles=angles)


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
