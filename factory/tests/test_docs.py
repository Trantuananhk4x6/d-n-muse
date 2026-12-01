from __future__ import annotations

import io
import unittest
import zipfile
import zlib

from muse_factory.docs import MAX_DOC_CHARS, docs_block, extract_text
from muse_factory.errors import FactoryError

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'


def zipped(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def pdf(objects: list[bytes]) -> bytes:
    body = b"%PDF-1.4\n"
    for n, obj in enumerate(objects, start=1):
        body += b"%d 0 obj\n" % n + obj + b"\nendobj\n"
    return body + b"trailer\n<< /Root 1 0 R >>\n%%EOF"


def stream(data: bytes, flate: bool = False) -> bytes:
    if flate:
        data = zlib.compress(data)
    head = b"<< /Length %d%s >>" % (len(data), b" /Filter /FlateDecode" if flate else b"")
    return head + b"\nstream\n" + data + b"\nendstream"


class ExtractTest(unittest.TestCase):
    def test_docx_paragraphs(self) -> None:
        xml = (f'<w:document {W}><w:body><w:p><w:r><w:t>Serum C</w:t></w:r><w:r><w:t xml:space="preserve"> dưỡng da</w:t>'
               '</w:r></w:p><w:p><w:r><w:t>Giá 299k</w:t></w:r></w:p></w:body></w:document>')
        self.assertEqual(extract_text("brief.docx", zipped({"word/document.xml": xml})), "Serum C dưỡng da\nGiá 299k")

    def test_xlsx_rows_with_shared_strings(self) -> None:
        shared = f'<sst {S}><si><t>Sản phẩm</t></si><si><t>Giá</t></si><si><t>Serum</t></si></sst>'
        sheet = (f'<worksheet {S}><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                 '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>299000</v></c></row></sheetData></worksheet>')
        text = extract_text("gia.xlsx", zipped({"xl/sharedStrings.xml": shared, "xl/worksheets/sheet1.xml": sheet}))
        self.assertEqual(text, "Sản phẩm | Giá\nSerum | 299000")

    def test_pptx_slides_in_order(self) -> None:
        slide = lambda t: f'<p:sld xmlns:p="x" {A}><a:p><a:r><a:t>{t}</a:t></a:r></a:p></p:sld>'
        data = zipped({"ppt/slides/slide10.xml": slide("Mười"), "ppt/slides/slide2.xml": slide("Hai")})
        text = extract_text("deck.pptx", data)
        self.assertLess(text.index("Hai"), text.index("Mười"))

    def test_pdf_plain_and_flate_with_tounicode(self) -> None:
        simple = pdf([b"<< /Type /Page /Contents 2 0 R >>",
                      stream(b"BT /F1 12 Tf 72 700 Td (Hello \\(world\\)) Tj 0 -14 Td [(Ki) -300 (tty)] TJ ET")])
        self.assertEqual(extract_text("a.pdf", simple), "Hello (world)\nKi tty")
        cmap = (b"begincmap\n2 beginbfchar\n<0001> <0044>\n<0002> <1EA1>\nendbfchar\n"
                b"1 beginbfrange\n<0003> <0004> <0061>\nendbfrange\nendcmap")
        doc = pdf([b"<< /Type /Page /Resources << /Font << /F9 3 0 R >> >> /Contents 2 0 R >>",
                   stream(b"BT /F9 11 Tf <0001000200030004> Tj ET", flate=True),
                   b"<< /Type /Font /Subtype /Type0 /ToUnicode 4 0 R >>",
                   stream(cmap, flate=True)])
        self.assertEqual(extract_text("vn.pdf", doc), "Dạab")

    def test_text_files_and_limits(self) -> None:
        self.assertEqual(extract_text("a.txt", "﻿xin chào\n\n\n\nhẹn gặp".encode()), "xin chào\n\nhẹn gặp")
        self.assertEqual(len(extract_text("big.md", b"x" * (MAX_DOC_CHARS + 50))), MAX_DOC_CHARS)
        for name, data, word in [("cu.doc", b"x", ".docx"), ("a.exe", b"x", "Word"),
                                 ("hong.docx", b"not a zip", "hỏng"), ("trong.txt", b"   ", "không có chữ"),
                                 ("x.pdf", b"nope", "PDF")]:
            with self.assertRaises(FactoryError) as ctx:
                extract_text(name, data)
            self.assertIn(word, str(ctx.exception))

    def test_docs_block(self) -> None:
        self.assertEqual(docs_block([{"name": "a", "text": " "}]), "")
        block = docs_block([{"name": "brief.docx", "text": "Serum"}, {"text": "Giá"}])
        self.assertIn("--- brief.docx ---\nSerum", block)
        self.assertIn("--- tài liệu ---\nGiá", block)


if __name__ == "__main__":
    unittest.main()
