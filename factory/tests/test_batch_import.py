"""Hàng loạt import: documents -> one item per video (with their pictures), AI writer chunks."""

from __future__ import annotations

import io
import unittest
import zipfile

from muse_factory import batch_ai
from muse_factory.docs import extract_units

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _zip(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def _rels(*rows: tuple[str, str, str]) -> str:
    items = "".join(f'<Relationship Id="{i}" Type="{REL}/{t}" Target="{target}"/>' for i, t, target in rows)
    return f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{items}</Relationships>'


def _p(text: str, style: str = "", pic: str = "") -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    blip = f'<w:r><w:drawing><a:blip r:embed="{pic}"/></w:drawing></w:r>' if pic else ""
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r>{blip}</w:p>"


class ExtractUnitsTest(unittest.TestCase):
    def test_word_headings_join_paragraphs_pictures_and_table_rows(self) -> None:
        body = (_p("Son môi đỏ", "Heading1") + _p("Son lì mịn môi, giữ màu 12 giờ.", pic="rId5")
                + _p("Kem chống nắng bảo vệ da suốt ngày dài.")
                + "<w:tbl>"
                + "".join(f"<w:tr><w:tc>{_p(a)}</w:tc><w:tc>{_p(b)}</w:tc></w:tr>"
                          for a, b in (("Tên", "Giá"), ("Serum A", "199k"), ("Serum B", "299k")))
                + "</w:tbl>")
        data = _zip({"word/document.xml": f"<w:document {W} {R} {A}><w:body>{body}</w:body></w:document>",
                     "word/_rels/document.xml.rels": _rels(("rId5", "image", "media/son.png")),
                     "word/media/son.png": PNG})
        units = extract_units("ban.docx", data)
        self.assertEqual([u["text"] for u in units],
                         ["Son môi đỏ\nSon lì mịn môi, giữ màu 12 giờ.", "Kem chống nắng bảo vệ da suốt ngày dài.",
                          "Tên: Serum A; Giá: 199k", "Tên: Serum B; Giá: 299k"])
        self.assertEqual([len(u["images"]) for u in units], [1, 0, 0, 0])
        self.assertEqual(units[0]["images"][0], ("son.png", PNG))

    def test_powerpoint_slide_text_notes_and_pictures(self) -> None:
        P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
        slide = (f'<p:sld {P} {A} {R}><a:p><a:r><a:t>Khai trương</a:t></a:r></a:p>'
                 f'<a:blip r:embed="rId2"/></p:sld>')
        notes = f'<p:notes {P} {A}><a:p><a:r><a:t>Giảm 50% tuần đầu</a:t></a:r></a:p></p:notes>'
        data = _zip({"ppt/slides/slide1.xml": slide, "ppt/slides/slide2.xml": slide.replace("Khai trương", "Menu"),
                     "ppt/slides/_rels/slide1.xml.rels": _rels(("rId2", "image", "../media/a.png"),
                                                               ("rId3", "notesSlide", "../notesSlides/notesSlide1.xml")),
                     "ppt/notesSlides/notesSlide1.xml": notes, "ppt/media/a.png": PNG})
        units = extract_units("deck.pptx", data)
        self.assertEqual(units[0]["text"], "Trang chiếu 1\nKhai trương\nGhi chú: Giảm 50% tuần đầu")
        self.assertEqual(len(units[0]["images"]), 1)
        self.assertEqual((units[1]["text"], units[1]["images"]), ("Trang chiếu 2\nMenu", []))

    def test_excel_rows_with_header_and_picture_anchored_to_row(self) -> None:
        S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
        X = 'xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"'
        rows = "".join(f'<row r="{n}"><c r="A{n}" t="inlineStr"><is><t>{a}</t></is></c>'
                       f'<c r="B{n}" t="inlineStr"><is><t>{b}</t></is></c></row>'
                       for n, (a, b) in enumerate((("Sản phẩm", "Ưu đãi"), ("Trà sữa", "Mua 1 tặng 1"),
                                                   ("Cà phê", "Giảm 20%")), start=1))
        drawing = (f'<xdr:wsDr {X} {A} {R}><xdr:oneCellAnchor><xdr:from><xdr:col>2</xdr:col><xdr:row>2</xdr:row>'
                   f'</xdr:from><xdr:pic><a:blip r:embed="rId1"/></xdr:pic></xdr:oneCellAnchor></xdr:wsDr>')
        data = _zip({"xl/worksheets/sheet1.xml": f"<worksheet {S}><sheetData>{rows}</sheetData></worksheet>",
                     "xl/worksheets/_rels/sheet1.xml.rels": _rels(("rId1", "drawing", "../drawings/drawing1.xml")),
                     "xl/drawings/drawing1.xml": drawing,
                     "xl/drawings/_rels/drawing1.xml.rels": _rels(("rId1", "image", "../media/cf.png")),
                     "xl/media/cf.png": PNG})
        units = extract_units("menu.xlsx", data)
        self.assertEqual([u["text"] for u in units], ["Sản phẩm: Trà sữa; Ưu đãi: Mua 1 tặng 1",
                                                      "Sản phẩm: Cà phê; Ưu đãi: Giảm 20%"])
        self.assertEqual([len(u["images"]) for u in units], [0, 1])   # anchored on row 3 = Cà phê

    def test_text_prompt_list_is_one_item_per_line(self) -> None:
        text = "Cô gái mở cửa quán lúc bình minh\nÔng chủ rót cà phê phin\nKhách cười nói bên cửa sổ\n"
        self.assertEqual(len(extract_units("prompts.txt", text.encode())), 3)
        prose = "Đoạn một dài về câu chuyện quán cà phê.\nVẫn đoạn một.\n\nĐoạn hai kể về ông chủ quán."
        self.assertEqual(len(extract_units("ke.txt", prose.encode())), 2)


class _Chat:
    def __init__(self, answer: str | Exception):
        self.answer = answer
        self.prompts: list[str] = []

    def chat(self, prompt: str, system: str = "", images: list | None = None) -> str:
        self.prompts.append(prompt)
        self.images = images or []
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class BatchWriterTest(unittest.TestCase):
    def test_ideas_split_items_keep_their_pictures_and_never_drop_one(self) -> None:
        units = [{"text": "Hai sản phẩm: son đỏ và son hồng", "media": ["a", "b"]}, {"text": "Kem dưỡng", "media": []}]
        chat = _Chat('{"videos": [{"item": 1, "prompt": "Son đỏ trong [Ảnh 1] xoay chậm"},'
                     ' {"item": 1, "prompt": "Son hồng [Ảnh 2] và [Ảnh 5]"}]}')
        out = batch_ai.ideas(chat, units, "Gen Z", "9:16", 8)  # type: ignore[arg-type]
        self.assertEqual(len(out["rows"]), 3)
        self.assertEqual(out["rows"][1]["prompt"], "Son hồng [Ảnh 2] và")        # [Ảnh 5] does not exist
        self.assertEqual(out["rows"][0]["media"], ["a", "b"])
        self.assertIn("Kem dưỡng", out["rows"][2]["prompt"])                     # skipped item kept
        self.assertEqual(out["rows"][2]["duration"], 8)
        self.assertIn("1 mục", out["warning"])
        self.assertIn("Gen Z", chat.prompts[0])

    def test_ideas_fall_back_to_document_text_when_the_writer_fails(self) -> None:
        from muse_factory.client import ApiError
        out = batch_ai.ideas(_Chat(ApiError(400, "bad")), [{"text": "Trà sữa", "media": ["x"]}])  # type: ignore[arg-type]
        self.assertIn("[Ảnh 1]", out["rows"][0]["prompt"])
        self.assertIn("Trà sữa", out["rows"][0]["prompt"])
        self.assertTrue(out["warning"])

    def test_polish_keeps_original_when_tokens_change(self) -> None:
        rows = [{"prompt": "Làm [Ảnh 1] chuyển động", "media": ["m1"]}, {"prompt": "cô gái cười", "media": []},
                {"prompt": "", "media": ["m1"]}]
        chat = _Chat('{"prompts": [{"n": 1, "prompt": "Cận cảnh [Ảnh 1] xoay trên nền đá"},'
                     ' {"n": 2, "prompt": "Cô gái cười với [Ảnh 1]"}, {"n": 3, "prompt": "Son [Ảnh 1] lấp lánh"}]}')
        out = batch_ai.polish(chat, rows, {"m1": {"kind": "image", "name": "son-do"}})  # type: ignore[arg-type]
        self.assertEqual(out["prompts"], ["Cận cảnh [Ảnh 1] xoay trên nền đá", "cô gái cười", "Son [Ảnh 1] lấp lánh"])
        self.assertEqual(out["kept"], 1)
        self.assertIn("[Ảnh 1] = son-do", chat.prompts[0])

    def test_writer_sees_each_rows_first_picture(self) -> None:
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "m1.png").write_bytes(PNG)
            index = {"m1": {"kind": "image", "name": "vay-hoa", "file": "m1.png"},
                     "gone": {"kind": "image", "name": "x", "file": "missing.png"}}
            rows = [{"prompt": "Làm [Ảnh 1] chuyển động", "media": ["m1"]}, {"prompt": "cảnh biển", "media": ["gone"]}]
            chat = _Chat('{"prompts": []}')
            batch_ai.polish(chat, rows, index, folder=Path(tmp))  # type: ignore[arg-type]
        self.assertEqual(len(chat.images), 1)
        self.assertIn(chat.images[0][0], ("image/jpeg", "image/png"))   # 1 px PNG may go as it is
        self.assertIn("ảnh thứ 1 = tư liệu đầu của dòng #1", chat.prompts[0])


if __name__ == "__main__":
    unittest.main()
