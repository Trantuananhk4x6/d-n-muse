"""Film production: film records, shot prompts (modules + face/voice locks), storyboard
keyframes, takes, and post-production of finished episodes and the full film."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path
from typing import Callable

from . import identity, kinds, scoring, stills
from .characters import FACE_REFS, face_refs, image_count, lock_block, voice_ref
from .client import ApiError, MuseClient, reference_for_api
from .errors import FactoryError
from .faces import Detector, frame_rect
from .jobs import ASPECTS, JobSpec
from .library import Library, new_id
from .media import TAIL_SECONDS, assemble, concat_files, finish_video, write_srt
from .samples import SampleLibrary
from .store import DONE, JobRow
from .writer import GENRES
from .voicematch import match_clips

MAX_EPISODES = 60
MAX_SCENES = 30
SCENES_PER_EPISODE = 12   # 12 x 10 s = 2-minute episodes
FULL_FILM = "tron-bo"
MAX_TAKES = 4

STYLES = {
    "dien-anh": "Điện ảnh chân thực, ánh sáng tự nhiên, độ sâu trường ảnh nông, màu phim ấm",
    "phim-ngan-doc": "Phim ngắn dọc kiểu drama mạng xã hội, cận mặt nhiều, cảm xúc rõ, nhịp nhanh",
    "hoat-hinh-3d": "Hoạt hình 3D phong cách Pixar, màu tươi, ánh sáng mềm",
    "anime": "Anime Nhật, nét vẽ sạch, màu tươi sáng, bố cục điện ảnh",
    "co-trang": "Cổ trang Á Đông, trang phục truyền thống, ánh nến, khung cảnh cung đình",
    "quang-cao": "Quảng cáo thương mại cao cấp, studio sạch, ánh sáng hoàn hảo",
}
# one colour grade per film keeps every clip looking like the same movie
GRADES = {
    "dien-anh": "màu điện ảnh teal-orange nhẹ, tương phản mềm, da người ấm tự nhiên, hình sạch không nhiễu hạt",
    "phim-ngan-doc": "màu tươi sáng sạch, da người hồng hào, tương phản vừa, độ nét cao",
    "hoat-hinh-3d": "màu hoạt hình 3D tươi, ánh sáng mềm, bóng đổ dịu",
    "anime": "màu anime sáng, viền rõ, bầu trời xanh trong",
    "co-trang": "màu cổ trang trầm ấm, vàng nến và đỏ son, tương phản sâu",
    "quang-cao": "màu quảng cáo cao cấp, trắng sạch, sản phẩm sáng nổi bật, phản chiếu tinh tế",
}
POST_DEFAULTS = {"transition": "auto", "subtitles": "burn", "title_card": True, "upscale": True,  # 1080p by default
                 "music": None, "music_db": -20, "look": "dien-anh"}   # media.LOOKS: one grade for the film
SMOOTH = ("CHUYỂN ĐỘNG: một hành động chính diễn trọn từ đầu đến cuối clip, kết ở một nhịp tự nhiên (ánh nhìn, "
          "phản ứng, đặt đồ vật xuống); máy chuyển động đều và liên tục từ khung đầu đến khung cuối.")
ANATOMY = ("GIẢI PHẪU VÀ TRANG PHỤC: mỗi người đúng 2 tay, 2 chân, bàn tay 5 ngón, cơ thể tách bạch với người bên "
           "cạnh, tay cầm đồ vật tự nhiên. Quần áo là vải thật có nếp nhăn, đường may, rủ theo trọng lực và chuyển "
           "động theo cơ thể.")
REAL_SKIN = "Người thật quay bằng máy điện ảnh: da có lỗ chân lông, tóc từng sợi, bề mặt da tự nhiên."
MAX_REFS = 10         # muse2api accepts at most 10 reference files per job (images + audio + video)
MAX_CHAIN = 4         # after this many chained shots, re-anchor faces on the character photos
EDIT_VERSION = 7      # bump when the editing recipe changes so finished episodes re-assemble
NO_TEXT = "RÀNG BUỘC: không chèn chữ, phụ đề hay logo lên hình; không đổi mặt nhân vật."
NO_TEXT_AD = ("RÀNG BUỘC: không chèn chữ hay phụ đề lên hình (chữ in sẵn trên bao bì sản phẩm giữ nguyên); "
              "không đổi mặt nhân vật; không làm méo sản phẩm.")
# facial micro-expressions for close shots: mood keywords -> three concrete, drawable expressions
EXPRESSIONS: dict[str, tuple[tuple[str, ...], tuple[str, str, str]]] = {
    "vui": (("vui", "hạnh phúc", "phấn khởi", "hào hứng"),
            ("khoé mắt nheo lại, má nâng lên khi cười", "môi mím cười rồi bật cười thành tiếng",
             "mắt sáng lên, lông mày nhướn nhẹ")),
    "buồn": (("buồn", "đau lòng", "đau đớn", "tuyệt vọng", "cô đơn", "chia ly"),
             ("khoé môi trễ xuống, cằm khẽ run", "mắt đỏ hoe, ngân ngấn nước nhưng chưa rơi",
              "ánh mắt cụp xuống, hít một hơi nặng nề")),
    "giận": (("giận", "tức", "phẫn nộ", "căm"),
             ("hàm nghiến chặt, cơ má giật nhẹ", "lông mày chau sát, cánh mũi phập phồng",
              "mắt nheo lại, nhìn chằm chằm không chớp")),
    "sợ": (("sợ", "hoảng", "kinh hãi", "rùng rợn"),
           ("mắt mở to, đồng tử co lại, hơi thở gấp", "môi hé run, nuốt khan",
            "đầu lùi nhẹ ra sau, mắt đảo nhanh")),
    "ngạc nhiên": (("ngạc nhiên", "bất ngờ", "sững sờ", "sốc", "choáng"),
                   ("lông mày nhướn cao, miệng hé mở", "chớp mắt hai lần liên tiếp, người khựng lại",
                    "mắt mở to rồi nheo lại dò xét")),
    "xấu hổ": (("xấu hổ", "ngượng", "bẽ mặt", "thẹn"),
               ("má ửng đỏ, ánh mắt lảng sang bên", "cúi mặt, cắn nhẹ môi dưới",
                "cười gượng, đưa tay vén tóc")),
    "ghen": (("ghen", "đố kỵ"),
             ("liếc xéo, khoé môi nhếch lệch", "mím chặt môi, ánh mắt bám theo người kia",
              "cười nhạt, mắt không cười")),
    "hối hận": (("hối hận", "ân hận", "day dứt", "có lỗi"),
                ("nhắm mắt, nhíu mày, thở dài", "ánh mắt nhìn xa xăm, môi mấp máy không thành lời",
                 "đưa tay che miệng, mắt rưng rưng")),
    "quyết tâm": (("quyết tâm", "kiên định", "quyết liệt", "báo thù"),
                  ("cằm nâng nhẹ, ánh mắt nhìn thẳng không chớp", "hít sâu, môi mím thành một đường",
                   "lông mày hạ thấp, ánh mắt sắc lại")),
    "yêu thương": (("yêu thương", "trìu mến", "ngọt ngào", "lãng mạn", "ấm áp"),
                   ("ánh mắt dịu lại, nụ cười mỉm ở khoé môi", "nhìn người kia lâu, chớp mắt chậm",
                    "nghiêng đầu nhẹ, mắt cười")),
    "lo lắng": (("lo lắng", "bồn chồn", "căng thẳng", "hồi hộp"),
                ("nhíu mày, cắn môi dưới", "mắt đảo qua lại, nuốt khan",
                 "khẽ chau mày, ngón tay bấu vào nhau")),
    "nhẹ nhõm": (("nhẹ nhõm", "an tâm", "thở phào"),
                 ("vai buông lỏng, thở ra một hơi dài", "nhắm mắt một nhịp rồi mỉm cười",
                  "nét mặt giãn ra, lông mày hạ xuống")),
}


def expression(scene: dict) -> str:
    """One micro-expression for a close shot whose mood names an emotion; picked from the
    scene id so the prompt (and its spec_hash) stays the same on every run."""
    size = (scene.get("size") or "").lower()
    if not ("cận" in size or "đặc tả" in size) or "đồ vật" in size:
        return ""
    mood = (scene.get("mood") or "").lower()
    hits = [(m.start(), faces) for words, faces in EXPRESSIONS.values() for w in words
            if (m := re.search(rf"(?<!\w){re.escape(w)}(?!\w)", mood))]
    if not hits:
        return ""
    faces = min(hits, key=lambda h: h[0])[1]
    seed = str(scene.get("id") or scene.get("shot") or "")
    return faces[int(hashlib.sha256(seed.encode()).hexdigest(), 16) % len(faces)]


def animal_expression(scene: dict) -> str:
    """Body language for an animal close-up: ears, tail, posture instead of a human face."""
    size = (scene.get("size") or "").lower()
    if not ("cận" in size or "đặc tả" in size):
        return ""
    mood = (scene.get("mood") or "").lower()
    hits = [(m.start(), key) for key, (words, _faces) in EXPRESSIONS.items() if key in kinds.ANIMAL_CUES
            for w in words if (m := re.search(rf"(?<!\w){re.escape(w)}(?!\w)", mood))]
    return kinds.ANIMAL_CUES[min(hits)[1]] if hits else ""


SCENE_SECONDS = 9.7       # a 10 s clip after frozen-frame trims and the 0.3 s cross-dissolve
MB_PER_SCENE = 5          # Muse 720p clip on disk (normalised copy + finals roughly double it)
FREE_RENDERS_PER_WEEK = 35


def plan_length(minutes: float, episode_minutes: float = 2.0) -> tuple[int, int]:
    """Target film length + wanted episode length -> (episodes, scenes per episode).
    Every scene is one ~10 s Muse clip. Episodes are balanced (no tiny last episode);
    past 60 episodes they grow instead (max 30 scenes = 5 min each, so 5 h in total)."""
    total = min(MAX_EPISODES * MAX_SCENES, max(2, round(float(minutes) * 6)))
    per = min(MAX_SCENES, max(2, round(float(episode_minutes) * 6)))
    if total <= per:
        return 1, total
    episodes = min(MAX_EPISODES, math.ceil(total / per))
    return episodes, min(MAX_SCENES, math.ceil(total / episodes))


def scene_counts(total: int, episodes: int) -> list[int]:
    """Spread exactly `total` scenes over the episodes: 78 over 7 -> [12, 11, 11, 11, 11, 11, 11]."""
    episodes = max(1, episodes)
    base, extra = divmod(max(total, episodes), episodes)
    return [base + (1 if i < extra else 0) for i in range(episodes)]


def episode_target(film: dict, ep: int) -> int:
    counts = film.get("scene_counts") or []
    return int(counts[ep - 1]) if 0 < ep <= len(counts) else int(film["scenes_per_episode"])


def film_plan(film: dict) -> dict:
    """What a film costs: clips to render, screen time, disk, Muse quota (Free plan)."""
    written = sum(len(e["scenes"]) for e in film.get("episodes") or [])
    takes = sum(len(s.get("takes") or []) for e in film.get("episodes") or [] for s in e["scenes"])
    scenes = written or sum(film.get("scene_counts") or []) or film["episodes_planned"] * film["scenes_per_episode"]
    renders = scenes + takes
    return {"scenes": scenes, "renders": renders, "episodes": len(film.get("episodes") or []) or film["episodes_planned"],
            "minutes": round(scenes * SCENE_SECONDS / 60, 1), "disk_mb": renders * MB_PER_SCENE * 2,
            "free_weeks": math.ceil(renders / FREE_RENDERS_PER_WEEK), "written": bool(written)}


def _clamp(value: object, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(value)))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def new_film(lib: Library, body: dict) -> dict:
    title = str(body.get("title") or "").strip()
    if not title:
        raise FactoryError("Phim cần có tên")
    aspect = str(body.get("aspect") or "9:16")
    if aspect not in ASPECTS:
        raise FactoryError("Khung hình không hợp lệ")
    cast = [c for c in (body.get("cast") or []) if isinstance(c, str)]
    for cid in cast:
        lib.character(cid)  # raises LookupError if missing
    style_key = str(body.get("style") or "dien-anh")
    episodes, scenes = body.get("episodes"), body.get("scenes")
    split = str(body.get("split") or ("custom" if not body.get("minutes") else "auto"))
    episode_minutes = body.get("episode_minutes") or {"ep1": 1, "ep2": 2, "ep3": 3, "ep5": 5}.get(split, 2)
    counts: list[int] = []
    total = 0
    if body.get("minutes") and split != "custom":
        try:
            episodes, scenes = plan_length(float(body["minutes"]), float(episode_minutes))
            total = min(MAX_EPISODES * MAX_SCENES, max(2, round(float(body["minutes"]) * 6)))
        except (TypeError, ValueError):
            raise FactoryError("Thời lượng không hợp lệ") from None
        counts = scene_counts(total, episodes)
    genre = str(body.get("genre") or "")
    brief = None
    if body.get("kind") == "ad":
        from .ads import clean_brief, scenes_for
        brief = clean_brief(body.get("ad") or body)
        episodes, scenes, counts, total = brief["variants"], scenes_for(brief["seconds"]), [], 0
        style_key, split = str(body.get("style") or "quang-cao"), "custom"
        # 1:1 is common for feed ads; films only allow 9:16 / 16:9 in the form but the API accepts all
    return lib.save_film({
        "id": new_id(), "title": title[:80], "idea": str(body.get("idea") or "").strip()[:3000],
        "genre": genre if genre in GENRES else "",
        "style": style_key if style_key in STYLES else "dien-anh",
        "style_note": str(body.get("style_note") or "").strip()[:300],
        "aspect": aspect,
        "episodes_planned": _clamp(episodes, 1, MAX_EPISODES, 1),
        "scenes_per_episode": _clamp(scenes, 2, MAX_SCENES, 6),
        "scene_counts": counts, "episode_minutes": float(episode_minutes),
        "split": split if split in ("auto", "ep1", "ep2", "ep3", "ep5", "custom") else "auto",
        "target_scenes": total or None,
        "cast": cast, "chain": bool(body.get("chain", True)),
        # chained scenes also get the previous scene's last seconds as a motion reference
        "chain_tail": bool(body.get("chain", True)) and bool(body.get("chain_tail", True)),
        "sample_folder": str(body.get("sample_folder") or "") or None,
        # scene k copies shot k of the sample folder (camera, framing, motion, timing)
        "follow_samples": bool(body.get("follow_samples")) and bool(body.get("sample_folder")),
        "auto_render": bool(body.get("auto_render", True)),   # start rendering when the script is done
        "post": dict(POST_DEFAULTS, title_card=False, cta_card=True) if brief else dict(POST_DEFAULTS),
        "kind": "ad" if brief else "film", "ad": brief,
        "script_status": "idle", "script_error": None, "script_step": "", "episodes": [],
        "keyframe_status": "", "created": time.time(),
    })


def style_text(film: dict) -> str:
    base = STYLES.get(film.get("style") or "", STYLES["dien-anh"])
    return f"{base}. {film['style_note']}" if film.get("style_note") else base


def ensure_scene_ids(lib: Library, film: dict) -> dict:
    """Older films had positional scenes; give every scene a stable id once."""
    if all(s.get("id") for e in film.get("episodes") or [] for s in e["scenes"]):
        return film
    from .writer import scene_id
    with lib.lock:  # only add ids: never touch script_status / episodes_planned here
        fresh = lib.film(film["id"])
        for ep in fresh.get("episodes") or []:
            for scene in ep["scenes"]:
                scene.setdefault("id", scene_id())
                if not scene["id"]:
                    scene["id"] = scene_id()
        return lib.save_film(fresh)


def find_scene(film: dict, sid: str) -> tuple[int, int, dict]:
    for e, ep in enumerate(film.get("episodes") or []):
        for s, scene in enumerate(ep["scenes"]):
            if scene.get("id") == sid:
                return e, s, scene
    raise LookupError(sid)


def base_job(e_no: int, scene: dict) -> str:
    return f"t{e_no:02d}-{scene['id']}"


# ---- shot prompt -------------------------------------------------------------------
def shot_prompt(lib: Library, film: dict, scene: dict, chars: dict[str, dict], *, keyframe: Path | None,
                chain: bool, style_note: str = "", style_clip: str | None = None,
                for_image: bool = False, follow: bool = False, prev: dict | None = None) -> tuple[str, list[str]]:
    """Modular prompt (style / location / action / camera / mood / locks) and its references,
    hard constraints in a last paragraph of their own. Image tokens: [图1] is the keyframe or the
    previous scene's last frame (runner inserts it), then faces; [音频1] the speaker's voice;
    [视频1] a style sample. With a start image, CẢNH describes only the motion from it."""
    images: list[str] = []
    lines = [f"PHONG CÁCH: {style_text(film)}." + (f" {style_note}" if style_note else "")]
    offset = 0  # image tokens already reserved before the faces
    tail = ""   # chained: sentence about the previous scene's tail clip (a video reference)
    if keyframe and not for_image:
        images.append(str(keyframe))
        lines.append("KHUNG MỞ ĐẦU: [图1] là khung hình đầu tiên đã duyệt; giữ nguyên người và cảnh trong đó, "
                     "chỉ thêm chuyển động.")
        offset = 1
    elif chain and not for_image:
        end = (prev or {}).get("end_state") or ""
        if film.get("chain_tail"):   # the runner appends the previous scene's tail as the last video
            tok = f"[视频{2 if style_clip else 1}]"
            tail = (f" ⟪{tok} là {TAIL_SECONDS:g} giây cuối của cảnh trước, chỉ để nối chuyển động: tiếp tục "
                    f"đúng hướng, tốc độ và nhịp chuyển động của nhân vật và máy quay trong {tok}; không lặp lại "
                    f"đoạn đó, cảnh mới bắt đầu ngay sau khung cuối của {tok}.⟫")
        lines.append("⟦LIỀN MẠCH: [图1] là khung hình cuối của cảnh trước. Khung đầu tiên trùng khớp [图1] (góc máy, "
                     "cỡ cảnh, ống kính, vị trí nhân vật, ánh sáng, màu); máy tiếp tục chuyển động đang dở cùng tốc "
                     "độ, như một cú máy liền không cắt." + (f" Bắt đầu đúng từ trạng thái cuối cảnh trước: {end}."
                                                             if end else "") + tail + "⟧")
        offset = 1  # the runner inserts that frame in front of the faces
    cast_at = len(lines)   # who is who ([图N] per person) goes first: references bind best when named early
    if scene.get("location"):
        lines.append(f"BỐI CẢNH: {scene['location']}.")
    motion = "Từ khoảnh khắc trong [图1], chuyển động bắt đầu: "   # I2V: describe only what the frame lacks
    shot = scene["shot"].rstrip()
    shot += "" if shot.endswith((".", "!", "?", "…")) else "."   # never run into the next label
    if keyframe and not for_image:
        lines.append(f"CẢNH: {motion}{shot}")
    elif chain and not for_image:
        lines.append(f"CẢNH: ⟦{motion}⟧{shot}")    # plain "CẢNH: shot" when the frame is missing
    else:
        lines.append(f"CẢNH: {shot}")
    shot_at = len(lines) - 1
    camera = f"MÁY QUAY (đạo diễn hình ảnh chuyên nghiệp): {scene.get('size') or 'trung cảnh'}"
    if scene.get("lens"):
        camera += f", ống kính {scene['lens']}"
    camera += f", {scene.get('camera') or 'máy tĩnh'}"
    if scene.get("camera_note"):
        camera += f" ({scene['camera_note']})"
    lines.append(camera + ". Máy mượt như gimbal điện ảnh, nét vào nhân vật chính, có tiền cảnh tạo chiều sâu.")
    if scene.get("light"):
        lines.append(f"ÁNH SÁNG: {scene['light']}.")
    lines.append(f"MÀU PHIM (giữ giống mọi cảnh): {film.get('grade') or GRADES.get(film.get('style') or '', GRADES['dien-anh'])}.")
    if scene.get("mood"):
        lines.append(f"KHÔNG KHÍ: {scene['mood']}.")
    ident = film.get("identity") or {}
    by_id = {c["id"]: c for c in chars.values()}
    if ident.get("characters"):
        people = identity.scene_people(ident, scene)
    else:  # films without an identity bible: cast members listed on the scene
        people = [{"name": n, "cid": chars[n]["id"], "look": chars[n].get("description") or ""}
                  for n in scene.get("characters") or [] if n in chars]
    place = identity.scene_location(ident, scene)
    # faces get what the reference budget leaves after the frame, location, product, voice and style clip
    avail = MAX_REFS - offset - (1 if tail else 0) - (1 if place else 0) - (2 if film.get("kind") == "ad" else 0) - (
        1 if scene.get("dialogue") and not for_image else 0) - (1 if style_clip and not for_image else 0)
    framed = bool((keyframe or chain) and not for_image)   # [图1] = the opening picture of this shot
    in_frame = {n.lower() for n in _people_names(film, prev or {})} if chain and not keyframe else None
    per_char = max(1, min(FACE_REFS, avail // max(1, len(people))))
    faces = 0
    cast: list[str] = []
    locked: list[str] = []
    present: set[str] = set()      # kinds on screen: people, animals, objects get their own rules
    kind_of: dict[str, str] = {}
    for person in people:
        member = by_id.get(person.get("cid") or "")
        refs = (face_refs(lib, member, per_char, scene.get("size") or "") if member
                else identity.ref_paths(lib, film, person, "c"))[:max(0, avail - faces)]
        look = person.get("look") or (member.get("description") if member else "") or ""
        kind = kinds.of(person, member)
        present.add(kind)
        kind_of[person["name"]] = kind
        if kind != kinds.HUMAN:     # a cat stays a cat: no faces, hands, skin or clothes language
            if refs:
                tokens = "".join(f"[图{offset + faces + k + 1}]" for k in range(len(refs)))
                faces += len(refs)
                images.extend(refs)
                cast.append(kinds.lock_line(kind, person["name"], tokens, look, kinds.scope_line(kind, tokens)))
            else:
                cast.append(kinds.plain_line(kind, person["name"], look))
            continue
        if refs:
            look = outfit_only(look)
        outfit = (f" Ngoại hình và trang phục cố định cả phim (cùng màu, kiểu, chất liệu ở mọi cảnh): {look}."
                  if look else "")
        if framed and (in_frame is None or person["name"].lower() in in_frame):
            # the shot starts on a picture that already shows what this person wears: a written outfit
            # that differs from it made Muse change clothes mid-scene (navy polo -> white shirt)
            outfit, look = (f" Trang phục giữ đúng như {person['name']} đang mặc trong [图1] (cùng màu, kiểu, "
                            "chất liệu), không thay đồ."), ""
        if refs:
            tokens = "".join(f"[图{offset + faces + k + 1}]" for k in range(len(refs)))
            faces += len(refs)
            images.extend(refs)
            locked.append(person["name"])
            # reference scope: the photo gives the person; a written look overrides the photo's clothes
            scope = (f" Từ {tokens} chỉ lấy mặt, tóc, da, vóc dáng; quần áo theo mô tả trên, không theo quần áo "
                     f"hay nền trong ảnh." if look else
                     f" Từ {tokens} chỉ lấy mặt, tóc, da, vóc dáng; bỏ qua quần áo và nền ảnh." if framed else
                     f" Từ {tokens} lấy mặt, tóc, da, vóc dáng và giữ quần áo như trong ảnh; bỏ qua nền ảnh.")
            cast.append(f"KHOÁ NHÂN VẬT {person['name']}: giống hệt chủ thể trong {tokens}, là cùng một người/con vật."
                        f"{outfit}{scope}")
        elif look:
            cast.append(f"NHÂN VẬT {person['name']}:{outfit} Giữ đúng như vậy ở mọi cảnh.")
    if locked:   # said once for every locked person
        cast.append("Mỗi nhân vật đã khoá: đúng khung mặt, mắt, mũi, miệng, lông mày, tóc, màu da, tuổi, vóc dáng và "
                    "chi tiết trên mặt (kính, râu, nốt ruồi) như ảnh của họ; ảnh là chuẩn, chữ khác ảnh thì theo ảnh; "
                    "không làm đẹp, không trẻ hoá; con vật vẫn là con vật.")
    if len(locked) > 1:   # several references in one shot: say plainly that faces never swap or blend
        cast.append(f"KHÔNG TRỘN MẶT: {', '.join(locked)} là {len(locked)} người khác nhau; mỗi người giữ đúng mặt, "
                    "trang phục, vị trí và lời thoại của mình, không hoán đổi, không pha trộn nét mặt.")
    if people and not for_image:
        cast.append("Mặt nhân vật rõ nét, đủ sáng, cân đối và ổn định suốt clip.")
    lines[shot_at] = wear_in_shot(lines[shot_at], locked)
    lines[cast_at:cast_at] = cast
    face = (expression(scene) if kinds.HUMAN in present else
            animal_expression(scene) if kinds.ANIMAL in present else "")
    if face:
        lines.append(f"BIỂU CẢM: {face}.")
    if faces and chain and not keyframe and not for_image:
        lines.append("⟦Gương mặt luôn lấy theo ảnh KHOÁ NHÂN VẬT, kể cả khi mặt trong [图1] hơi khác.⟧")
    if place:
        refs = identity.ref_paths(lib, film, place, "l")
        token = f"[图{offset + faces + 1}]" if refs else ""
        images.extend(refs)
        where = place.get("look") or ""
        if token:   # the picture holds the set; the text keeps only its gist
            where = " ".join(re.split(r"(?<=\.)\s+", where.strip())[:2])
        lines.append(f"BỐI CẢNH CỐ ĐỊNH {place['name']}: {where}"
                     + (f" Giống hệt ảnh {token}: cùng bố trí, đồ vật, màu tường, ánh sáng." if token else "")
                     + " Không thay đổi cách bày trí giữa các cảnh.")
    if film.get("kind") == "ad":
        from .ads import product_lines
        ad_lines, ad_refs = product_lines(lib, film, scene, offset + faces + (1 if place and refs else 0) + 1)
        lines.extend(ad_lines)
        images.extend(ad_refs)
        if scene.get("beat"):
            lines.append(f"NHỊP QUẢNG CÁO: {scene['beat'].upper()}"
                         + (" — 3 giây đầu phải giữ chân người xem ngay lập tức." if scene["beat"] == "hook" else "")
                         + (" — kết thúc dứt khoát, sản phẩm rõ nét ở trung tâm khung." if scene["beat"] == "cta" else ""))
    audio: list[str] = []
    speaker = scene.get("speaker") or ""
    if scene.get("dialogue") and speaker and not for_image:
        # one speaker per shot, named and placed; everyone else visibly silent
        others = [n for n in dict.fromkeys([p["name"] for p in people] + _people_names(film, scene))
                  if n.lower() != speaker.lower()]   # cast or not, every listener stays silent
        where = re.search(rf"{re.escape(speaker)}[^.;]{{0,80}}?bên (trái|phải)", scene["shot"], re.I)
        pos = f" (người bên {where.group(1).lower()} khung)" if where else ""
        lines.append(f'THOẠI CHÍNH XÁC (tiếng Việt): chỉ {speaker}{pos} nói "{scene["dialogue"]}", một giọng duy nhất '
                     f"trong clip, khẩu hình khớp từng chữ, mặt {speaker} thấy rõ khi nói."
                     + (f" {', '.join(others)} im lặng, miệng khép, chỉ nghe và phản ứng bằng ánh mắt; máy quay qua vai: "
                        f"{', '.join(others)} quay nghiêng hoặc quay lưng về máy, không thấy khẩu hình."
                        if others else "") + kinds.speech_line(kind_of.get(speaker, "")))
        voice = speaker_voice(lib, film, speaker, chars)
        text = voice_text(lib, film, speaker, chars)
        if voice:
            audio.append(voice)
            lines.append(f"KHOÁ GIỌNG {speaker}: giọng giống hệt giọng trong [音频1] (âm sắc, cao độ, tốc độ, "
                         "vùng miền)" + (f"; {text}" if text else "") + ". Giọng này chỉ dành cho " + speaker + ".")
        elif text:
            lines.append(f"GIỌNG {speaker} (giống hệt mọi cảnh trong phim): {text}.")
    elif people and not for_image:
        lines.append("KHÔNG THOẠI: không ai nói trong cảnh này, chỉ có tiếng động và âm thanh môi trường.")
    if not for_image:
        lines.append(sound_line(scene))
    hard: list[str] = []   # strong constraints get a paragraph of their own: inline ones get ignored
    if kinds.HUMAN in present:
        hard.append(ANATOMY + ("" if (film.get("style") or "") in ("hoat-hinh-3d", "anime") else " " + REAL_SKIN))
    hard.extend(kinds.body_lines(present))
    if not for_image:
        if scene.get("link"):
            lines.append(f"NỐI VỚI CẢNH TRƯỚC: {scene['link']}.")
        if scene.get("end_state"):
            lines.append(f"KẾT THÚC Ở: {scene['end_state']}.")
        lines.append("LIỀN MẠCH: giữ trục 180 độ và vị trí trái/phải của nhân vật như cảnh trước.")
        lines.append(SMOOTH)
    videos: list[str] = []
    if style_clip and not for_image:
        videos.append(style_clip)
        if follow:
            lines.append("LÀM THEO CẢNH MẪU [视频1]: quay giống [视频1] về góc máy, cỡ cảnh, chuyển động máy, bố cục, "
                         "nhịp và cách người chuyển động; nếu khác mô tả máy quay ở trên thì theo [视频1]. Người là "
                         "nhân vật đã khoá, nội dung theo kịch bản; không sao chép mặt người, chữ hay logo trong mẫu.")
        else:
            lines.append("MẪU PHONG CÁCH: [视频1] chỉ để học ánh sáng, màu, góc máy, nhịp; không sao chép người, "
                         "nội dung hay chữ trong đó.")
    hard.append(NO_TEXT_AD if film.get("kind") == "ad" else NO_TEXT)
    return " ".join(lines) + "\n\n" + " ".join(hard), images + audio + videos


def _style_refs(samples: SampleLibrary | None, film: dict) -> tuple[str, list[str]]:
    if not (samples and film.get("sample_folder")):
        return "", []
    try:
        return samples.style_text(film["sample_folder"]), samples.style_segments(film["sample_folder"])
    except LookupError:
        return "", []


def cast_map(lib: Library, film: dict) -> dict[str, dict]:
    return {c["name"]: c for c in (lib.character(cid) for cid in film["cast"] if lib.char_dir(cid).exists())}


def keyframe_path(lib: Library, film: dict, scene: dict) -> Path | None:
    if not scene.get("keyframe"):
        return None
    path = lib.film_dir(film["id"]) / "keyframes" / scene["keyframe"]
    return path if path.is_file() else None


def same_place(film: dict, a: dict | None, b: dict) -> bool:
    """Do two consecutive scenes happen in the same location? Continuing from the last frame
    of a scene in another place drags the wrong set into the shot, so only chain inside one
    location. Unknown locations on both sides count as the same (old behaviour)."""
    if a is None:
        return False
    ident = film.get("identity") or {}
    la, lb = identity.scene_location(ident, a), identity.scene_location(ident, b)
    if la or lb:
        return la is lb
    head = lambda s: (s.get("location") or "").split(",")[0].strip().lower()  # noqa: E731
    return head(a) == head(b)


# shot sizes that can continue one another as a single take; a chained clip starts ON the
# previous frame, so a wide shot chained after a close-up makes the model race the camera out
FRAMING = {"toàn cảnh": "wide", "flycam": "wide", "góc cao": "wide", "từ trên xuống": "wide",
           "trung cảnh": "medium", "qua vai": "medium", "góc thấp": "medium",
           "cận cảnh": "close", "đặc tả": "close"}


def same_framing(a: dict | None, b: dict) -> bool:
    """Can shot b continue shot a's last frame without re-framing? Same size family only;
    inserts and POV shots always start fresh (they show something else)."""
    if a is None:
        return False
    fa = FRAMING.get((a.get("size") or "trung cảnh").strip().lower())
    fb = FRAMING.get((b.get("size") or "trung cảnh").strip().lower())
    return fa is not None and fa == fb


def episode_title(number: int, title: str) -> str:
    """'Tập 1: <title>' without doubling a prefix the writer already put in the title."""
    rest = re.sub(r"^\s*tập\s*\d+\s*[:.\-–—]?\s*", "", title or "", flags=re.I).strip()
    return f"Tập {number}: {rest}" if rest else f"Tập {number}"


# Fallback voices when neither the character nor the bible gave one: picked by gender words in the
# look and the name's hash, so a character keeps exactly the same voice text in every scene.
VOICE_BANK = {
    "nam": ("giọng nam trầm ấm, rõ chữ, nhịp vừa", "giọng nam trẻ sáng, hơi nhanh, tự nhiên",
            "giọng nam trung, chắc, điềm tĩnh", "giọng nam hơi khàn, nói chậm"),
    "nu": ("giọng nữ trong, nhẹ, nhịp vừa", "giọng nữ ấm, hơi trầm, nói chậm",
           "giọng nữ trẻ, tươi, hơi nhanh", "giọng nữ dịu, rõ chữ, điềm đạm"),
    "tre": ("giọng trẻ con trong trẻo, hồn nhiên",),
    "gia": ("giọng người lớn tuổi, chậm, hơi khàn",),
}
_MALE = re.compile(r"\b(nam|anh|ông|chú|cậu|bác trai|thanh niên|chàng|đàn ông|bố|cha)\b", re.I)
_FEMALE = re.compile(r"\b(nữ|chị|cô|bà|mẹ|em gái|thiếu nữ|phụ nữ|cô gái|nàng|dì)\b", re.I)


def voice_text(lib: Library, film: dict, name: str, chars: dict[str, dict]) -> str:
    """The one fixed voice description of a character for the whole film."""
    member = chars.get(name)
    ident = next((c for c in (film.get("identity") or {}).get("characters") or []
                  if c["name"].lower() == name.lower()), {})
    if not member and ident.get("cid"):
        member = next((c for c in chars.values() if c["id"] == ident["cid"]), None)
    if member and member.get("voice_desc"):
        return member["voice_desc"]
    if ident.get("voice"):
        return ident["voice"]
    look = f"{ident.get('look') or ''} {(member or {}).get('description') or ''} {name}".lower()
    kind = ("tre" if re.search(r"\b(bé|em bé|trẻ con|đứa trẻ|cháu)\b", look) else
            "gia" if re.search(r"\b(cụ|già|lão|ông lão|bà lão)\b", look) else
            "nu" if _FEMALE.search(look) and not _MALE.search(look) else "nam" if _MALE.search(look) else "nu"
            if _FEMALE.search(look) else "")
    if not kind:
        return ""
    bank = VOICE_BANK[kind]
    return bank[int(hashlib.sha256(name.lower().encode()).hexdigest(), 16) % len(bank)]


_WEAR = re.compile(r"(trang phục|quần|áo|váy|đầm|mặc|giày|dép|guốc|khăn|mũ|nón|vest|sơ mi|hoodie|đồng phục|"
                   r"thắt lưng|đai|găng|đồng hồ|vòng|nhẫn|túi|ba ?lô|yếm|khoác|cà vạt|trâm|hoa tai|bông tai|vải)", re.I)


def outfit_only(look: str) -> str:
    """The clothing clauses of a look. With face photos the picture is the truth for the face: a
    written face ("mặt gầy, kính gọng đen") only competes with it, so only what to wear stays."""
    parts = [p.strip(" ,") for p in re.split(r"(?<=[.;])\s+|;\s*", look) if p.strip(" .;,")]
    kept = " ".join(p if p.endswith((".", ";")) else p + "." for p in parts if _WEAR.search(p)).rstrip(".;")
    return _GLASSES.sub("", kept).strip(" ,")


_GLASSES = re.compile(r",?\s*(?:đeo |mang )?(?:cặp |chiếc )?kính (?:gọng|cận|cũ|tròn|dày|mỏng)[^,.;()]*", re.I)


def wear_in_shot(shot: str, names: list[str]) -> str:
    """In "Name (hoodie xám, kính gọng đen)" keep only the clothes: the face of a person with photos
    comes from the photos, and a written "kính" draws glasses on a face that has none."""
    for name in names:
        def keep(m: re.Match) -> str:
            items = [i.strip() for i in m.group(2).split(",") if _WEAR.search(i)]
            return m.group(1) + (f" ({', '.join(items)})" if items else "")
        shot = re.sub(rf"({re.escape(name)})\s*\(([^()]*)\)", keep, shot)
    if names:   # glasses are a face detail: the photos decide, a written pair draws them on anyone
        shot = _GLASSES.sub("", shot)
        shot = re.sub(r"\s+([,.;])", r"", re.sub(r",\s*,", ",", shot))
    return shot


# ---- voice lock: one voice per character for the whole film ---------------------------------
VOICE_DIR = "giong"   # film folder: voices taken from each speaker's first rendered line


def speaker_member(film: dict, name: str, chars: dict[str, dict]) -> dict | None:
    """The cast character playing `name` (directly, or through an identity entry cast with one)."""
    if name in chars:
        return chars[name]
    cid = next((c.get("cid") for c in (film.get("identity") or {}).get("characters") or []
                if c["name"].lower() == name.lower()), None)
    return next((c for c in chars.values() if c["id"] == cid), None) if cid else None


def film_voice(lib: Library, film: dict, name: str) -> Path | None:
    entry = (film.get("voices") or {}).get(name.lower())
    path = lib.film_dir(film["id"]) / VOICE_DIR / entry["file"] if entry else None
    return path if path and path.is_file() else None


def speaker_voice(lib: Library, film: dict, name: str, chars: dict[str, dict]) -> str | None:
    """The voice sample sent as [音频1]: the character's own (uploaded / locked by the user) wins,
    else the voice this film locked from the speaker's first rendered line."""
    member = speaker_member(film, name, chars)
    own = voice_ref(lib, member) if member else None
    found = own or film_voice(lib, film, name)
    return str(found) if found else None


_VOICES = re.compile(r"giọng|nói|tiếng người|trò chuyện|lời|hát|la hét|cười nói|thì thầm", re.I)


def sound_line(scene: dict) -> str:
    """Veo-style audio direction, short: the foley and room tone Muse should render with the picture.
    Music is mixed in post; no voice cue (a second voice would break "one voice per clip")."""
    cue = ", ".join(p.strip() for p in re.split(r"[,;]", scene.get("sound") or "")
                    if p.strip() and not _VOICES.search(p))
    return (f"ÂM THANH: {cue or 'âm nền tự nhiên của bối cảnh'}, tiếng động khớp hành động; "
            "không nhạc, không giọng người ngoài lời thoại đã ghi.")


def _people_names(film: dict, scene: dict) -> list[str]:
    ident = film.get("identity") or {}
    if ident.get("characters"):
        return [p["name"] for p in identity.scene_people(ident, scene)]
    return list(scene.get("characters") or [])


def voice_pilots(lib: Library, film: dict, chars: dict[str, dict] | None = None) -> dict[str, str]:
    """speaker (lower case) -> job of the scene that sets their voice, for speakers with no voice
    yet: their first line spoken alone in a fresh (unchained) shot, else their first line. Every
    other line of theirs waits for it and then carries that voice as [音频1], so a character
    never changes voice between scenes. The pilot itself never waits, so no wait can loop."""
    if film.get("voice_lock") is False:
        return {}
    chars = cast_map(lib, film) if chars is None else chars
    first: dict[str, str] = {}
    alone: dict[str, str] = {}
    for e_no, episode in enumerate(film.get("episodes") or [], start=1):
        flags = chain_flags(lib, film, episode["scenes"])
        for chained, scene in zip(flags, episode["scenes"]):
            name = scene.get("speaker") or ""
            if not (scene.get("dialogue") and name) or speaker_voice(lib, film, name, chars):
                continue
            key, job = name.lower(), base_job(e_no, scene)
            if not chained:
                first.setdefault(key, job)
                if len(_people_names(film, scene)) <= 1:
                    alone.setdefault(key, job)
    return {k: alone.get(k, v) for k, v in first.items()}


def capture_voice(lib: Library, fid: str, name: str, clip: Path, job: str) -> dict:
    """Keep the voice a speaker had in their pilot clip (speech band, max 10 s) for the film."""
    from .media import _ffmpeg
    folder = lib.film_dir(fid) / VOICE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{hashlib.sha256(name.lower().encode()).hexdigest()[:10]}.mp3"
    _ffmpeg(["-i", str(clip), "-t", "10", "-vn", "-af", "highpass=f=80,lowpass=f=8000,loudnorm=I=-18",
             "-ac", "1", "-ar", "44100", "-c:a", "libmp3lame", "-q:a", "3", str(dest)], 120, "tách giọng")
    with lib.lock:
        film = lib.film(fid)
        voices = dict(film.get("voices") or {})
        voices[name.lower()] = {"name": name, "file": dest.name, "from": job}
        film["voices"] = voices
        return lib.save_film(film)


def _has_people(film: dict, scene: dict) -> bool:
    ident = film.get("identity") or {}
    return bool(identity.scene_people(ident, scene) if ident.get("characters") else scene.get("characters"))


def keyframe_todo(lib: Library, film: dict, done: set[str]) -> list[str]:
    """Scenes that should start from a face-checked still before rendering ("khoá mặt"): they
    show people, open a new shot (a chained one starts from the previous clip's last frame),
    have no keyframe yet and no finished clip. The video keeps the face of its first frame far
    better than a face it has to draw from reference photos."""
    if film.get("face_lock") is False:
        return []
    todo: list[str] = []
    for e_no, episode in enumerate(film.get("episodes") or [], start=1):
        flags = chain_flags(lib, film, episode["scenes"])
        for chained, scene in zip(flags, episode["scenes"]):
            if (scene.get("id") and not chained and not scene.get("keyframe") and _has_people(film, scene)
                    and base_job(e_no, scene) not in done):
                todo.append(scene["id"])
    return todo


def chain_flags(lib: Library, film: dict, scenes: list[dict]) -> list[bool]:
    """Which scenes continue from the previous scene's last frame: same location, same shot
    size family (same_framing: a new angle is a cut, not a continuation), no approved
    keyframe, film chaining on. Faces drift a little with every hand-over, so after MAX_CHAIN
    chained shots with people the next one starts fresh from the character photos."""
    flags: list[bool] = []
    run, prev = 0, None
    for scene in scenes:
        chain = (bool(film.get("chain")) and keyframe_path(lib, film, scene) is None
                 and same_place(film, prev, scene) and same_framing(prev, scene))
        if chain and run >= MAX_CHAIN and _has_people(film, scene):
            chain = False
        run = run + 1 if chain else 0
        flags.append(chain)
        prev = scene
    return flags


def join_plan(lib: Library, film: dict, scenes: list[dict]) -> tuple[list[str], list[str]]:
    """How an editor joins the shots: 'seamless' for a chained continuation (one unbroken
    take), 'cut' for a new angle in the same place, 'scene' when the place changes. Plus a
    colour-match group per shot (its location)."""
    flags = chain_flags(lib, film, scenes)
    ident = film.get("identity") or {}

    def place(s: dict) -> str:
        found = identity.scene_location(ident, s)
        return (found["name"] if found else (s.get("location") or "").split(",")[0]).strip().lower()

    joins = ["seamless" if flags[i] else "cut" if same_place(film, scenes[i - 1], scenes[i]) else "scene"
             for i in range(1, len(scenes))]
    return joins, [place(s) for s in scenes]


def scene_specs(lib: Library, film: dict, samples: SampleLibrary | None = None) -> list[JobSpec]:
    """One JobSpec per scene (group = episode), plus extra takes (no group). With chaining,
    a scene waits for the previous one and starts from its last frame, unless it has an
    approved keyframe or moves to another location (then it starts from that location's
    reference image and can render in parallel)."""
    chars = cast_map(lib, film)
    style_note, style_clips = _style_refs(samples, film)
    follow: list[tuple[str, float]] = []
    if film.get("follow_samples") and samples and film.get("sample_folder"):
        try:
            follow = samples.follow_segments(film["sample_folder"])
        except LookupError:
            follow = []
    specs: list[JobSpec] = []
    pilots = voice_pilots(lib, film, chars)
    k = 0  # scene number across the whole film: scene k follows sample shot k
    for e_no, episode in enumerate(film.get("episodes") or [], start=1):
        prev, prev_scene = "", None
        flags = chain_flags(lib, film, episode["scenes"])
        for s_no, scene in enumerate(episode["scenes"], start=1):
            job = base_job(e_no, scene)
            keyframe = keyframe_path(lib, film, scene)
            chain = flags[s_no - 1]
            duration = int(scene.get("duration") or 10)
            if follow:
                clip, seconds = follow[k % len(follow)]
                duration = max(4, min(10, round(seconds)))   # the sample shot sets the timing
            else:
                clip = style_clips[(e_no * 31 + s_no) % len(style_clips)] if style_clips else None
            k += 1
            prompt, refs = shot_prompt(lib, film, scene, chars, keyframe=keyframe, chain=chain,
                                       style_note=style_note, style_clip=clip, follow=bool(follow), prev=prev_scene)
            pilot = pilots.get((scene.get("speaker") or "").lower()) if scene.get("dialogue") else None
            wait = pilot if pilot and pilot != job else ""   # speak only once the voice is locked
            common = dict(aspect=film["aspect"], duration=duration, images=tuple(refs),
                          after=prev if chain else wait, chain=chain)
            specs.append(JobSpec(job_id=job, prompt=prompt, group=f"tap{e_no:02d}", order=s_no, **common))
            body, sep, rules = prompt.rpartition("\n\n")   # take note before the hard-constraints paragraph
            for n, take in enumerate(scene.get("takes") or [], start=2):   # not k: k counts scenes
                note = f" PHIÊN BẢN {n}: cùng nội dung, diễn xuất và góc máy khác một chút."
                specs.append(JobSpec(job_id=take, order=s_no, group="",
                                     prompt=(body + note + sep + rules) if sep else prompt + note, **common))
            prev, prev_scene = job, scene
    if not specs:
        raise FactoryError("Phim chưa có cảnh nào. Viết kịch bản trước.")
    return specs


def add_take(lib: Library, fid: str, sid: str) -> str:
    with lib.lock:
        film = lib.film(fid)
        e, s, scene = find_scene(film, sid)
        takes = list(scene.get("takes") or [])
        if len(takes) >= MAX_TAKES - 1:
            raise FactoryError(f"Tối đa {MAX_TAKES} bản cho một cảnh")
        job = f"{base_job(e + 1, scene)}-b{len(takes) + 2}"
        film["episodes"][e]["scenes"][s]["takes"] = takes + [job]
        lib.save_film(film)
    return job


def drop_take(lib: Library, fid: str, sid: str, job: str) -> dict:
    with lib.lock:
        film = lib.film(fid)
        e, s, scene = find_scene(film, sid)
        if job not in (scene.get("takes") or []):
            raise LookupError(job)
        scene["takes"] = [t for t in scene["takes"] if t != job]
        if scene.get("pick") == job:
            scene["pick"] = None
        film["episodes"][e]["scenes"][s] = scene
        return lib.save_film(film)


def ensure_takes(lib: Library, fid: str, per_scene: int) -> int:
    """"Mỗi cảnh N bản": give every scene N-1 extra takes (the scoreboard keeps the best one, as a
    ComfyUI artist renders several seeds and keeps the winner). Returns how many takes it added."""
    want = max(0, min(MAX_TAKES, int(per_scene or 1)) - 1)
    added = 0
    with lib.lock:
        film = ensure_scene_ids(lib, lib.film(fid))
        for e, ep in enumerate(film.get("episodes") or []):
            for scene in ep["scenes"]:
                takes = list(scene.get("takes") or [])
                while len(takes) < want:
                    takes.append(f"{base_job(e + 1, scene)}-b{len(takes) + 2}")
                    added += 1
                scene["takes"] = takes
        if added:
            lib.save_film(film)
    return added


def pick_take(lib: Library, fid: str, sid: str, job: str | None) -> dict:
    with lib.lock:
        film = lib.film(fid)
        e, s, scene = find_scene(film, sid)
        if job and job != base_job(e + 1, scene) and job not in (scene.get("takes") or []):
            raise LookupError(job)
        film["episodes"][e]["scenes"][s]["pick"] = job if job and job != base_job(e + 1, scene) else None
        return lib.save_film(film)


# ---- storyboard keyframes ("vẽ phân cảnh trước") -----------------------------------
KEYFRAME_PROMPT = "Ảnh tĩnh điện ảnh: khung hình mở đầu của một cảnh phim, ảnh thật sắc nét, khung {aspect}. {body}"


KEYFRAME_TRIES = 3   # with a face scorer: redraw a keyframe whose faces drifted (best one kept)
KEYFRAME_MATCH = 0.36


def make_keyframes(lib: Library, client: MuseClient, fid: str, scene_ids: list[str] | None = None,
                   should_stop: Callable[[], bool] = lambda: False, poll: Callable[[float], object] = time.sleep,
                   timeout: float = 600, score: Callable[[dict, dict, Path], float | None] | None = None) -> dict:
    """Draw a first frame for each scene with Muse images (cheap), so the editor can approve
    the look before spending video renders. An approved keyframe becomes [图1] of the shot,
    and the video keeps the face it starts from, so with `score(film, scene, image)` (face
    likeness, None = nothing to judge) a drifted keyframe is redrawn up to KEYFRAME_TRIES times."""
    from .characters import _wait_image
    film = ensure_scene_ids(lib, lib.film(fid))
    chars = cast_map(lib, film)
    todo = [(e, s) for e, ep in enumerate(film["episodes"]) for s, sc in enumerate(ep["scenes"])
            if (scene_ids is None and not sc.get("keyframe")) or (scene_ids and sc["id"] in scene_ids)]
    folder = lib.film_dir(fid) / "keyframes"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        for n, (e, s) in enumerate(todo, start=1):
            if should_stop():
                break
            lib.update_film(fid, keyframe_status=f"Đang vẽ phân cảnh {n}/{len(todo)}")
            scene = lib.film(fid)["episodes"][e]["scenes"][s]
            if scene_ids is None and scene.get("keyframe"):
                continue   # drawn meanwhile (face lock): a second still would replace a file a render uses
            body, refs = shot_prompt(lib, film, scene, chars, keyframe=None, chain=False, for_image=True)
            name = f"{scene['id']}-{int(time.time())}.webp"
            best: tuple[float, Path] | None = None
            for attempt in range(1, (KEYFRAME_TRIES if score else 1) + 1):
                if attempt > 1:
                    lib.update_film(fid, keyframe_status=f"Đang vẽ phân cảnh {n}/{len(todo)} (vẽ lại lần {attempt} "
                                                         "cho giống mặt hơn)")
                task = client.create_image(KEYFRAME_PROMPT.format(aspect=film["aspect"], body=body),
                                           [reference_for_api(r, folder) for r in refs], film["aspect"])
                out = folder / (name if not score else f"{scene['id']}-thu{attempt}.webp")
                _wait_image(client, task, out, poll, timeout)
                value = score(film, scene, out) if score else None
                if value is None:
                    best = (-1.0, out)
                    break
                if best is None or value > best[0]:
                    best = (value, out)
                if value >= KEYFRAME_MATCH:
                    break
            assert best is not None
            if best[1] != folder / name:
                best[1].replace(folder / name)
            for extra in folder.glob(f"{scene['id']}-thu*.webp"):
                extra.unlink(missing_ok=True)
            with lib.lock:
                fresh = lib.film(fid)
                old = fresh["episodes"][e]["scenes"][s].get("keyframe")
                fresh["episodes"][e]["scenes"][s]["keyframe"] = name
                if best[0] >= 0:
                    fresh["episodes"][e]["scenes"][s]["keyframe_score"] = round(best[0], 3)
                else:
                    fresh["episodes"][e]["scenes"][s].pop("keyframe_score", None)
                lib.save_film(fresh)
            if old and old != name:
                (folder / old).unlink(missing_ok=True)
        return lib.update_film(fid, keyframe_status="")
    except (ApiError, FactoryError, OSError, ValueError) as exc:
        lib.update_film(fid, keyframe_status=f"Lỗi vẽ phân cảnh: {str(exc)[:200]}")
        raise


def photo_keyframe(lib: Library, qc: Detector, fid: str, sid: str) -> dict:
    """Open the scene on the character's own photo instead of a drawn still ("ảnh thật"): Muse
    then animates the real face rather than redrawing it, which keeps weight, age and features
    far better. Uses the best photo where the character stands alone, cut to the film aspect."""
    film = lib.film(fid)
    _e, _s, scene = find_scene(film, sid)
    ident = film.get("identity") or {}
    people = (identity.scene_people(ident, scene) if ident.get("characters") else
              [{"cid": c["id"]} for n, c in cast_map(lib, film).items() if n in (scene.get("characters") or [])])
    cids = [p["cid"] for p in people if p.get("cid") and p["cid"] in film["cast"]]
    if not cids:
        raise FactoryError("Cảnh này không có nhân vật nào có ảnh thật")
    char = lib.character(cids[0])
    rows = [r for r in (char.get("analysis") or {}).get("photos") or [] if r.get("box")]
    if not rows:
        raise FactoryError(f"Chưa phân tích ảnh của {char['name']}: mở hồ sơ nhân vật, bấm Phân tích lại")
    row = max(rows, key=lambda r: (r["faces"] == 1, r["quality"]))
    rect = frame_rect(row["box"], *row["img"], film["aspect"], row.get("others") or [])
    data = qc.crop(lib.char_dir(char["id"]) / row["file"], [rect])[0]
    if not data:
        raise FactoryError("Không cắt được ảnh thật, kiểm tra faceqc")
    folder = lib.film_dir(fid) / "keyframes"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{sid}-anh-that-{int(time.time())}.jpg"
    (folder / name).write_bytes(data)
    with lib.lock:
        fresh = lib.film(fid)
        e, s, _scene = find_scene(fresh, sid)
        old = fresh["episodes"][e]["scenes"][s].get("keyframe")
        fresh["episodes"][e]["scenes"][s].update(keyframe=name, keyframe_score=1.0)
        saved = lib.save_film(fresh)
    if old and old != name:
        (folder / old).unlink(missing_ok=True)
    return saved


def clear_keyframe(lib: Library, fid: str, sid: str) -> dict:
    with lib.lock:
        film = lib.film(fid)
        e, s, scene = find_scene(film, sid)
        if scene.get("keyframe"):
            (lib.film_dir(fid) / "keyframes" / scene["keyframe"]).unlink(missing_ok=True)
        film["episodes"][e]["scenes"][s]["keyframe"] = None
        return lib.save_film(film)


# ---- post-production -----------------------------------------------------------------
def _done_clip(rows: dict[str, JobRow], job: str) -> Path | None:
    row = rows.get(job or "")
    return Path(row.output) if row and row.status == DONE and row.output and Path(row.output).is_file() else None


def chosen_clip(rows: dict[str, JobRow], e_no: int, scene: dict) -> Path | None:
    """The take an episode uses: the one the editor picked, else the best-scoring finished take
    (scoring.take_report: face likeness + picture checks), the base take winning ties."""
    if scene.get("pick") and (picked := _done_clip(rows, scene["pick"])):
        return picked
    done = [c for c in (_done_clip(rows, j) for j in [base_job(e_no, scene), *(scene.get("takes") or [])]) if c]
    return (scoring.best_of(done) if len(done) > 1 else done[0]) if done else None


def _recipe(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _voice_target(lib: Library, film: dict) -> Callable[[dict, Path], Path | None]:
    """Reference voice for voicematch: the speaker's own voice, else the film's locked one; the
    pilot line the film voice was captured from is that reference, so it is left alone."""
    chars = cast_map(lib, film)

    def target(scene: dict, clip: Path) -> Path | None:
        name = scene["speaker"]
        pilot = ((film.get("voices") or {}).get(name.lower()) or {}).get("from")
        if pilot == clip.stem:
            return None
        ref = speaker_voice(lib, film, name, chars)
        if ref and pilot and Path(ref) == film_voice(lib, film, name):
            # measure the film voice on the pilot clip itself: the band-passed, loudnorm'd capture
            # reads ~3 % off the same audio, enough to hide a real 9 % drift under the 6 % tolerance
            raw = clip.parent / f"{pilot}{clip.suffix}"
            if raw.is_file():
                return raw
        return Path(ref) if ref else None
    return target


def scene_still(lib: Library, film: dict, e_no: int, index: int, scene: dict, final_dir: Path) -> Path | None:
    """Phim từ ảnh: the scene's keyframe in motion (stills.scene_clip), for a scene with no finished clip."""
    return stills.scene_clip(keyframe_path(lib, film, scene), scene, index, film["aspect"],
                             final_dir.parent / "clips" / "anh", base_job(e_no, scene))


def produce_episode(lib: Library, film: dict, rows: dict[str, JobRow], e_no: int, final_dir: Path) -> Path | None:
    """Join the chosen clips of one episode with smooth transitions, then subtitles, title
    card, background music and 1080p. Skips work when nothing changed."""
    episode = film["episodes"][e_no - 1]
    post = {**POST_DEFAULTS, **(film.get("post") or {})}
    found = [chosen_clip(rows, e_no, s) or (scene_still(lib, film, e_no, i, s, final_dir) if post.get("stills") else None)
             for i, s in enumerate(episode["scenes"])]
    if not found or any(c is None for c in found):
        return None
    clips = match_clips(episode["scenes"], [c for c in found if c], _voice_target(lib, film))
    music = lib.film_dir(film["id"]) / post["music"] if post.get("music") else None
    dest = final_dir / f"tap{e_no:02d}.mp4"
    meta = final_dir / f".tap{e_no:02d}.recipe"
    joins, groups = join_plan(lib, film, episode["scenes"])
    # a moving still joins its neighbours with a soft 1 s dissolve: a hard cut between two pictures reads as a slideshow
    joins = ["scene" if stills.is_still(found[i]) or stills.is_still(found[i + 1]) else j for i, j in enumerate(joins)]
    recipe = _recipe(EDIT_VERSION, joins, groups, [(str(c), c.stat().st_mtime) for c in clips if c], post,
                     episode["title"],
                     episode.get("cta_line"),
                     [(s.get("speaker"), s.get("dialogue")) for s in episode["scenes"]],
                     music.stat().st_mtime if music and music.is_file() else None)
    if dest.is_file() and meta.is_file() and meta.read_text(encoding="utf-8") == recipe:
        return dest
    raw, timeline = assemble([c for c in clips if c], final_dir / ".work" / f"tap{e_no:02d}-raw.mp4",
                             film["aspect"], transition=post["transition"], loudnorm=False,
                             joins=joins, groups=groups)
    entries = [(a + 0.15, max(a + 0.6, b - 0.25), s["dialogue"])
               for (a, b), s in zip(timeline, episode["scenes"]) if s.get("dialogue")]
    srt = write_srt(entries, final_dir / f"tap{e_no:02d}.srt")
    finish_video(raw, dest, aspect=film["aspect"],
                 srt=srt if post["subtitles"] != "none" else None, burn=post["subtitles"] == "burn",
                 music=music if music and music.is_file() else None, music_db=float(post["music_db"]),
                 title=episode_title(e_no, episode["title"]) if post["title_card"] else "",
                 upscale=bool(post["upscale"]), look=str(post.get("look") or "off"),
                 cta=(episode.get("cta_line") or (film.get("ad") or {}).get("cta") or "")
                 if film.get("kind") == "ad" and post.get("cta_card", True) else "")
    raw.unlink(missing_ok=True)
    meta.write_text(recipe, encoding="utf-8")
    return dest


def produce_film(lib: Library, film: dict, rows: dict[str, JobRow], final_dir: Path,
                 log: Callable[[str], None] = lambda _m: None) -> list[Path]:
    made: list[Path] = []
    for e_no in range(1, len(film.get("episodes") or []) + 1):
        out = produce_episode(lib, film, rows, e_no, final_dir)
        if out:
            made.append(out)
            log(f"★ Tập {e_no} hoàn thiện → {out.name}")
    full = join_full(final_dir, film)
    if full:
        made.append(full)
        log(f"★ Trọn bộ {len(film['episodes'])} tập → {full.name}")
    return made


# ---- long quick videos (Tạo video > 10 s): Muse plans beats, parts render chained ------
CLIP_SECONDS = 10
MAX_LONG_SECONDS = 300
GENERIC_BEAT = ("Diễn biến tiếp theo một cách tự nhiên: hành động mới, không lặp lại đoạn trước, "
                "không nói lại lời thoại đã nói.")

BEATS_PROMPT = """Chia ý tưởng video sau thành đúng {parts} đoạn liên tiếp, mỗi đoạn là một cú máy ~10 giây
nối tiếp nhau liền mạch (tổng {seconds} giây). Mỗi đoạn có hành động mới, không lặp lại đoạn trước.
Giữ nguyên nhân vật, bối cảnh, lời thoại trong ngoặc kép.
Ý tưởng: {prompt}
Trả về JSON: {{"beats": ["mô tả đoạn 1", "mô tả đoạn 2", ...]}}"""


def long_parts(seconds: int) -> list[int]:
    """Split a long video into Muse-sized parts: 25 s -> [10, 10, 5] (last part >= 5 s)."""
    seconds = max(1, int(seconds))
    n = math.ceil(seconds / CLIP_SECONDS)
    return [CLIP_SECONDS] * (n - 1) + [max(5, seconds - CLIP_SECONDS * (n - 1))]


def plan_beats(client: MuseClient, prompt: str, parts: int, seconds: int) -> list[str]:
    """Ask Muse for one beat per part. Never raises: falls back to the idea + generic beats."""
    from .writer import SYSTEM as SCRIPT_SYSTEM, extract_json as _extract_json
    beats: list[str] = []
    try:
        data = _extract_json(client.chat(BEATS_PROMPT.format(parts=parts, seconds=seconds, prompt=prompt),
                                         SCRIPT_SYSTEM))
        for item in data.get("beats") or []:
            text = item.get("shot") if isinstance(item, dict) else item
            if isinstance(text, str) and text.strip():
                beats.append(text.strip()[:600])
    except (ApiError, FactoryError):
        beats = []
    beats = beats[:parts] or [prompt]
    return beats + [GENERIC_BEAT] * (parts - len(beats))


def long_specs(prompt: str, aspect: str, seconds: int, images: tuple[str, ...], base_id: str,
               beats: list[str], extra: str = "",
               people: list[tuple[str, str, tuple[str, ...]]] | None = None) -> list[JobSpec]:
    """Part 1 carries the reference images; each later part continues from the previous
    part's last frame (the runner drops the ⟦…⟧ line when that frame is missing).
    people (characters.cast_people): their face photos ride along on EVERY part, after the
    user's images on part 1 and after the chained frame on later parts, so a face is never
    rebuilt from a previous frame alone (that is how long videos forgot faces)."""
    durations = long_parts(seconds)
    n = len(durations)
    first_images = image_count(images)
    specs: list[JobSpec] = []
    for i, dur in enumerate(durations, start=1):
        lines = [f"Đoạn {i}/{n} của một video liền mạch dài {seconds} giây.",
                 f"Bối cảnh chung (chỉ để giữ mạch, không diễn lại toàn bộ): {prompt}"]
        if i > 1:
            lines.append("⟦[图1] là khung hình cuối của đoạn trước: bắt đầu từ đúng khung đó, "
                         "nối tiếp liền mạch hành động, bối cảnh và ánh sáng.⟧")
        lines.append(f"ĐOẠN NÀY: {beats[i - 1] if i - 1 < len(beats) else GENERIC_BEAT}")
        faces, locks = lock_block(people or [], first_images if i == 1 else 1)
        lines.extend(locks)
        specs.append(JobSpec(job_id=f"{base_id}-d{i:02d}", prompt="\n".join(lines), aspect=aspect, duration=dur,
                             images=(images if i == 1 else ()) + tuple(faces), group=base_id, order=i, extra=extra,
                             after=f"{base_id}-d{i - 1:02d}" if i > 1 else "", chain=i > 1))
    return specs


def join_full(final_dir: Path, film: dict) -> Path | None:
    """Join every finished episode into one long film (tron-bo.mp4). Episodes already share
    one format, so this is a fast stream copy."""
    count = len(film.get("episodes") or [])
    parts = [final_dir / f"tap{i:02d}.mp4" for i in range(1, count + 1)]
    if count < 2 or not all(p.is_file() for p in parts):
        return None
    dest = final_dir / f"{FULL_FILM}.mp4"
    if dest.is_file() and dest.stat().st_mtime >= max(p.stat().st_mtime for p in parts):
        return dest
    return concat_files(parts, dest, loudnorm=False)
