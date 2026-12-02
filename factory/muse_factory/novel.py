"""Novel -> film adaptation ("Chuyển thể tiểu thuyết").

A novel is prose, often hundreds of thousands of characters, so it is adapted in stages that
can stop and resume (the text lives in films/<fid>/tieu-thuyet.txt, progress in film["novel"]):

1. `split_chapters`: "Chương 1", "Hồi 2", "Chapter 3", "Quyển 1"... headings (else ~12k-character parts),
   at most MAX_EPISODES groups: one group of chapters = one episode.
2. `digest`: the writer reads each group (in DIGEST_CHUNK pieces) and keeps what a film needs:
   summary, dramatic beats in order, the key lines of dialogue verbatim, who and where.
3. `novel_bible`: one bible across the whole book (characters with aliases, fixed looks and
   voices, locations, world), so faces and costumes hold from the first chapter to the last.
4. Each group becomes an episode through the regular screenwriter (`writer._write_episode`):
   the outline is the chapter's beats + quotes with a faithful-adaptation instruction, so the
   scenes get the same camera, continuity, face and voice locks as any other film.

Rights: adapting someone else's book needs their permission; the form asks the user to confirm
it (`rights`), and nothing runs without that confirmation.
"""

from __future__ import annotations

import re
import zipfile
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Callable
from xml.etree import ElementTree as ET

from . import docs, identity
from .client import ApiError, MuseClient
from .errors import FactoryError
from .library import Library

SOURCE = "tieu-thuyet.txt"
MAX_CHARS = 3_000_000           # ~ a 1500-page book
MAX_UPLOAD = 25 * 1024 * 1024    # sent base64 in a JSON body (Studio MAX_BODY 40 MB)
DIGEST_CHUNK = 9000             # characters of prose per writer request
PART_CHARS = 12000              # a book without chapter headings is cut into parts this long
MAX_GROUPS = 60                 # = films.MAX_EPISODES: one group of chapters per episode
MAX_BEATS = 14
MAX_QUOTES = 10
NOVEL_EXTS = (".txt", ".md", ".docx", ".pdf", ".epub")
_HEADING = re.compile(
    r"(?im)^[ \t]*(?:#+[ \t]*)?(?:chương|chuong|chapter|hồi|hoi|quyển|quyen|tiết|phần|phan)[ \t]+"
    r"(?:\d+|[ivxlcdm]+|thứ[ \t]+[a-zà-ỹ]+|[a-zà-ỹ]+)\b[^\n]{0,120}$")

DIGEST_PROMPT = """Bạn là biên kịch chuyển thể tiểu thuyết thành phim. Đọc đoạn truyện sau ({where}) và ghi lại
những gì phim cần, TRUNG THÀNH với truyện (không bịa thêm sự kiện, không đổi tên).
{previous}
--- ĐOẠN TRUYỆN ---
{text}
--- HẾT ---
Trả về JSON:
{{"summary": "tóm tắt đoạn này 2-4 câu",
 "beats": ["các nhịp kịch tính theo đúng thứ tự, mỗi nhịp là một hành động NHÌN THẤY được: ai làm gì, ở đâu"],
 "quotes": [{{"speaker": "tên", "line": "câu thoại quan trọng NGUYÊN VĂN trong truyện"}}],
 "characters": [{{"name": "tên chính", "aliases": ["biệt danh, cách gọi khác"], "look": "ngoại hình, trang phục được tả trong truyện", "voice": "giọng nói nếu truyện có tả"}}],
 "places": [{{"name": "tên bối cảnh", "look": "không gian, đồ vật, ánh sáng được tả"}}]}}
Tối đa {beats} nhịp và {quotes} câu thoại; bỏ qua đoạn kể lể, giữ những gì quay được."""

BIBLE_PROMPT = """Lập "kinh thánh phim" cho bản chuyển thể tiểu thuyết "{title}" ({groups} tập, mỗi tập là một phần truyện).
Tóm tắt từng phần:
{digests}
Nhân vật xuất hiện (gộp các tên gọi khác nhau của cùng một người):
{people}
Bối cảnh xuất hiện:
{places}
Nhân vật có sẵn ảnh (giữ đúng tên):
{cast}
Phong cách hình ảnh: {style}
Trả về JSON:
{{"logline": "1 câu về cả câu chuyện", "world": "thời đại, nơi chốn, không khí chung",
 "characters": [{{"name": "tên chính dùng trong phim", "aliases": ["tên gọi khác"], "role": "vai trò",
   "want": "khao khát", "secret": "bí mật", "look": "giới tính, tuổi, khuôn mặt, tóc, vóc dáng, TRANG PHỤC mặc định cụ thể — cố định cả phim, theo truyện",
   "voice": "giọng cố định: nam/nữ, tuổi, âm sắc, vùng miền, tốc độ"}}],
 "locations": [{{"name": "tên ngắn", "look": "không gian, đồ đạc, màu, ánh sáng — cố định"}}]}}
Chỉ giữ nhân vật và bối cảnh thật sự có trong truyện; nhân vật phụ thoáng qua thì bỏ."""


# ---- reading the book ---------------------------------------------------------------------
class _Text(HTMLParser):
    """Visible text of an (X)HTML chapter, paragraphs on their own lines."""

    BLOCKS = {"p", "div", "br", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "blockquote", "section"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def _epub(data: bytes) -> str:
    """Chapters of an EPUB in reading order (the OPF spine)."""
    with zipfile.ZipFile(BytesIO(data)) as z:
        container = ET.fromstring(z.read("META-INF/container.xml"))
        opf_path = next(el.get("full-path") for el in container.iter() if el.tag.endswith("rootfile"))
        opf = ET.fromstring(z.read(opf_path))
        base = PurePosixPath(opf_path).parent
        items = {el.get("id"): el.get("href") for el in opf.iter() if el.tag.endswith("item")}
        order = [el.get("idref") for el in opf.iter() if el.tag.endswith("itemref")]
        texts = []
        for ref in order:
            href = items.get(ref)
            if not href:
                continue
            parser = _Text()
            parser.feed(z.read(str(base / href)).decode("utf-8", "replace"))
            texts.append("".join(parser.parts))
    return "\n\n".join(texts)


def read_book(filename: str, data: bytes) -> str:
    """Plain text of a novel file (.txt .md .docx .pdf .epub), blank lines between paragraphs."""
    ext = Path(filename).suffix.lower()
    if ext not in NOVEL_EXTS:
        raise FactoryError("Truyện nhận file .txt, .docx, .pdf, .epub hoặc .md")
    if len(data) > MAX_UPLOAD:
        raise FactoryError("File truyện tối đa 25 MB")
    try:
        if ext in (".txt", ".md"):
            text = docs._decode(data)
        elif ext == ".pdf":
            text = docs._pdf(data)
        elif ext == ".epub":
            text = _epub(data)
        else:
            with zipfile.ZipFile(BytesIO(data)) as z:
                text = docs._docx(z)
    except (zipfile.BadZipFile, ET.ParseError, KeyError, StopIteration):
        raise FactoryError(f"Không đọc được {filename}: file hỏng hoặc không đúng định dạng") from None
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()
    if not text:
        raise FactoryError(f"{filename} không có chữ đọc được")
    return text[:MAX_CHARS]


def split_chapters(text: str) -> list[dict]:
    """[{"title", "text"}] per chapter (headings), else per ~PART_CHARS part; text before the
    first heading (a prologue) is kept as its own chapter when it is long enough."""
    text = text.strip()
    marks = [m for m in _HEADING.finditer(text)]
    chapters: list[dict] = []
    if len(marks) >= 2:
        head = text[:marks[0].start()].strip()
        if len(head) > 800:
            chapters.append({"title": "Mở đầu", "text": head})
        for i, m in enumerate(marks):
            body = text[m.end():marks[i + 1].start() if i + 1 < len(marks) else len(text)].strip()
            if body:
                chapters.append({"title": m.group(0).strip(" #\t")[:80], "text": body})
    if not chapters:
        paras = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
        part: list[str] = []
        for p in paras:
            part.append(p)
            if sum(len(x) for x in part) >= PART_CHARS:
                chapters.append({"title": f"Phần {len(chapters) + 1}", "text": "\n\n".join(part)})
                part = []
        if part:
            chapters.append({"title": f"Phần {len(chapters) + 1}", "text": "\n\n".join(part)})
    return chapters


def group_chapters(chapters: list[dict], limit: int = MAX_GROUPS) -> list[dict]:
    """At most `limit` episodes: consecutive chapters share one when the book is longer.
    [{"title", "chapters": [i, ...], "chars"}]"""
    per = max(1, -(-len(chapters) // limit))
    groups = []
    for i in range(0, len(chapters), per):
        idx = list(range(i, min(i + per, len(chapters))))
        first, last = chapters[idx[0]]["title"], chapters[idx[-1]]["title"]
        groups.append({"title": first if len(idx) == 1 else f"{first} – {last}", "chapters": idx,
                       "chars": sum(len(chapters[k]["text"]) for k in idx)})
    return groups


def scene_plan(groups: list[dict], total: int, lo: int = 4, hi: int = 30) -> list[int]:
    """`total` scenes spread over the episodes by how much story each holds (long chapters get
    more screen time), each between lo and hi."""
    chars = sum(g["chars"] for g in groups) or 1
    counts = [max(lo, min(hi, round(total * g["chars"] / chars))) for g in groups]
    return counts


def chunks(text: str, size: int = DIGEST_CHUNK) -> list[str]:
    """Prose cut at paragraph ends, each piece at most ~size characters."""
    out, cur = [], ""
    for para in re.split(r"(\n\s*\n)", text):
        if len(cur) + len(para) > size and cur.strip():
            out.append(cur.strip())
            cur = ""
        while len(para) > size:          # a giant paragraph: cut at a sentence end near the limit
            cut = max(para.rfind(". ", 0, size), para.rfind("\n", 0, size), size // 2)
            out.append(para[:cut + 1].strip())
            para = para[cut + 1:]
        cur += para
    if cur.strip():
        out.append(cur.strip())
    return out


# ---- adaptation ---------------------------------------------------------------------------
def source_path(lib: Library, fid: str) -> Path:
    return lib.film_dir(fid) / SOURCE


def start(lib: Library, fid: str, text: str, minutes_per_chapter: float) -> dict:
    """Save the book with the film and plan the episodes (one group of chapters each)."""
    chapters = split_chapters(text)
    if not chapters:
        raise FactoryError("Truyện trống")
    groups = group_chapters(chapters)
    per = max(0.5, min(5.0, float(minutes_per_chapter or 2)))
    counts = scene_plan(groups, round(per * 6 * len(groups)))
    path = source_path(lib, fid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return lib.update_film(fid, novel={"chapters": [{"title": c["title"], "chars": len(c["text"])} for c in chapters],
                                       "groups": groups, "digests": [], "minutes_per_chapter": per},
                           episodes_planned=len(groups), scene_counts=counts, scenes_per_episode=max(counts),
                           split="custom", source_script=None)


def _clean_list(items: object, keys: tuple[str, ...], limit: int) -> list[dict]:
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and str(item.get(keys[0]) or "").strip():
            out.append({k: (item.get(k) if k == "aliases" else str(item.get(k) or "").strip()[:400]) for k in keys})
    return out[:limit]


def digest(client: MuseClient, chat: Callable[[MuseClient, str], dict], title: str, text: str,
           previous: str) -> dict:
    """What a film needs from one chapter group: summary, beats, quotes, people, places."""
    out: dict = {"summary": "", "beats": [], "quotes": [], "characters": [], "places": []}
    pieces = chunks(text)
    for k, piece in enumerate(pieces, start=1):
        where = title + (f", đoạn {k}/{len(pieces)}" if len(pieces) > 1 else "")
        context = previous + (f"\nĐoạn trước trong chương: {out['summary']}" if out["summary"] else "")
        raw = chat(client, DIGEST_PROMPT.format(where=where, text=piece, beats=MAX_BEATS, quotes=MAX_QUOTES,
                                                previous=f"Truyện trước đó: {context}" if context.strip() else ""))
        summary = str(raw.get("summary") or "").strip()
        out["summary"] = (out["summary"] + " " + summary).strip()[:1200]
        out["beats"] += [str(b).strip()[:300] for b in raw.get("beats") or [] if str(b).strip()]
        out["quotes"] += _clean_list(raw.get("quotes"), ("speaker", "line"), MAX_QUOTES)
        out["characters"] += _clean_list(raw.get("characters"), ("name", "aliases", "look", "voice"), 20)
        out["places"] += _clean_list(raw.get("places"), ("name", "look"), 12)
    # a chapter in many pieces: keep its arc, but no more than one episode can show
    out["beats"] = _spread(out["beats"], MAX_BEATS * 2)
    out["quotes"] = _spread(out["quotes"], MAX_QUOTES)
    return out


def _spread(items: list, limit: int) -> list:
    """`limit` items evenly across the list (beginning, middle and end of a chapter survive)."""
    if len(items) <= limit:
        return items
    step = len(items) / limit
    return [items[int(i * step)] for i in range(limit)]


def _merge_people(digests: list[dict]) -> str:
    seen: dict[str, dict] = {}
    for d in digests:
        for c in d.get("characters") or []:
            entry = seen.setdefault(c["name"].lower(), {"name": c["name"], "aliases": set(), "look": "", "voice": ""})
            entry["aliases"] |= {str(a).strip() for a in c.get("aliases") or [] if str(a).strip()}
            entry["look"] = entry["look"] or c.get("look") or ""
            entry["voice"] = entry["voice"] or c.get("voice") or ""
    return "\n".join(f"- {e['name']}" + (f" (còn gọi: {', '.join(sorted(e['aliases']))[:200]})" if e["aliases"] else "")
                     + (f": {e['look'][:200]}" if e["look"] else "") + (f"; giọng: {e['voice'][:100]}" if e["voice"] else "")
                     for e in list(seen.values())[:40]) or "- (chưa rõ)"


def outline(group: dict, d: dict, n: int) -> dict:
    """The episode outline the screenwriter follows: the chapter's own beats and lines."""
    quotes = "; ".join(f'{q["speaker"]}: "{q["line"]}"' for q in d.get("quotes") or [])
    beats = " → ".join(d.get("beats") or []) or d.get("summary") or ""
    return {"n": n, "title": group["title"],
            "hook": (d.get("beats") or [d.get("summary") or ""])[0][:200],
            "beats": ("CHUYỂN THỂ TRUNG THÀNH chương truyện, giữ đúng sự kiện và thứ tự, không bịa thêm tình tiết. "
                      f"Tóm tắt: {d.get('summary', '')} Các nhịp: {beats}."
                      + (f" Giữ nguyên các câu thoại gốc (chia cho đúng người nói): {quotes}." if quotes else "")),
            "twist": "", "cliffhanger": (d.get("beats") or [""])[-1][:200]}


def write_novel(lib: Library, client: MuseClient, fid: str, chat: Callable[[MuseClient, str], dict],
                should_stop: Callable[[], bool] = lambda: False) -> dict:
    """Digest every chapter group, build the bible, then write each episode. Resumable at every
    step (digests and episodes already done are kept)."""
    from .films import style_text
    from .writer import _cast, _write_episode
    film = lib.film(fid)
    book = film.get("novel") or {}
    if not book.get("groups"):
        raise FactoryError("Phim này không có truyện để chuyển thể")
    chapters = split_chapters(source_path(lib, fid).read_text(encoding="utf-8"))
    groups, digests = book["groups"], list(book.get("digests") or [])
    lib.update_film(fid, script_status="writing", script_error=None)
    try:
        for i in range(len(digests), len(groups)):
            if should_stop():
                return lib.update_film(fid, script_status="failed", script_step="",
                                       script_error="Đã dừng. Bấm Viết tiếp để đọc tiếp truyện.")
            g = groups[i]
            lib.update_film(fid, script_step=f"Đọc truyện {i + 1}/{len(groups)}: {g['title'][:40]}")
            text = "\n\n".join(chapters[k]["text"] for k in g["chapters"] if k < len(chapters))
            previous = " ".join(d.get("summary", "") for d in digests[-3:])[-1500:]
            digests.append(digest(client, chat, g["title"], text, previous))
            film = lib.film(fid)
            film["novel"]["digests"] = digests
            lib.save_film(film)
        film = lib.film(fid)
        if not film.get("bible"):
            lib.update_film(fid, script_step="Lập kinh thánh truyện: nhân vật, ngoại hình, giọng, bối cảnh")
            _cast_list, _names, cast_text = _cast(lib, film)
            bible = chat(client, BIBLE_PROMPT.format(
                title=film["title"], groups=len(groups), style=style_text(film), cast=cast_text,
                digests="\n".join(f"- Tập {n}: {g['title']}: {d.get('summary', '')[:500]}"
                                  for n, (g, d) in enumerate(zip(groups, digests), start=1))[:24000],
                people=_merge_people(digests),
                places="\n".join(f"- {p['name']}: {p.get('look', '')[:150]}"
                                 for d in digests for p in d.get("places") or [])[:6000] or "- (chưa rõ)"))
            bible["episodes"] = [outline(g, d, n) for n, (g, d) in enumerate(zip(groups, digests), start=1)]
            cast = [lib.character(c) for c in film["cast"] if lib.char_dir(c).exists()]
            film["identity"] = identity.merge(film, bible.get("characters"), bible.get("locations"), cast)
            film["bible"] = bible
            film = lib.save_film(film)
        _cast_list, names, cast_text = _cast(lib, film)
        episodes = list(film.get("episodes") or [])
        warnings = list(film.get("script_warnings") or [])
        for ep in range(len(episodes) + 1, len(groups) + 1):
            if should_stop():
                break
            lib.update_film(fid, script_step=f"Viết tập {ep}/{len(groups)}")
            episode, warning = _write_episode(client, film, film["bible"], ep, episodes, names, cast_text)
            episode["title"] = groups[ep - 1]["title"]
            episodes.append(episode)
            if warning:
                warnings.append(warning)
            lib.update_film(fid, episodes=episodes, script_warnings=warnings)
        return lib.update_film(fid, script_status="ready", script_step="")
    except (ApiError, FactoryError) as exc:
        film = lib.film(fid)
        where = (f"tập {len(film.get('episodes') or []) + 1}" if film.get("bible")
                 else f"phần truyện {len((film.get('novel') or {}).get('digests') or []) + 1}")
        lib.update_film(fid, script_status="failed", script_step="",
                        script_error=f"Dừng ở {where}: {str(exc)[:200]}. Bấm Viết tiếp để làm tiếp.")
        raise
