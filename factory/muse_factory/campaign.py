"""Ad studio ("Quảng cáo"): purpose + tagged references (NV characters, SP products, BC places)
+ idea -> an AI plan of N shots -> Muse images or videos.

References keep stable tags (NV1, SP2, BC1). The planner writes shots that name those tags; each
shot's tags become Muse tokens [图1]..[图N] in the order they are attached, so the right face,
product and place reach the right picture.
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

from . import adstory, kinds
from .batch import list_media, media_dir
from .characters import face_refs
from .client import ApiError, MuseClient, reference_for_api
from .config import Settings
from .errors import FactoryError, is_transient
from .heal import is_refusal, soften
from .jobs import JobSpec
from .jsonfile import read_json, write_json
from .library import Library, new_id
from .media import _ffmpeg, _font

CAMPAIGN_DIR = "quang-cao"
MAX_SHOTS = 24
MAX_REFS = 10                      # Muse: references per request
FACES_PER_CHARACTER = 2            # real photo + one more angle keeps the face
ROLES = {"character": "NV", "product": "SP", "place": "BC"}
ROLE_ORDER = ("character", "product", "place")
IMAGE_ASPECTS = ("1:1", "4:5", "3:4", "9:16", "16:9", "4:3")
VIDEO_ASPECTS = ("9:16", "16:9", "1:1")
VIDEO_SECONDS = (5, 10)

# key, label, what a great result looks like (planner guidance)
PURPOSES: list[tuple[str, str, str]] = [
    ("san-pham", "Quảng cáo sản phẩm",
     "Product hero ads: the product is the star, crisp and true to the reference (shape, colour, logo, "
     "label text). Mix hero packshot, product in use by the character, lifestyle context, detail close-up, "
     "benefit demonstration, before/after feeling. Premium commercial lighting."),
    ("thoi-trang", "Lookbook / thời trang",
     "Fashion lookbook: full-body and three-quarter poses, editorial framing, outfit details, confident "
     "model posture, clean backgrounds or real streets, consistent styling across the set."),
    ("mang-xa-hoi", "Bài mạng xã hội",
     "Scroll-stopping social posts: bold simple composition readable on a phone, authentic UGC feel, "
     "emotion and relatability, clear focal point."),
    ("thumbnail", "Thumbnail video",
     "YouTube/TikTok thumbnails: one expressive face or product big in frame, strong contrast, "
     "simple background, room for a short title, instantly readable at small size."),
    ("poster", "Poster / banner",
     "Poster and banner key visuals: strong hierarchy, generous negative space for text, symmetrical or "
     "dynamic layout, campaign-grade art direction."),
    ("concept", "Nhân vật / concept",
     "Character and concept art: consistent identity across poses and expressions, turnarounds, "
     "costume and prop details, mood exploration."),
    ("cau-chuyen", "Minh hoạ câu chuyện",
     "Story illustration: a sequence of moments with a beginning, rising action and payoff, same "
     "characters and places throughout, cinematic staging."),
    ("mon-an", "Ảnh món ăn / menu",
     "Food and menu photography: appetising hero dish, steam and texture, top-down and 45-degree angles, "
     "natural window light, props that suit the cuisine, menu-ready clean shots."),
]
STYLES = {
    "chan-thuc": ("Chân thực", "ảnh chụp chân thực như máy ảnh full-frame, ống kính 50-85mm, ánh sáng thật, "
                               "chi tiết da và chất liệu sắc nét, màu tự nhiên"),
    "dien-anh": ("Điện ảnh", "khung hình điện ảnh, ánh sáng có chủ đích, độ sâu trường ảnh nông, "
                             "màu phim cao cấp, cảm giác TVC"),
    "3d": ("Hoạt hình 3D", "hoạt hình 3D chất lượng phim chiếu rạp, vật liệu mềm mại, ánh sáng toàn cục, "
                           "nhân vật dễ thương nhưng vẫn giữ nét mặt theo ảnh"),
    "anime": ("Anime", "phong cách anime vẽ tay, nét viền sạch, màu tươi, nền chi tiết, "
                       "nhân vật giữ đặc điểm nhận diện theo ảnh"),
}
TEXT_MODES = ("none", "title")

# Framing per shot, assigned by the code (not left to the writer) so a set never repeats itself:
# key -> (short Vietnamese title, framing that leads the prompt, people allowed in frame)
FRAMES: dict[str, tuple[str, str, bool]] = {
    "hero": ("Ảnh chủ đạo", "ảnh chủ đạo, chủ thể chính rõ ràng ở trung tâm, nhìn là hiểu thông điệp", True),
    "lifestyle": ("Khoảnh khắc thật", "trung cảnh một khoảnh khắc đời thường đang diễn ra trong bối cảnh thật, "
                                      "tự nhiên như ảnh chụp lén", True),
    "detail": ("Cận chi tiết", "CẬN CẢNH MACRO chỉ có sản phẩm hoặc chi tiết đắt giá, lấp đầy khung, nền mờ; "
                               "không có khuôn mặt người, nhiều nhất chỉ thấy bàn tay", False),
    "flatlay": ("Từ trên xuống", "góc chụp thẳng từ trên xuống, bày trí gọn gàng có chủ đích, khoảng trống sạch",
                False),
    "emotion": ("Cảm xúc", "cận mặt nhân vật với cảm xúc thật (cười, thích thú, nhẹ nhõm), sản phẩm nằm trong "
                           "khung nhưng không che mặt", True),
    "pov": ("Góc nhìn người dùng", "góc nhìn thứ nhất qua tay người dùng đang cầm hoặc dùng sản phẩm", False),
    "space": ("Khoảng trống cho chữ", "bố cục tối giản, chủ thể lệch về một phía, khoảng trống lớn sạch sẽ để "
                                      "đặt chữ quảng cáo", True),
    "wide": ("Toàn cảnh", "toàn cảnh thiết lập không gian, người nhỏ trong khung, ánh sáng đẹp", True),
    "full": ("Toàn thân", "toàn thân người mẫu, tư thế tự tin, thấy rõ trọn bộ trang phục", True),
    "three": ("Ba phần tư", "góc ba phần tư nửa người, dáng tự nhiên, nhấn vào trang phục và thần thái", True),
    "face": ("Gương mặt lớn", "mặt người to chiếm nửa khung, biểu cảm mạnh, nền đơn giản tương phản cao", True),
    "turn": ("Nhiều tư thế", "cùng nhân vật ở tư thế và biểu cảm khác, giữ nguyên đặc điểm nhận diện", True),
    "setup": ("Mở đầu", "khoảnh khắc mở đầu câu chuyện, giới thiệu nhân vật và nơi chốn", True),
    "turnpoint": ("Bước ngoặt", "khoảnh khắc bước ngoặt, hành động hoặc cảm xúc dâng cao", True),
    "payoff": ("Kết", "khoảnh khắc kết ấm áp, giải toả, nhân vật và sản phẩm cùng hiện diện", True),
}
PURPOSE_FRAMES: dict[str, tuple[str, ...]] = {
    "san-pham": ("hero", "detail", "lifestyle", "flatlay", "emotion", "space", "pov", "wide"),
    "thoi-trang": ("full", "three", "detail", "lifestyle", "space", "face", "wide", "hero"),
    "mang-xa-hoi": ("lifestyle", "detail", "emotion", "pov", "hero", "flatlay", "space", "wide"),
    "thumbnail": ("face", "hero", "emotion", "detail", "space", "lifestyle", "wide", "pov"),
    "poster": ("space", "hero", "wide", "detail", "emotion", "flatlay", "lifestyle", "three"),
    "concept": ("hero", "turn", "full", "face", "detail", "three", "lifestyle", "wide"),
    "cau-chuyen": ("setup", "lifestyle", "turnpoint", "emotion", "detail", "payoff", "wide", "space"),
    "mon-an": ("hero", "flatlay", "detail", "lifestyle", "pov", "space", "emotion", "wide"),
}


def frame_for(c: dict, n: int) -> str:
    """Framing key of shot n (0-based) in this campaign (a video ad: the framing of the clip's beat)."""
    if c.get("output") == "video" and c.get("beats"):
        beat = c["beats"][n % len(c["beats"])]
        return adstory.BEATS[beat][2]
    order = PURPOSE_FRAMES.get(c.get("purpose") or "", PURPOSE_FRAMES["san-pham"])
    return order[n % len(order)]
_TAG = re.compile(r"\b(NV|SP|BC)\s?(\d{1,2})\b")
_LOCK = threading.RLock()

SYSTEM = (
    "You are the creative director of a top advertising studio. You plan a set of AI-generated "
    "{kind} for one brief. First find the single insight that makes this audience care, then let every "
    "shot serve it. Each shot has a FIXED framing given in the request: obey it exactly, so the set never "
    "repeats itself, while the people, products and places stay exactly the ones in the references. "
    "Write every prompt in Vietnamese, 50-90 words, concrete and visual, in this order: framing, subject "
    "and action, setting, light, mood. Refer to references ONLY by their tags (NV1, SP1, BC1...) and list "
    "the tags each shot uses. Do not use NV tags in shots whose framing has no people. Never put text, "
    "signs or captions inside the picture and never invent a brand name. Answer with JSON only."
)


# ---- store -----------------------------------------------------------------
def root(s: Settings) -> Path:
    return s.output_dir / CAMPAIGN_DIR


def folder(s: Settings, cid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{10}", cid):
        raise LookupError(cid)
    return root(s) / cid


def load(s: Settings, cid: str) -> dict:
    path = folder(s, cid) / "campaign.json"
    if not path.is_file():
        raise LookupError(cid)
    return read_json(path)  # type: ignore[return-value]


def save(s: Settings, data: dict) -> dict:
    with _LOCK:
        data["updated"] = time.time()
        write_json(folder(s, data["id"]) / "campaign.json", data)
    return data


def update(s: Settings, cid: str, **changes: object) -> dict:
    with _LOCK:
        data = load(s, cid)
        data.update(changes)
        return save(s, data)


def update_shot(s: Settings, cid: str, key: str, **changes: object) -> dict:
    with _LOCK:
        data = load(s, cid)
        for shot in data.get("shots") or []:
            if shot["key"] == key:
                shot.update(changes)
        return save(s, data)


def all_campaigns(s: Settings) -> list[dict]:
    items = []
    for path in root(s).glob("*/campaign.json"):
        try:
            items.append(read_json(path))
        except (OSError, ValueError):
            continue
    return sorted(items, key=lambda c: -c.get("created", 0))


def delete(s: Settings, cid: str) -> None:
    shutil.rmtree(folder(s, cid), ignore_errors=True)


# ---- brief -------------------------------------------------------------------
def _pick(value: object, allowed: tuple[str, ...] | dict, default: str) -> str:
    return str(value) if str(value) in allowed else default


def clean_brief(body: dict, s: Settings, lib: Library) -> dict:
    """Validate the form. References keep their tags; new ones get the next free number per role."""
    output = _pick(body.get("output"), ("image", "video"), "image")
    aspects = VIDEO_ASPECTS if output == "video" else IMAGE_ASPECTS
    try:
        count = max(1, min(MAX_SHOTS, int(body.get("count") or 4)))
        seconds = int(body.get("seconds") or 10)
    except (TypeError, ValueError):
        raise FactoryError("Số lượng không hợp lệ") from None
    media = list_media(s)
    refs: list[dict] = []
    used: dict[str, set[int]] = {r: set() for r in ROLES}
    raw = [r for r in body.get("refs") or [] if isinstance(r, dict)]
    for r in raw:                                 # keep tags the user already sees
        m = _TAG.fullmatch(str(r.get("tag") or ""))
        role = str(r.get("role") or "")
        if m and role in ROLES and ROLES[role] == m.group(1):
            used[role].add(int(m.group(2)))
    for r in raw:
        role = str(r.get("role") or "")
        source = str(r.get("source") or "")
        rid = str(r.get("id") or "")
        if role not in ROLES or source not in ("media", "char"):
            continue
        if source == "media" and (rid not in media or media[rid].get("kind") != "image"):
            raise FactoryError("Một ảnh tham chiếu đã bị xoá, hãy thêm lại")
        if source == "char":
            try:
                char = lib.character(rid)
            except LookupError:
                raise FactoryError("Một nhân vật đã bị xoá, hãy chọn lại") from None
        tag = str(r.get("tag") or "")
        m = _TAG.fullmatch(tag)
        if not (m and ROLES[role] == m.group(1)):
            n = 1
            while n in used[role]:
                n += 1
            used[role].add(n)
            tag = f"{ROLES[role]}{n}"
        name = str(r.get("name") or "").strip()[:60]
        if source == "char" and not name:
            name = char["name"]
        note = str(r.get("note") or "").strip()[:300]
        if source == "char" and not note:
            note = str(char.get("description") or "")[:300]
        refs.append({"tag": tag, "role": role, "source": source, "id": rid, "name": name, "note": note})
        if role == "character" and kinds.normalize(r.get("subject")):
            refs[-1]["subject"] = kinds.normalize(r.get("subject"))   # user said: person / animal / object
    if len({r["tag"] for r in refs}) != len(refs):
        raise FactoryError("Hai tham chiếu trùng mã")
    if len(refs) > 20:
        raise FactoryError("Tối đa 20 tham chiếu")
    idea = str(body.get("idea") or "").strip()[:3000]
    if not idea and not refs:
        raise FactoryError("Hãy thêm ảnh tham chiếu hoặc viết ý tưởng")
    extra: dict = {"product": str(body.get("product") or "").strip()[:80],
                   "product_kind": _pick(body.get("product_kind"), tuple(adstory.PRODUCT_KINDS), ""),
                   "voice": str(body.get("voice") or "").strip()[:120]}
    if output == "video":   # one ad of `length` seconds = N clips of 10 s, each with a fixed beat
        try:
            length = int(body.get("length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length not in adstory.LENGTHS:
            length = min(adstory.LENGTHS, key=lambda x: abs(x - count * (seconds or 10)))
        count = min(MAX_SHOTS, adstory.shots_for(length))
        extra.update(length=length, beats=adstory.beats(count))
    return {
        **extra,
        "purpose": _pick(body.get("purpose"), tuple(k for k, *_ in PURPOSES), "san-pham"),
        "output": output, "idea": idea, "count": count,
        "text": _pick(body.get("text"), TEXT_MODES, "none"),
        "aspect": _pick(body.get("aspect"), aspects, aspects[0] if output == "video" else "1:1"),
        "style": _pick(body.get("style"), STYLES, "chan-thuc"),
        "seconds": seconds if seconds in VIDEO_SECONDS else 10,
        "brand": str(body.get("brand") or "").strip()[:80],
        "refs": refs,
    }


def new_campaign(s: Settings, brief: dict, title: str = "") -> dict:
    cid = new_id()
    label = dict((k, v) for k, v, _ in PURPOSES)[brief["purpose"]]
    data = {"id": cid, "created": time.time(), "title": title.strip()[:80] or
            (brief["idea"][:48] or label), **brief, "shots": [], "plan_status": "", "plan_error": None}
    return save(s, data)


# ---- reference files -----------------------------------------------------------
def ref_files(s: Settings, lib: Library, ref: dict) -> list[str]:
    if ref["source"] == "media":
        item = list_media(s).get(ref["id"])
        path = media_dir(s) / item["file"] if item else None
        return [str(path)] if path and path.is_file() else []
    try:
        char = lib.character(ref["id"])
    except LookupError:
        return []
    return face_refs(lib, char, FACES_PER_CHARACTER)


def ref_kind(lib: Library | None, ref: dict) -> str:
    """Person, animal or object for a character (NV) reference: the library character's kind,
    else guessed from the name and notes the user gave the upload ("Mèo Mun", "con mèo")."""
    if kinds.normalize(ref.get("subject")):
        return kinds.normalize(ref.get("subject"))
    if lib is not None and ref.get("source") == "char":
        try:
            return kinds.of(lib.character(ref["id"]))
        except LookupError:
            pass
    return kinds.guess(ref.get("name") or "", ref.get("note") or "")


def _thumb(src: Path, cache: Path) -> bytes | None:
    """Small JPEG for the planner to look at (vision): cheap and under every size limit."""
    dest = cache / f"{src.stem}-{int(src.stat().st_mtime)}.jpg"
    if not dest.is_file():
        cache.mkdir(parents=True, exist_ok=True)
        try:
            _ffmpeg(["-i", str(src), "-frames:v", "1", "-vf", "scale='min(512,iw)':-2", "-q:v", "4", str(dest)],
                    60, "ảnh xem trước")
        except (FactoryError, OSError):
            return None
    return dest.read_bytes() if dest.is_file() else None


# ---- planning ------------------------------------------------------------------
def _purpose(key: str) -> tuple[str, str]:
    for k, label, guide in PURPOSES:
        if k == key:
            return label, guide
    return PURPOSES[0][1], PURPOSES[0][2]


def plan_request(c: dict, shown: list[str]) -> str:
    label, guide = _purpose(c["purpose"])
    kind = "video clips" if c["output"] == "video" else "images"
    lines = [f"Purpose: {label}. {guide}",
             f"Output: {c['count']} {kind}, aspect {c['aspect']}, style: {STYLES[c['style']][1]}."]
    if c["output"] == "video":
        lines.append(f"Each clip is {c['seconds']} seconds: describe one continuous action with clear camera "
                     "movement (push-in, orbit, tracking, reveal), natural motion and a strong final frame. "
                     "No hard cuts inside a clip, calm readable pacing.")
        if c.get("beats"):
            lines += adstory.plan_lines(c)
    if c["text"] == "title" and c["output"] == "image":
        lines.append("Each shot carries one short Vietnamese headline (max 6 words, punchy, correct diacritics, "
                     "speaking to the insight) in field 'headline'. The studio prints it on the picture "
                     "afterwards, so the picture itself has NO text: keep the lower third calm for it.")
    else:
        lines.append("No text in the image: leave 'headline' empty.")
    lines.append("Framing of each shot (mandatory, in this order; start each prompt with it):")
    for n in range(c["count"]):
        _, framing, people = FRAMES[frame_for(c, n)]
        lines.append(f"- Shot {n + 1}: {framing}" + ("" if people else " (no people, no NV tags)"))
    if c.get("brand"):
        lines.append(f"Brand: {c['brand']}.")
    lines.append("Brief / idea: " + (c["idea"] or "(none: infer the best campaign from the references)"))
    if c["refs"]:
        lines.append("References (images attached in this order: " + (", ".join(shown) or "none") + "):")
        for r in c["refs"]:
            role = {"character": "character (keep the exact face)", "product": "product (keep exact shape, "
                    "colours, logo and label)", "place": "location"}[r["role"]]
            if r["role"] == "character" and (k := ref_kind(None, r)) != kinds.HUMAN:
                role = ("animal character, NOT a person (keep the exact species, breed, fur colours and markings; "
                        "it moves and behaves like a real animal, never humanised)" if k == kinds.ANIMAL else
                        "object character, NOT a person (keep exact shape, colours, material; no face or limbs)")
            lines.append(f"- {r['tag']}: {role}" + (f", name: {r['name']}" if r["name"] else "")
                         + (f", notes: {r['note']}" if r["note"] else ""))
        lines.append("Use the references that fit each shot; products should appear in most product shots, "
                     "a character only where a person helps the shot.")
    if not (c["output"] == "video" and c.get("beats")):   # a video ad already said what to return
        lines.append(
            f'Return JSON: {{"shots": [{{"title": "3-6 words Vietnamese", "prompt": "...", "refs": ["NV1", "SP1"], '
            f'"headline": ""}}]}} with exactly {c["count"]} shots.')
    return "\n".join(lines)


def _json_block(text: str) -> object:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```\w*\s*|\s*```$", "", text)
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        raise ValueError("no json")
    return json.JSONDecoder().raw_decode(text[start:])[0]


def parse_plan(text: str, c: dict) -> list[dict]:
    data = _json_block(text)
    items = data.get("shots") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError("no shots")
    if isinstance(data, dict) and c.get("beats"):
        for field, size in (("continuity", 400), ("hook_text", 60), ("cta_text", 60)):
            c[field] = str(data.get(field) or "").strip()[:size]
    tags = {r["tag"] for r in c["refs"]}
    shots = []
    for item in items[:c["count"]]:
        if not isinstance(item, dict) or not str(item.get("prompt") or "").strip():
            continue
        prompt = str(item["prompt"]).strip()[:1500]
        wanted = [str(t).replace(" ", "") for t in item.get("refs") or []]
        wanted += [f"{a}{b}" for a, b in _TAG.findall(prompt)]
        frame = frame_for(c, len(shots))
        people = FRAMES[frame][2]
        refs = [t for t in dict.fromkeys(wanted) if t in tags and (people or not t.startswith("NV"))]
        shot = _shot(len(shots) + 1, str(item.get("title") or "").strip()[:60], prompt, refs,
                     str(item.get("headline") or "").strip()[:80] if c["text"] == "title" else "")
        shot["frame"] = frame
        if c.get("beats"):
            _ad_fields(shot, item, c, len(shots), tags)
        shots.append(shot)
    if not shots:
        raise ValueError("empty plan")
    return shots


def _ad_fields(shot: dict, item: dict, c: dict, n: int, tags: set[str]) -> None:
    """beat (fixed by position), the one spoken line and who says it (a tag in the shot or the narrator)."""
    shot["beat"] = c["beats"][n % len(c["beats"])]
    shot["line"] = str(item.get("line") or "").strip()[:200]
    speaker = str(item.get("speaker") or "").replace(" ", "")
    shot["speaker"] = speaker if speaker == adstory.NARRATOR or (speaker in tags and speaker in shot["refs"]) else (
        adstory.NARRATOR if shot["line"] else "")


def _shot(n: int, title: str, prompt: str, refs: list[str], headline: str = "") -> dict:
    return {"key": f"a{n:02d}-{secrets.token_hex(2)}", "title": title or f"Cảnh {n}", "prompt": prompt,
            "refs": refs, "headline": headline, "status": "draft", "file": None, "error": None}


FALLBACK_ANGLES = (
    "cận cảnh chính diện, ánh sáng mềm", "góc 3/4 có chiều sâu, hậu cảnh mờ", "toàn cảnh trong bối cảnh sử dụng",
    "chi tiết cận macro chất liệu", "góc từ trên xuống, bố cục gọn", "khoảnh khắc tự nhiên đang sử dụng",
    "bố cục tối giản, nhiều khoảng trống", "góc thấp tôn dáng, ánh sáng ven",
)


def fallback_plan(c: dict) -> list[dict]:
    """No writer answered: still give N distinct, usable shots built from the brief."""
    idea = c["idea"] or _purpose(c["purpose"])[0]
    shots = []
    for i in range(c["count"]):
        frame = frame_for(c, i)
        title, framing, people = FRAMES[frame]
        tags = [r["tag"] for r in c["refs"] if people or r["role"] != "character"]
        subject = " cùng ".join(tags) if tags else "chủ thể chính"
        shot = _shot(i + 1, title, f"{framing.capitalize()}. {idea}. {subject}.", tags)
        shot["frame"] = frame
        if c.get("beats"):
            shot.update(beat=c["beats"][i % len(c["beats"])], line="", speaker="")
            shot["title"] = adstory.BEATS[shot["beat"]][0]
        shots.append(shot)
    return shots


def plan(s: Settings, lib: Library, client: MuseClient, c: dict) -> list[dict]:
    """Ask the writer (Claude when it has a key, else Muse) for the shot list; it looks at the references."""
    images: list[tuple[str, bytes]] = []
    shown: list[str] = []
    cache = folder(s, c["id"]) / ".thumbs"
    for r in c["refs"][:8]:
        files = ref_files(s, lib, r)
        data = _thumb(Path(files[0]), cache) if files else None
        if data:
            images.append(("image/jpeg", data))
            shown.append(r["tag"])
    kind = "video clips" if c["output"] == "video" else "images"
    request = plan_request(c, shown)
    try:
        return parse_plan(client.chat(request, SYSTEM.format(kind=kind), images=images or None), c)
    except (ApiError, FactoryError, ValueError, json.JSONDecodeError):
        if not images:
            raise
    # some writers refuse pictures: plan from the text descriptions alone
    return parse_plan(client.chat(request, SYSTEM.format(kind=kind)), c)


# ---- prompts -----------------------------------------------------------------
def shot_prompt(s: Settings, lib: Library, c: dict, shot: dict) -> tuple[str, list[str]]:
    """Shot text with tags turned into [图N] tokens + the reference files in token order."""
    by_tag = {r["tag"]: r for r in c["refs"]}
    frame = FRAMES.get(shot.get("frame") or "")
    if frame and not frame[2]:  # a no-people framing never gets a face reference
        by_tag = {t: r for t, r in by_tag.items() if r["role"] != "character"}
    tags = [t for t in shot.get("refs") or [] if t in by_tag]
    tags += [f"{a}{b}" for a, b in _TAG.findall(shot["prompt"]) if f"{a}{b}" in by_tag and f"{a}{b}" not in tags]
    if c.get("beats"):   # a long ad never loses its product or its place between clips
        keep = ({"product"} if shot.get("beat") not in ("insight", "problem") else set()) | (
            {"place"} if not frame or frame[2] else set())
        tags += [t for t, r in by_tag.items() if r["role"] in keep and t not in tags]
    first = ("product", "character", "place") if shot.get("beat") in adstory.PRODUCT_FIRST else ROLE_ORDER
    tags.sort(key=lambda t: first.index(by_tag[t]["role"]))   # product shots open on the product hero photo
    files: list[str] = []
    tokens: dict[str, str] = {}
    locks: list[str] = []
    for tag in tags:
        ref = by_tag[tag]
        paths = ref_files(s, lib, ref)[:max(0, MAX_REFS - len(files))]
        if not paths:
            continue
        start = len(files) + 1
        files += paths
        tok = "".join(f"[图{n}]" for n in range(start, start + len(paths)))
        label = ref["name"] or {"character": "nhân vật", "product": "sản phẩm", "place": "bối cảnh"}[ref["role"]]
        tokens[tag] = f"{label} {tok}"
        kind = ref_kind(lib, ref) if ref["role"] == "character" else ""
        if kind == kinds.ANIMAL:
            locks.append(f"{label} là con vật (không phải người), đúng loài, giống, màu lông, hoa văn như {tok}, "
                         f"cử động như con vật thật, không mặc đồ, không đứng hai chân như người")
        elif kind == kinds.OBJECT:
            locks.append(f"{label} là đồ vật (không phải người), giữ đúng hình dáng, màu, chất liệu như {tok}, "
                         f"không mọc tay chân hay mặt")
        elif ref["role"] == "character":
            locks.append(f"{label} giữ đúng gương mặt, kiểu tóc, vóc dáng như {tok}")
        elif ref["role"] == "product":
            locks.append(f"{label} giữ đúng hình dáng, màu sắc, logo và chữ trên bao bì như {tok}")
        else:
            locks.append(f"bối cảnh đúng như {tok}")
    names = {r["tag"]: r["name"] for r in c["refs"]}
    body = _TAG.sub(lambda m: tokens.get(f"{m.group(1)}{m.group(2)}", names.get(
        f"{m.group(1)}{m.group(2)}") or ""), shot["prompt"])
    parts = [f"KHUNG HÌNH: {frame[1]}." if frame else "", body.strip().rstrip(".") + "."]
    if locks:
        parts.append("Tham chiếu: " + "; ".join(locks) + ".")
    parts.append(f"Phong cách: {STYLES[c['style']][1]}.")
    if c["output"] == "image":
        parts.append(f"Khung hình {c['aspect']}, bố cục chuyên nghiệp, sắc nét, không méo tay chân hay khuôn mặt.")
        if c["text"] == "title" and shot.get("headline"):  # the studio prints the headline afterwards
            parts.append("Chừa phần dưới khung yên tĩnh, ít chi tiết để đặt tiêu đề.")
        parts.append("Không chèn chữ, biển hiệu, logo hay watermark nào ngoài chữ có sẵn trên sản phẩm.")
    else:
        parts.append("Chuyển động mượt, máy quay ổn định, nhịp chậm rãi dễ xem, không cắt cảnh đột ngột, "
                     "giải phẫu tay chân và khuôn mặt tự nhiên.")
        if c.get("beats"):
            parts += adstory.prompt_lines(c, shot, set(tokens))
    if c.get("brand"):
        parts.append(f"Thương hiệu: {c['brand']}.")
    return " ".join(p for p in parts if p), files


# ---- headline printed on the picture (correct Vietnamese, unlike text drawn by the model) ------
TITLED = "-tieu-de-"


def raw_name(name: str, base: Path) -> str:
    """The untitled picture behind a titled one (names are <raw stem>-tieu-de-<hash>.jpg)."""
    if TITLED not in name:
        return name
    stem = name.split(TITLED)[0]
    return next((f"{stem}{ext}" for ext in (".webp", ".png", ".jpg", ".jpeg") if (base / f"{stem}{ext}").is_file()),
                name)


def _lines(text: str) -> list[str]:
    """One line, or two balanced ones broken after punctuation when possible (never inside a phrase
    like "đầu óc")."""
    words = text.split()
    if len(text) <= 18 or len(words) < 2:
        return [text]
    gap = lambda i: abs(len(" ".join(words[:i])) - len(" ".join(words[i:])))  # noqa: E731
    pauses = [i for i in range(1, len(words)) if words[i - 1][-1] in ",;:.!?–-" and gap(i) <= len(text) * 0.6]
    best = min(pauses or range(1, len(words)), key=gap)
    return [" ".join(words[:best]), " ".join(words[best:])]


def add_title(src: Path, headline: str) -> Path:
    """Print the headline on a copy of the picture: bold white type over a soft dark fade at the bottom."""
    import hashlib
    dest = src.with_name(f"{src.stem}{TITLED}{hashlib.sha1(headline.encode()).hexdigest()[:6]}.jpg")
    if dest.is_file():
        return dest
    font = _font()
    if not font:
        return src
    lines = _lines(headline.strip())
    longest = max(len(x) for x in lines)
    work = src.parent
    fontfile = font.replace("\\", "/").replace(":", "\\:")
    size = f"min(h*0.075\\,w*1.55/{longest})"
    shade = "(1-0.75*max(0\\,(Y-H*0.5)/(H*0.5)))"   # 0 % at mid height -> 75 % darker at the bottom
    fade = f"format=rgb24,geq=r='r(X\\,Y)*{shade}':g='g(X\\,Y)*{shade}':b='b(X\\,Y)*{shade}'"
    filters = [fade]
    for i, line in enumerate(lines):
        (work / f".title{i}.txt").write_text(line, encoding="utf-8", newline="")
        row = len(lines) - i  # 1 = last line
        filters.append(f"drawtext=fontfile='{fontfile}':textfile=.title{i}.txt:expansion=none:fontsize={size}:"
                       f"fontcolor=white:borderw=2:bordercolor=black@0.35:shadowcolor=black@0.55:shadowx=0:shadowy=3:x=(w-text_w)/2:"
                       f"y=h*0.95-{row}*text_h*1.3")
    try:
        _ffmpeg(["-i", src.name, "-vf", ",".join(filters), "-q:v", "2", dest.name], 120, "in tiêu đề", cwd=work)
    finally:
        for i in range(len(lines)):
            (work / f".title{i}.txt").unlink(missing_ok=True)
    return dest


def retitle(s: Settings, c: dict) -> bool:
    """Bring every drawn picture's printed headline in line with the shot (after edits). No Muse call."""
    changed = False
    base = folder(s, c["id"])
    for shot in c.get("shots") or []:
        if not shot.get("file") or c.get("output") != "image":
            continue
        raw = raw_name(shot["file"], base)
        if not (base / raw).is_file():
            continue
        want = raw
        if c.get("text") == "title" and shot.get("headline"):
            want = add_title(base / raw, shot["headline"]).name
        if want != shot["file"]:
            shot["file"], changed = want, True
    return changed


# ---- rendering -----------------------------------------------------------------
IMAGE_TRIES = 3          # prompt versions: the original + softened ones after a refusal
IMAGE_WAIT = 1500.0      # give up on one picture after this long (it may queue behind film clips)


def render_image(s: Settings, lib: Library, client: MuseClient, c: dict, shot: dict,
                 poll: Callable[[float], object] = time.sleep, timeout: float = IMAGE_WAIT) -> str:
    """One picture. A refusal gets a softer prompt; a busy, full or slow server is waited out while
    the SAME task keeps being polled (the idempotency key makes a re-sent request reuse it), so a
    network hiccup never queues the picture twice."""
    prompt, files = shot_prompt(s, lib, c, shot)
    dest = folder(s, c["id"]) / f"{shot['key']}-{int(time.time())}.webp"
    refs = [reference_for_api(p, dest.parent) for p in files]
    run = f"qc-{c['id']}-{shot['key']}-{int(time.time())}"
    deadline = time.time() + timeout
    text, soft, task, waits = prompt, 0, "", 0
    while True:
        try:
            if not task:
                task = client.create_image(text, refs, c["aspect"], idempotency=f"{run}-{soft}")
            res = client.get_image(task)
            status = res.get("status")
            if status == "completed":
                url = ((res.get("data") or [{}])[0]).get("url")
                if not url:
                    raise FactoryError("Muse không trả ảnh")
                client.download(url, dest)
                break
            if status == "failed":
                raise FactoryError(str(res.get("error") or "Muse không vẽ được"))
            if time.time() > deadline:
                raise FactoryError("Quá lâu chưa vẽ xong, bấm Thử lại sau")
            poll(4)
        except (ApiError, FactoryError) as exc:
            if is_refusal(str(exc)) and soft < IMAGE_TRIES - 1:
                soft += 1
                text, task = soften(prompt, soft - 1, getattr(client, "chat", None)), ""
                continue
            busy = isinstance(exc, ApiError) and (exc.status == 429 or is_transient(exc))
            if not busy or time.time() > deadline:
                raise FactoryError(str(exc)) from None
            waits += 1
            poll(min(60, 10 * waits))   # Muse busy with film clips or a full queue: wait our turn
    if c.get("text") == "title" and shot.get("headline"):
        try:
            return add_title(dest, shot["headline"]).name
        except FactoryError:
            return dest.name  # an untitled picture beats no picture
    return dest.name


def batch_name(cid: str) -> str:
    return f"qc-{cid}"


def video_specs(s: Settings, lib: Library, c: dict, keys: list[str] | None = None) -> list[JobSpec]:
    specs = []
    for n, shot in enumerate(c.get("shots") or [], start=1):
        if keys and shot["key"] not in keys:
            continue
        prompt, files = shot_prompt(s, lib, c, shot)
        specs.append(JobSpec(job_id=shot["key"], prompt=prompt, aspect=c["aspect"], duration=c["seconds"],
                             images=tuple(files), order=n))
    if not specs:
        raise FactoryError("Chưa có cảnh nào để dựng")
    return specs


def clean_shots(c: dict, items: object) -> list[dict]:
    """Edited shot list from the browser: keep keys, results and status of shots that did not change."""
    if not isinstance(items, list):
        raise FactoryError("Danh sách cảnh không hợp lệ")
    old = {sh["key"]: sh for sh in c.get("shots") or []}
    tags = {r["tag"] for r in c["refs"]}
    out = []
    for n, item in enumerate(items[:MAX_SHOTS], start=1):
        if not isinstance(item, dict):
            continue
        prompt = str(item.get("prompt") or "").strip()[:1500]
        if not prompt:
            continue
        prev = old.get(str(item.get("key") or ""))
        shot = dict(prev) if prev else _shot(n, "", prompt, [])
        shot.update(title=str(item.get("title") or shot["title"]).strip()[:60] or f"Cảnh {n}",
                    prompt=prompt, headline=str(item.get("headline") or "").strip()[:80],
                    refs=[t for t in dict.fromkeys(str(t) for t in item.get("refs") or []) if t in tags])
        if c.get("beats"):
            if str(item.get("beat") or "") in adstory.BEATS:
                shot["beat"] = item["beat"]
            shot["line"] = str(item.get("line") if "line" in item else shot.get("line") or "").strip()[:200]
            speaker = str(item.get("speaker") if "speaker" in item else shot.get("speaker") or "")
            shot["speaker"] = speaker if speaker == adstory.NARRATOR or speaker in tags else ""
        out.append(shot)
    return out
