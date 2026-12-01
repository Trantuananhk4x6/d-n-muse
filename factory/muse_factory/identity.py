"""Film identity bible ("bộ nhận diện"): every character and every location of a film gets
ONE fixed description and ONE reference image, attached to every shot they appear in.

Why: without it, characters the writer invents ("Khang", "Bà Năm") get a new face in every
clip, outfits drift, and "Phòng trọ Bình Thạnh" is a different room each time.
  * cast characters (with photos) -> their face refs + fixed look/outfit
  * invented characters -> a portrait drawn by Muse from the fixed look, then used as face ref
  * locations -> a fixed description + an establishing image drawn by Muse
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from pathlib import Path
from typing import Callable

from . import kinds
from .client import ApiError, MuseClient
from .errors import FactoryError
from .library import Library

MAX_CHARACTERS = 12
MAX_LOCATIONS = 16

PORTRAIT_PROMPT = ("Ảnh chân dung tham chiếu nhân vật phim, ảnh thật sắc nét: {name}. {look} Nhìn thẳng, ngang ngực, "
                   "nền xám nhạt trơn, ánh sáng studio đều. Phong cách: {style}. Không chữ, không logo.")
LOCATION_PROMPT = ("Ảnh toàn cảnh tham chiếu bối cảnh phim, không có người: {name}. {look} Phong cách: {style}. "
                   "Khung {aspect}, ảnh thật sắc nét, ánh sáng đúng thời điểm. Không chữ, không logo.")

ANALYZE_PROMPT = """Đọc phân cảnh phim "{title}" dưới đây và lập BỘ NHẬN DIỆN để mọi cảnh quay đồng nhất.
1. "characters": mọi nhân vật có tên hoặc vai cố định (kể cả vai phụ lặp lại như "Bà Năm"), kể cả CON VẬT và
   ĐỒ VẬT đóng vai nhân vật. "kind": "nguoi" | "con-vat" | "do-vat" (con mèo là "con-vat", không phải người).
   "look" cố định suốt phim. Người: giới tính, tuổi, khuôn mặt, kiểu tóc, vóc dáng, TRANG PHỤC mặc định.
   Con vật: loài, giống, màu lông, hoa văn, kích thước, phụ kiện (vòng cổ...); không tả như người.
   Đồ vật: loại đồ, hình dáng, màu, chất liệu, kích thước. "voice" cố định cho ai biết nói: giọng nam/nữ,
   tuổi, âm sắc, vùng miền, tốc độ nói. Nhân vật có sẵn:
{cast}
2. "locations": mọi bối cảnh lặp lại. "look" mô tả cố định: không gian, đồ đạc chính, màu tường/sàn, ánh sáng
   chủ đạo. Gộp các cách gọi khác nhau của cùng một nơi vào "aliases".
3. "scenes": với mỗi id cảnh, ghi "location" (đúng tên trong locations) và "characters" (đúng tên trong characters).
Phân cảnh (id | bối cảnh | nhân vật/người nói | hình ảnh):
{scenes}
Trả về JSON: {{"characters": [{{"name": "...", "kind": "nguoi", "look": "...", "voice": "..."}}], "locations": [{{"name": "...", "look": "...",
"aliases": ["..."]}}], "scenes": {{"<id>": {{"location": "...", "characters": ["..."]}}}}}}"""


def slug(text: str) -> str:
    text = unicodedata.normalize("NFD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^0-9a-zA-Z]+", "-", text).strip("-").lower()[:40] or "x"


def empty() -> dict:
    return {"characters": [], "locations": []}


def _clean_entries(items: object, limit: int, extra_keys: tuple[str, ...] = ()) -> list[dict]:
    out, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:40]
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        entry = {"name": name, "look": str(item.get("look") or "").strip()[:500]}
        if "voice" in extra_keys:
            entry["voice"] = str(item.get("voice") or "").strip()[:200]
        if "kind" in extra_keys:
            entry["kind"] = kinds.guess(name, entry["look"], item.get("kind"))
        if "aliases" in extra_keys:
            entry["aliases"] = [str(a).strip()[:60] for a in item.get("aliases") or [] if str(a).strip()][:6]
        out.append(entry)
        if len(out) >= limit:
            break
    return out


def merge(film: dict, characters: object, locations: object, cast: list[dict]) -> dict:
    """Merge new entries into film["identity"], keeping existing images and edited looks."""
    ident = film.get("identity") or empty()
    by_name = {c["name"].lower(): c for c in ident["characters"]}
    cast_by_name = {c["name"].lower(): c for c in cast}
    for entry in _clean_entries(characters, MAX_CHARACTERS, ("voice", "kind")):
        old = by_name.get(entry["name"].lower())
        member = cast_by_name.get(entry["name"].lower())
        if member:
            entry["kind"] = kinds.of(member)   # the library character's kind is the user's choice
        if old:
            old["look"] = old.get("look") or entry["look"]
            old["voice"] = old.get("voice") or entry["voice"]   # a voice, once given, never changes
            old["kind"] = kinds.normalize(old.get("kind")) or entry["kind"]
            continue
        ident["characters"].append({**entry, "cid": member["id"] if member else None, "portrait": None,
                                    "status": "idle", "error": None})
        by_name[entry["name"].lower()] = ident["characters"][-1]
    for member in cast:  # cast always present, even if the writer forgot them
        if member["name"].lower() not in by_name:
            ident["characters"].append({"name": member["name"], "look": member.get("description") or "",
                                        "kind": kinds.of(member), "cid": member["id"], "portrait": None, "status": "idle", "error": None})
    loc_names = {loc["name"].lower(): loc for loc in ident["locations"]}
    for entry in _clean_entries(locations, MAX_LOCATIONS, ("aliases",)):
        old = loc_names.get(entry["name"].lower())
        if old:
            old["aliases"] = sorted(set(old.get("aliases") or []) | set(entry.get("aliases") or []))[:8]
            old["look"] = old.get("look") or entry["look"]
            continue
        ident["locations"].append({**entry, "image": None, "status": "idle", "error": None})
        loc_names[entry["name"].lower()] = ident["locations"][-1]
    ident["characters"] = ident["characters"][:MAX_CHARACTERS + len(cast)]
    ident["locations"] = ident["locations"][:MAX_LOCATIONS]
    return ident


# ---- matching a scene to identity entries ---------------------------------------------
def scene_people(ident: dict, scene: dict) -> list[dict]:
    """Characters on screen: listed ones, the speaker, and names mentioned in the action."""
    names = {n.lower() for n in scene.get("characters") or []}
    if scene.get("speaker"):
        names.add(scene["speaker"].lower())
    text = f" {scene.get('shot', '')} ".lower()
    out = []
    for c in ident.get("characters") or []:
        n = c["name"].lower()
        if n in names or re.search(rf"(?<![\w]){re.escape(n)}(?![\w])", text):
            out.append(c)
    return out[:4]


def scene_location(ident: dict, scene: dict) -> dict | None:
    where = (scene.get("location") or "").lower()
    if not where:
        return None
    best, best_len = None, 0
    for loc in ident.get("locations") or []:
        for name in [loc["name"], *(loc.get("aliases") or [])]:
            n = name.lower()
            if n and (n == where or n in where) and len(n) > best_len:
                best, best_len = loc, len(n)
    return best


# ---- Muse calls ---------------------------------------------------------------------------
def analyze(lib: Library, client: MuseClient, fid: str, chat: Callable[[MuseClient, str], dict]) -> dict:
    """Extract characters/locations from an existing script (e.g. written before identities
    existed, or imported) and tag every scene with them. Chunked for long films."""
    film = lib.film(fid)
    cast = [lib.character(c) for c in film["cast"] if lib.char_dir(c).exists()]
    from .writer import PHOTO_NOTE  # local import: writer imports films, which imports identity
    cast_text = "\n".join(f"- {c['name']}" + (f" ({PHOTO_NOTE})" if c.get("photos") else "")
                          + f": {c.get('description') or ''}" for c in cast) or "- (không có)"
    rows = [(s["id"], s) for e in film.get("episodes") or [] for s in e["scenes"]]
    tags: dict[str, dict] = {}
    for start in range(0, len(rows), 80):
        lib.update_film(fid, identity_status=f"Đang đọc kịch bản {start + 1}-{min(len(rows), start + 80)}/{len(rows)} cảnh")
        lines = "\n".join(f"{sid} | {s.get('location', '')} | {', '.join(s.get('characters') or [])}"
                          f"{' / ' + s['speaker'] if s.get('speaker') else ''} | {s.get('shot', '')[:160]}"
                          for sid, s in rows[start:start + 80])
        data = chat(client, ANALYZE_PROMPT.format(title=film["title"], cast=cast_text, scenes=lines))
        film = lib.film(fid)
        film["identity"] = merge(film, data.get("characters"), data.get("locations"), cast)
        lib.save_film(film)
        if isinstance(data.get("scenes"), dict):
            tags.update({k: v for k, v in data["scenes"].items() if isinstance(v, dict)})
    with lib.lock:
        film = lib.film(fid)
        known = {c["name"].lower(): c["name"] for c in film["identity"]["characters"]}
        for ep in film.get("episodes") or []:
            for scene in ep["scenes"]:
                tag = tags.get(scene["id"]) or {}
                if tag.get("location"):
                    scene["location"] = str(tag["location"])[:200]
                names = [known[n.lower()] for n in tag.get("characters") or [] if isinstance(n, str) and n.lower() in known]
                if names:
                    scene["characters"] = names[:4]
        film["identity_status"] = ""
        return lib.save_film(film)


def _wait(client: MuseClient, task: str, dest: Path, timeout: float = 600) -> Path:
    from .characters import _wait_image
    return _wait_image(client, task, dest, time.sleep, timeout)


def draw(lib: Library, client: MuseClient, fid: str, style: str, only: list[str] | None = None) -> dict:
    """Draw missing portraits (invented characters) and location images, one by one."""
    film = lib.film(fid)
    folder = lib.film_dir(fid) / "identity"
    folder.mkdir(parents=True, exist_ok=True)
    ident = film.get("identity") or empty()
    todo = [("c", c["name"]) for c in ident["characters"] if not c.get("cid") and (only and c["name"] in only or
                                                                                    not only and not c.get("portrait"))]
    todo += [("l", loc["name"]) for loc in ident["locations"] if (only and loc["name"] in only) or
             (not only and not loc.get("image"))]
    for n, (kind, name) in enumerate(todo, start=1):
        lib.update_film(fid, identity_status=f"Đang vẽ bộ nhận diện {n}/{len(todo)}: {name}")
        _set(lib, fid, kind, name, status="working", error=None)
        try:
            entry = _get(lib.film(fid), kind, name)
            if kind == "c":
                prompt = kinds.PORTRAIT.get(kinds.of(entry), PORTRAIT_PROMPT).format(
                    name=name, look=entry.get("look") or "", style=style)
                task = client.create_image(prompt, [], "3:4")
            else:
                prompt = LOCATION_PROMPT.format(name=name, look=entry.get("look") or "", style=style,
                                                aspect=film["aspect"])
                task = client.create_image(prompt, [], film["aspect"])
            dest = folder / f"{'nv' if kind == 'c' else 'bc'}-{slug(name)}-{int(time.time())}.webp"
            _wait(client, task, dest)
            old = entry.get("portrait" if kind == "c" else "image")
            _set(lib, fid, kind, name, status="done", **{"portrait" if kind == "c" else "image": dest.name})
            if old and old != dest.name:
                (folder / old).unlink(missing_ok=True)
        except (ApiError, FactoryError, OSError, ValueError) as exc:
            _set(lib, fid, kind, name, status="failed", error=str(exc)[:200])
    return lib.update_film(fid, identity_status="")


def _get(film: dict, kind: str, name: str) -> dict:
    items = (film.get("identity") or empty())["characters" if kind == "c" else "locations"]
    for item in items:
        if item["name"] == name:
            return item
    raise LookupError(name)


def _set(lib: Library, fid: str, kind: str, name: str, **changes: object) -> None:
    with lib.lock:
        film = lib.film(fid)
        _get(film, kind, name).update(changes)
        lib.save_film(film)


def edit(lib: Library, fid: str, body: dict) -> dict:
    """Editor changes: look text of a character/location, add a location, remove an entry."""
    kind = "c" if body.get("kind") == "character" else "l"
    name = str(body.get("name") or "").strip()
    with lib.lock:
        film = lib.film(fid)
        ident = film.get("identity") or empty()
        items = ident["characters" if kind == "c" else "locations"]
        if body.get("remove"):
            items[:] = [i for i in items if i["name"] != name]
        elif body.get("add"):
            if not name:
                raise FactoryError("Cần có tên")
            if any(i["name"].lower() == name.lower() for i in items):
                raise FactoryError("Tên này đã có")
            entry = {"name": name[:40], "look": str(body.get("look") or "")[:500], "status": "idle", "error": None}
            entry.update({"cid": None, "portrait": None, "kind": kinds.guess(name, entry["look"], body.get("subject"))}
                         if kind == "c" else {"image": None, "aliases": []})
            items.append(entry)
        else:
            entry = _get(film, kind, name)
            if body.get("look") is not None:
                entry["look"] = str(body["look"]).strip()[:500]
            if kind == "c" and body.get("voice") is not None:
                entry["voice"] = str(body["voice"]).strip()[:200]
            if kind == "c" and kinds.normalize(body.get("subject")):
                entry["kind"] = kinds.normalize(body.get("subject"))   # "kind" is taken: character|location
        film["identity"] = ident
        return lib.save_film(film)


def ref_paths(lib: Library, film: dict, entry: dict, kind: str) -> list[str]:
    key = "portrait" if kind == "c" else "image"
    if entry.get(key):
        path = lib.film_dir(film["id"]) / "identity" / entry[key]
        if path.is_file():
            return [str(path)]
    return []


def dump(ident: dict) -> str:
    return json.dumps(ident, ensure_ascii=False)
