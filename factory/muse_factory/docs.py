"""Plain text out of documents people attach to a quick video (Word, Excel, PowerPoint, PDF, text).

Stdlib only: the Office formats are zipped XML; PDF text is read from the content streams
(Flate-decoded, ToUnicode CMaps for embedded fonts). Good enough for Muse to read a brief.
"""

from __future__ import annotations

import csv
import posixpath
import re
import zipfile
import zlib
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET

from .errors import FactoryError

MAX_DOC_BYTES = 30 * 1024 * 1024
MAX_DOC_CHARS = 12000          # per document, what Muse reads
MAX_TOTAL_CHARS = 16000        # all documents of one video together
TEXT_EXTS = (".txt", ".md", ".csv", ".tsv", ".srt", ".vtt", ".json")
DOC_EXTS = (".docx", ".xlsx", ".pptx", ".pdf", *TEXT_EXTS)
_OLD = {".doc": ".docx", ".xls": ".xlsx", ".ppt": ".pptx"}


def extract_text(filename: str, data: bytes) -> str:
    ext = Path(filename).suffix.lower()
    if ext in _OLD:
        raise FactoryError(f"File {ext} đời cũ chưa đọc được. Mở bằng Office rồi lưu lại thành {_OLD[ext]}.")
    if ext not in DOC_EXTS:
        raise FactoryError("Tài liệu nhận Word (.docx), Excel (.xlsx), PowerPoint (.pptx), PDF hoặc .txt/.csv/.md")
    if len(data) > MAX_DOC_BYTES:
        raise FactoryError("Tài liệu tối đa 30 MB")
    try:
        if ext in TEXT_EXTS:
            text = _decode(data)
        elif ext == ".pdf":
            text = _pdf(data)
        else:
            with zipfile.ZipFile(BytesIO(data)) as z:
                text = {".docx": _docx, ".xlsx": _xlsx, ".pptx": _pptx}[ext](z)
    except (zipfile.BadZipFile, ET.ParseError, KeyError):
        raise FactoryError(f"Không đọc được {filename}: file hỏng hoặc không đúng định dạng") from None
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()
    if not text:
        raise FactoryError(f"{filename} không có chữ đọc được (PDF scan ảnh thì hãy chụp ảnh gửi kèm)")
    return text[:MAX_DOC_CHARS]


def docs_block(docs: list[dict]) -> str:
    """[{name, text}] -> one block appended to the idea Muse plans from."""
    parts: list[str] = []
    left = MAX_TOTAL_CHARS
    for d in docs:
        text = str(d.get("text") or "").strip()[:left]
        if not text:
            continue
        parts.append(f"--- {str(d.get('name') or 'tài liệu')[:80]} ---\n{text}")
        left -= len(text)
        if left <= 0:
            break
    if not parts:
        return ""
    return ("\n\nTÀI LIỆU ĐÍNH KÈM (lấy nội dung, số liệu, lời thoại từ đây; chỉ giữ ý chính vừa với "
            "thời lượng video):\n" + "\n\n".join(parts))


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            text = data.decode(enc)
            if enc == "utf-16" and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
                continue
            return text
        except UnicodeDecodeError:
            continue
    return data.decode("cp1258", errors="replace")


# ---- Office (zipped XML) ---------------------------------------------------------------
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _docx(z: zipfile.ZipFile) -> str:
    names = ["word/document.xml"] + sorted(n for n in z.namelist()
                                           if re.match(r"word/(header|footer|footnotes)\d*\.xml$", n))
    out: list[str] = []
    for name in names:
        if name not in z.namelist():
            continue
        for p in ET.fromstring(z.read(name)).iter():
            if _local(p.tag) != "p":
                continue
            line = []
            for el in p.iter():
                tag = _local(el.tag)
                if tag == "t" and el.text:
                    line.append(el.text)
                elif tag == "tab":
                    line.append("\t")
                elif tag in ("br", "cr"):
                    line.append("\n")
            out.append("".join(line))
    return "\n".join(out)


def _col(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]*", ref).group(0):  # type: ignore[union-attr]
        n = n * 26 + ord(ch) - 64
    return n


def _shared_strings(z: zipfile.ZipFile) -> list[str]:
    shared: list[str] = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")):
            shared.append("".join(t.text or "" for t in si.iter() if _local(t.tag) == "t"))
    return shared


def _sheets(z: zipfile.ZipFile) -> list[str]:
    return sorted((n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)),
                  key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))  # type: ignore[union-attr]


def _sheet_rows(z: zipfile.ZipFile, name: str, shared: list[str]) -> list[tuple[int, dict[int, str]]]:
    """(1-based row number, {column: text}) for every non-empty row of one sheet."""
    rows: list[tuple[int, dict[int, str]]] = []
    for row in ET.fromstring(z.read(name)).iter():
        if _local(row.tag) != "row":
            continue
        cells: dict[int, str] = {}
        for c in row:
            if _local(c.tag) != "c":
                continue
            kind = c.get("t", "")
            value = ""
            for el in c:
                tag = _local(el.tag)
                if tag == "v" and el.text is not None:
                    value = el.text
                elif tag == "is":
                    value = "".join(t.text or "" for t in el.iter() if _local(t.tag) == "t")
            if kind == "s" and value.isdigit() and int(value) < len(shared):
                value = shared[int(value)]
            elif kind == "b":
                value = "TRUE" if value == "1" else "FALSE"
            if value.strip():
                cells[_col(c.get("r", "")) or len(cells) + 1] = value.strip()
        if cells:
            rows.append((int(row.get("r") or len(rows) + 1), cells))
    return rows


def _xlsx(z: zipfile.ZipFile) -> str:
    shared = _shared_strings(z)
    sheets = _sheets(z)
    out: list[str] = []
    for i, name in enumerate(sheets, start=1):
        if len(sheets) > 1:
            out.append(f"[Trang tính {i}]")
        for _r, cells in _sheet_rows(z, name, shared):
            out.append(" | ".join(cells[k] for k in sorted(cells)))
    return "\n".join(out)


def _pptx(z: zipfile.ZipFile) -> str:
    slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                    key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))  # type: ignore[union-attr]
    out: list[str] = []
    for i, name in enumerate(slides, start=1):
        out.append(f"[Trang chiếu {i}]")
        for p in ET.fromstring(z.read(name)).iter():
            if _local(p.tag) == "p":
                line = "".join(t.text or "" for t in p.iter() if _local(t.tag) == "t")
                if line.strip():
                    out.append(line)
    return "\n".join(out)


# ---- PDF ---------------------------------------------------------------------------------
_OBJ = re.compile(rb"(\d+)\s+(\d+)\s+obj\b(.*?)\bendobj", re.S)
_STREAM = re.compile(rb"stream\r?\n(.*?)\r?\n?endstream", re.S)


def _inflate(raw: bytes) -> bytes:
    try:
        return zlib.decompress(raw)
    except zlib.error:
        try:
            return zlib.decompressobj().decompress(raw)  # tolerate trailing garbage
        except zlib.error:
            return b""


def _objects(data: bytes) -> dict[int, tuple[bytes, bytes | None]]:
    """obj number -> (dictionary text, decoded stream or None), incl. objects inside ObjStm."""
    objs: dict[int, tuple[bytes, bytes | None]] = {}
    for m in _OBJ.finditer(data):
        body = m.group(3)
        sm = _STREAM.search(body)
        head = body[:sm.start()] if sm else body
        stream = None
        if sm:
            raw = sm.group(1)
            stream = _inflate(raw) if b"FlateDecode" in head else (raw if b"/Filter" not in head else b"")
        objs[int(m.group(1))] = (head, stream)
    for head, stream in list(objs.values()):
        if b"/ObjStm" not in head or not stream:
            continue
        first = re.search(rb"/First\s+(\d+)", head)
        count = re.search(rb"/N\s+(\d+)", head)
        if not first or not count:
            continue
        nums = list(map(int, stream[:int(first.group(1))].split()))
        pairs = list(zip(nums[0::2], nums[1::2]))[:int(count.group(1))]
        base = int(first.group(1))
        for k, (num, off) in enumerate(pairs):
            end = base + pairs[k + 1][1] if k + 1 < len(pairs) else len(stream)
            objs.setdefault(num, (stream[base + off:end], None))
    return objs


def _hex_units(h: bytes) -> bytes:
    h = re.sub(rb"\s", b"", h)
    if len(h) % 2:
        h += b"0"
    return bytes.fromhex(h.decode("ascii"))


def _cmap(text: bytes) -> tuple[dict[int, str], int]:
    """ToUnicode CMap -> (code -> text, code width in bytes)."""
    mapping: dict[int, str] = {}
    width = 1

    def uni(h: bytes) -> str:
        return _hex_units(h).decode("utf-16-be", errors="ignore")

    for block in re.findall(rb"beginbfchar(.*?)endbfchar", text, re.S):
        for src, dst in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]*)>", block):
            width = max(width, len(src) // 2)
            mapping[int(src, 16)] = uni(dst)
    for block in re.findall(rb"beginbfrange(.*?)endbfrange", text, re.S):
        for lo, hi, rest in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(\[[^\]]*\]|<[0-9A-Fa-f]*>)", block):
            width = max(width, len(lo) // 2)
            a, b = int(lo, 16), int(hi, 16)
            if b - a > 65535:
                continue
            if rest.startswith(b"["):
                for i, dst in enumerate(re.findall(rb"<([0-9A-Fa-f]*)>", rest)):
                    mapping[a + i] = uni(dst)
            else:
                start = _hex_units(rest[1:-1])
                for i in range(b - a + 1):
                    tail = int.from_bytes(start[-2:], "big") + i if len(start) >= 2 else i
                    mapping[a + i] = (start[:-2] + tail.to_bytes(2, "big")).decode("utf-16-be", errors="ignore")
    return mapping, width


def _literal(s: bytes, i: int) -> tuple[bytes, int]:
    """Parse a (...) string starting after '(' at s[i]; return bytes and index after ')'."""
    out = bytearray()
    depth = 1
    esc = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
    while i < len(s):
        c = s[i]
        if c == 0x5C:  # backslash
            i += 1
            if i >= len(s):
                break
            c = s[i]
            if c in esc:
                out.append(esc[c])
            elif 0x30 <= c <= 0x37:
                j = i
                while j < len(s) and j - i < 3 and 0x30 <= s[j] <= 0x37:
                    j += 1
                out.append(int(s[i:j], 8) & 0xFF)
                i = j - 1
            elif c in (10, 13):
                pass
            else:
                out.append(c)
        elif c == 0x28:
            depth += 1
            out.append(c)
        elif c == 0x29:
            depth -= 1
            if not depth:
                return bytes(out), i + 1
            out.append(c)
        else:
            out.append(c)
        i += 1
    return bytes(out), i


_TOKEN = re.compile(rb"\(|<(?!<)([0-9A-Fa-f\s]*)>|/([^\s/\[\]()<>{}%]+)|(-?\d*\.?\d+)|([A-Za-z'\"*]+)|\[|\]")


def _show(raw: bytes, cmap: tuple[dict[int, str], int] | None) -> str:
    if cmap and cmap[0]:
        mapping, width = cmap
        return "".join(mapping.get(int.from_bytes(raw[i:i + width], "big"), "")
                       for i in range(0, len(raw) - width + 1, width))
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="ignore")
    return raw.decode("cp1252", errors="replace")


def _content_text(stream: bytes, fonts: dict[bytes, tuple[dict[int, str], int]]) -> str:
    out: list[str] = []
    operands: list[object] = []
    font: tuple[dict[int, str], int] | None = None
    i = 0
    while True:
        m = _TOKEN.search(stream, i)
        if not m:
            break
        i = m.end()
        tok = m.group(0)
        if tok == b"(":
            raw, i = _literal(stream, i)
            operands.append(raw)
        elif m.group(1) is not None:
            operands.append(_hex_units(m.group(1)))
        elif m.group(2) is not None:
            operands.append(b"/" + m.group(2))
        elif m.group(3) is not None:
            operands.append(float(m.group(3)))
        elif tok in (b"[", b"]"):
            operands.append(tok)
        else:
            op = tok
            if op == b"Tf" and len(operands) >= 2 and isinstance(operands[-2], bytes):
                font = fonts.get(operands[-2][1:])  # type: ignore[index]
            elif op in (b"Tj", b"'", b'"') and operands and isinstance(operands[-1], bytes):
                if op != b"Tj":
                    out.append("\n")
                out.append(_show(operands[-1], font))  # type: ignore[arg-type]
            elif op == b"TJ":
                for item in operands:
                    if isinstance(item, bytes) and item not in (b"[", b"]") and not item.startswith(b"/"):
                        out.append(_show(item, font))
                    elif isinstance(item, float) and item < -200:
                        out.append(" ")
            elif op in (b"Td", b"TD", b"T*", b"ET"):
                if out and not out[-1].endswith("\n"):
                    out.append("\n" if op != b"Td" or (len(operands) >= 2 and operands[-1] != 0.0) else " ")
            elif op == b"BI":  # inline image: skip its data
                end = stream.find(b"EI", i)
                i = end + 2 if end >= 0 else len(stream)
            operands = []
    return "".join(out)


def _pdf(data: bytes) -> str:
    if not data.startswith(b"%PDF"):
        raise FactoryError("File PDF không hợp lệ")
    if b"/Encrypt" in data:
        raise FactoryError("PDF có đặt mật khẩu/khoá, hãy bỏ khoá rồi gửi lại")
    objs = _objects(data)
    cmaps: dict[int, tuple[dict[int, str], int]] = {}
    for num, (head, _) in objs.items():
        ref = re.search(rb"/ToUnicode\s+(\d+)\s+\d+\s+R", head)
        if ref and int(ref.group(1)) in objs and objs[int(ref.group(1))][1]:
            cmaps[num] = _cmap(objs[int(ref.group(1))][1] or b"")
    fonts: dict[bytes, tuple[dict[int, str], int]] = {}
    for head, _ in objs.values():
        for block in re.findall(rb"/Font\s*<<(.*?)>>", head, re.S):
            for name, num in re.findall(rb"/([^\s/]+)\s+(\d+)\s+\d+\s+R", block):
                if int(num) in cmaps:
                    fonts.setdefault(name, cmaps[int(num)])
    pages: list[int] = []
    for head, _ in objs.values():
        if re.search(rb"/Type\s*/Page\b", head):
            m = re.search(rb"/Contents\s*(\[[^\]]*\]|\d+\s+\d+\s+R)", head)
            if m:
                pages += [int(n) for n in re.findall(rb"(\d+)\s+\d+\s+R", m.group(1))]
    texts = [_content_text(objs[n][1] or b"", fonts) for n in pages if n in objs and objs[n][1]]
    return "\n\n".join(t.strip() for t in texts if t.strip())


# ---- batch import: one item per future video ----------------------------------------------
# A slide (its pictures + speaker notes), a spreadsheet row ("Header: value"), a Word paragraph
# block or table row (with the pictures placed in it), a PDF/text paragraph or prompt line.
MAX_UNITS = 500
UNIT_CHARS = 2000
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def extract_units(filename: str, data: bytes) -> list[dict]:
    """[{"text": str, "images": [(name, bytes)]}] in document order, at most MAX_UNITS."""
    ext = Path(filename).suffix.lower()
    if ext in _OLD:
        raise FactoryError(f"File {ext} đời cũ chưa đọc được. Mở bằng Office rồi lưu lại thành {_OLD[ext]}.")
    if ext not in DOC_EXTS:
        raise FactoryError("Tài liệu nhận Word (.docx), Excel (.xlsx), PowerPoint (.pptx), PDF hoặc .txt/.csv/.md")
    if len(data) > MAX_DOC_BYTES:
        raise FactoryError("Tài liệu tối đa 30 MB")
    try:
        if ext in TEXT_EXTS:
            units = _text_units(_decode(data), ext)
        elif ext == ".pdf":
            units = _text_units(_pdf(data), ext)
        else:
            with zipfile.ZipFile(BytesIO(data)) as z:
                units = {".docx": _docx_units, ".xlsx": _xlsx_units, ".pptx": _pptx_units}[ext](z)
    except (zipfile.BadZipFile, ET.ParseError, KeyError):
        raise FactoryError(f"Không đọc được {filename}: file hỏng hoặc không đúng định dạng") from None
    out = []
    for u in units:
        text = re.sub(r"[ \t ]+", " ", u["text"])
        text = re.sub(r"\n\s*\n+", "\n", text).strip()[:UNIT_CHARS]
        if text or u["images"]:
            out.append({"text": text, "images": u["images"]})
    if not out:
        raise FactoryError(f"{filename} không có chữ đọc được (PDF scan ảnh thì hãy chụp ảnh gửi kèm)")
    return out[:MAX_UNITS]


def _unit(text: str, images: list | None = None) -> dict:
    return {"text": text, "images": list(images or [])}


def _short(text: str) -> bool:
    """A heading or label: belongs to the next item rather than being a video of its own."""
    t = text.strip()
    return len(t) <= 60 and not re.search(r"[.!?…:;]$", t)


def _group(blocks: list[tuple[str, list, bool]]) -> list[dict]:
    """(text, images, is_heading) blocks -> units: headings and short labels prefix the next
    block, picture-only blocks join the block before them (or the next one at the start)."""
    units: list[dict] = []
    head: list[str] = []
    loose: list = []
    for text, images, heading in blocks:
        text = text.strip()
        if not text:
            if units and not head:
                units[-1]["images"] += images
            else:
                loose += images
            continue
        if heading or _short(text):
            head.append(text)
            loose += images
            continue
        units.append(_unit("\n".join([*head, text]), loose + images))
        head, loose = [], []
    if head or loose:
        units.append(_unit("\n".join(head), loose))
    return units


def _text_units(text: str, ext: str) -> list[dict]:
    if ext in (".csv", ".tsv"):
        rows = [r for r in csv.reader(text.splitlines(), delimiter="\t" if ext == ".tsv" else ",")
                if any(c.strip() for c in r)]
        return _table_units([dict(enumerate(r, start=1)) for r in rows])
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    filled = [ln.strip() for ln in text.splitlines() if ln.strip()]
    # a list of prompts (one per line) rather than prose in paragraphs
    if len(filled) >= 3 and len(paragraphs) <= len(filled) / 3 and sum(map(len, filled)) / len(filled) < 400:
        return [_unit(ln) for ln in filled]
    return _group([(p, [], False) for p in paragraphs])


def _table_units(rows: list[dict[int, str]], images: dict[int, list] | None = None) -> list[dict]:
    """First row with several cells = header; every later row -> 'Header: value; ...'.
    images: row index (0 = first row) -> pictures placed in that row."""
    images = images or {}
    rows = [{k: str(v).strip() for k, v in r.items() if str(v).strip()} for r in rows]
    if not rows:
        return []
    header = rows[0] if len(rows) > 1 and len(rows[0]) > 1 else {}
    units = []
    for i, cells in enumerate(rows):
        if header and i == 0:
            continue
        if not cells and not images.get(i):
            continue
        parts = [f"{header[k]}: {v}" if k in header else v for k, v in sorted(cells.items())]
        units.append(_unit("; ".join(parts), images.get(i, [])))
    return units


def _rels(z: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    """Relationship id -> (type, zip path of the target) for one part."""
    folder, name = part.rsplit("/", 1)
    path = f"{folder}/_rels/{name}.rels"
    if path not in z.namelist():
        return {}
    out = {}
    for rel in ET.fromstring(z.read(path)):
        target = rel.get("Target") or ""
        if rel.get("TargetMode") == "External":
            continue
        full = target.lstrip("/") if target.startswith("/") else posixpath.normpath(f"{folder}/{target}")
        out[rel.get("Id") or ""] = (rel.get("Type") or "", full)
    return out


def _picture(z: zipfile.ZipFile, path: str) -> tuple[str, bytes] | None:
    if Path(path).suffix.lower() not in IMAGE_EXTS or path not in z.namelist():
        return None
    return Path(path).name, z.read(path)


def _blips(el: ET.Element, rels: dict, z: zipfile.ZipFile) -> list:
    pics = []
    for b in el.iter():
        if _local(b.tag) != "blip":
            continue
        rid = next((v for k, v in b.attrib.items() if _local(k) == "embed"), "")
        if rid in rels and (pic := _picture(z, rels[rid][1])):
            pics.append(pic)
    return pics


def _para_text(p: ET.Element) -> str:
    line = []
    for el in p.iter():
        tag = _local(el.tag)
        if tag == "t" and el.text:
            line.append(el.text)
        elif tag == "tab":
            line.append("\t")
        elif tag in ("br", "cr"):
            line.append("\n")
    return "".join(line)


def _docx_units(z: zipfile.ZipFile) -> list[dict]:
    rels = _rels(z, "word/document.xml")
    body = next((el for el in ET.fromstring(z.read("word/document.xml")) if _local(el.tag) == "body"), None)
    if body is None:
        return []
    blocks: list[tuple[str, list, bool]] = []
    units: list[dict] = []
    for el in body:
        tag = _local(el.tag)
        if tag == "p":
            style = next((v for s in el.iter() if _local(s.tag) == "pStyle"
                          for k, v in s.attrib.items() if _local(k) == "val"), "")
            heading = bool(re.match(r"(?i)(heading|title|subtitle|tieude)", style))
            blocks.append((_para_text(el), _blips(el, rels, z), heading))
        elif tag == "tbl":
            units += _group(blocks)
            blocks = []
            rows, pics = [], {}
            for i, tr in enumerate(r for r in el if _local(r.tag) == "tr"):
                cells = [" ".join(_para_text(p) for p in tc.iter() if _local(p.tag) == "p").strip()
                         for tc in tr if _local(tc.tag) == "tc"]
                rows.append(dict(enumerate(cells, start=1)))
                pics[i] = _blips(tr, rels, z)
            units += _table_units(rows, pics)
    return units + _group(blocks)


def _xlsx_units(z: zipfile.ZipFile) -> list[dict]:
    shared = _shared_strings(z)
    units: list[dict] = []
    for name in _sheets(z):
        rows = _sheet_rows(z, name, shared)
        pics_by_row: dict[int, list] = {}
        for kind, drawing in _rels(z, name).values():
            if not kind.endswith("/drawing") or drawing not in z.namelist():
                continue
            drels = _rels(z, drawing)
            for anchor in ET.fromstring(z.read(drawing)):
                start = next((el for el in anchor if _local(el.tag) == "from"), None)
                row_el = next((el for el in start if _local(el.tag) == "row"), None) if start is not None else None
                if row_el is not None and (row_el.text or "").isdigit():
                    pics_by_row.setdefault(int(row_el.text or 0) + 1, []).extend(_blips(anchor, drels, z))
        index = {r: i for i, (r, _cells) in enumerate(rows)}
        pics = {index[r]: p for r, p in pics_by_row.items() if r in index}
        units += _table_units([cells for _r, cells in rows], pics)
    return units


def _pptx_units(z: zipfile.ZipFile) -> list[dict]:
    slides = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                    key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))  # type: ignore[union-attr]
    units = []
    for i, name in enumerate(slides, start=1):
        root = ET.fromstring(z.read(name))
        lines = ["".join(t.text or "" for t in p.iter() if _local(t.tag) == "t")
                 for p in root.iter() if _local(p.tag) == "p"]
        rels = _rels(z, name)
        notes = ""
        for kind, target in rels.values():
            if kind.endswith("/notesSlide") and target in z.namelist():
                notes = " ".join("".join(t.text or "" for t in p.iter() if _local(t.tag) == "t")
                                 for p in ET.fromstring(z.read(target)).iter() if _local(p.tag) == "p")
                notes = re.sub(r"^\s*\d+\s*$", "", notes).strip()
        text = "\n".join(ln for ln in lines if ln.strip())
        if notes:
            text += f"\nGhi chú: {notes}"
        units.append(_unit(f"Trang chiếu {i}\n{text}".strip(), _blips(root, rels, z)))
    return units
