from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest import mock

from muse_factory import novel
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.films import new_film
from muse_factory.library import Library

BOOK = """Lời nói đầu ngắn.

Chương 1: Cơn mưa đầu mùa
Lan đứng dưới mái hiên quán cà phê. Minh chạy tới, ướt sũng.
"Anh tới rồi?" Lan hỏi.

Chương 2: Bức thư
Minh mở bức thư cũ trong ngăn kéo. Lan đứng sau lưng anh.
"Đừng đọc nữa," Lan nói.

Chương 3: Ga tàu
Hai người tiễn nhau ở ga Hàng Cỏ lúc chiều muộn.
"""


class SplitTest(unittest.TestCase):
    def test_chapters_by_heading_and_short_prologue_dropped(self) -> None:
        chapters = novel.split_chapters(BOOK)
        self.assertEqual([c["title"] for c in chapters],
                         ["Chương 1: Cơn mưa đầu mùa", "Chương 2: Bức thư", "Chương 3: Ga tàu"])
        self.assertIn('"Anh tới rồi?"', chapters[0]["text"])
        self.assertNotIn("Chương 2", chapters[0]["text"])

    def test_other_heading_words_and_long_prologue(self) -> None:
        text = ("Tựa. " * 300) + "\n\nHồi thứ nhất\nA.\n\nHồi thứ hai\nB.\n\nCHAPTER IV\nC."
        titles = [c["title"] for c in novel.split_chapters(text)]
        self.assertEqual(titles, ["Mở đầu", "Hồi thứ nhất", "Hồi thứ hai", "CHAPTER IV"])

    def test_no_headings_cut_into_parts(self) -> None:
        text = "\n\n".join(f"Đoạn {i}. " + "chữ " * 400 for i in range(12))
        parts = novel.split_chapters(text)
        self.assertGreater(len(parts), 1)
        self.assertEqual(parts[0]["title"], "Phần 1")
        self.assertEqual("".join(p["text"] for p in parts).count("Đoạn"), 12)   # nothing lost

    def test_a_long_book_is_grouped_into_at_most_60_episodes(self) -> None:
        chapters = [{"title": f"Chương {i}", "text": "x" * (100 + i)} for i in range(1, 151)]
        groups = novel.group_chapters(chapters)
        self.assertLessEqual(len(groups), 60)
        self.assertEqual(sorted(k for g in groups for k in g["chapters"]), list(range(150)))
        self.assertEqual(groups[0]["title"], "Chương 1 – Chương 3")
        counts = novel.scene_plan(groups, 6 * len(groups))
        self.assertTrue(all(4 <= c <= 30 for c in counts))

    def test_chunks_keep_every_word(self) -> None:
        text = "\n\n".join("Câu một. Câu hai. " * 200 for _ in range(4))
        pieces = novel.chunks(text, 3000)
        self.assertTrue(all(len(p) <= 3100 for p in pieces))
        self.assertEqual(sum(p.count("Câu") for p in pieces), text.count("Câu"))


class ReadTest(unittest.TestCase):
    def test_epub_reads_chapters_in_spine_order(self) -> None:
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OEBPS/c.opf"/></rootfiles></container>')
            z.writestr("OEBPS/c.opf", '<package><manifest><item id="a" href="a.xhtml"/><item id="b" href="b.xhtml"/>'
                                      '</manifest><spine><itemref idref="b"/><itemref idref="a"/></spine></package>')
            z.writestr("OEBPS/a.xhtml", "<html><head><style>x</style></head><body><h1>Chương 2</h1><p>Sau.</p></body></html>")
            z.writestr("OEBPS/b.xhtml", "<html><body><h1>Chương 1</h1><p>Trước.</p></body></html>")
        text = novel.read_book("truyen.epub", buf.getvalue())
        self.assertLess(text.index("Trước"), text.index("Sau"))
        self.assertNotIn("x\n", text.split("Chương 2")[0][-3:])
        self.assertEqual(len(novel.split_chapters(text)), 2)

    def test_unknown_format_is_refused(self) -> None:
        with self.assertRaises(FactoryError):
            novel.read_book("truyen.mobi", b"x")


class FakeWriter:
    """Answers the digest, bible and episode prompts; records every prompt."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.fail_on: str | None = None

    def __call__(self, _client, prompt: str) -> dict:
        self.prompts.append(prompt)
        if self.fail_on and self.fail_on in prompt:
            raise FactoryError("Muse quá tải")
        if "ĐOẠN TRUYỆN" in prompt:
            n = prompt.count("Chương")
            return {"summary": f"tóm tắt {len(self.prompts)}", "beats": ["Lan chờ Minh", "Minh tới"],
                    "quotes": [{"speaker": "Lan", "line": "Anh tới rồi?"}],
                    "characters": [{"name": "Lan", "aliases": ["em Lan"], "look": "áo dài trắng"}],
                    "places": [{"name": "Quán cà phê", "look": "mái hiên"}], "_n": n}
        if "kinh thánh phim" in prompt:
            return {"logline": "chuyện tình", "world": "Hà Nội",
                    "characters": [{"name": "Lan", "look": "áo dài trắng", "voice": "giọng nữ trong"},
                                   {"name": "Minh", "look": "sơ mi xanh"}],
                    "locations": [{"name": "Quán cà phê", "look": "mái hiên gỗ"}]}
        return {"title": "x", "summary": "tập", "scenes": [
            {"shot": "Lan đứng dưới mái hiên", "characters": ["Lan"], "speaker": "Lan", "dialogue": "Anh tới rồi?"}] * 6}


class AdaptTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        film = new_film(self.lib, {"title": "Mưa", "episodes": 1, "scenes": 6, "split": "custom"})
        self.fid = novel.start(self.lib, film["id"], BOOK, 1)["id"]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_plan_then_adapt_every_chapter_faithfully(self) -> None:
        film = self.lib.film(self.fid)
        self.assertEqual((film["episodes_planned"], len(film["novel"]["groups"])), (3, 3))
        self.assertTrue((self.lib.film_dir(self.fid) / novel.SOURCE).is_file())
        writer = FakeWriter()
        with mock.patch("muse_factory.writer._chat", writer):     # episodes go through the screenwriter
            film = novel.write_novel(self.lib, None, self.fid, writer)
        self.assertEqual(film["script_status"], "ready")
        self.assertEqual([e["title"] for e in film["episodes"]],
                         ["Chương 1: Cơn mưa đầu mùa", "Chương 2: Bức thư", "Chương 3: Ga tàu"])
        self.assertEqual(len(film["novel"]["digests"]), 3)
        episode_prompts = [p for p in writer.prompts if "Viết phân cảnh tập" in p]
        self.assertGreaterEqual(len(episode_prompts), 3)                  # long chapters top up their scenes
        self.assertIn("CHUYỂN THỂ TRUNG THÀNH", episode_prompts[0])      # the chapter's own beats and lines
        self.assertIn('Lan: "Anh tới rồi?"', episode_prompts[0])
        self.assertIn("ngoại hình cố định: áo dài trắng", episode_prompts[0])   # one bible across the book
        self.assertEqual({c["name"] for c in film["identity"]["characters"]}, {"Lan", "Minh"})
        self.assertIn("em Lan", [p for p in writer.prompts if "kinh thánh phim" in p][0])   # aliases merged

    def test_stops_and_resumes_without_reading_again(self) -> None:
        writer = FakeWriter()
        writer.fail_on = "Chương 3"
        with self.assertRaises(FactoryError), mock.patch("muse_factory.writer._chat", writer):
            novel.write_novel(self.lib, None, self.fid, writer)
        film = self.lib.film(self.fid)
        self.assertEqual((film["script_status"], len(film["novel"]["digests"])), ("failed", 2))
        self.assertIn("Bấm Viết tiếp", film["script_error"])
        writer.fail_on, before = None, len(writer.prompts)
        with mock.patch("muse_factory.writer._chat", writer):
            film = novel.write_novel(self.lib, None, self.fid, writer)
        self.assertEqual(film["script_status"], "ready")
        digests = [p for p in writer.prompts[before:] if "ĐOẠN TRUYỆN" in p]
        self.assertEqual(len(digests), 1)                                  # only chapter 3 read again


class StudioNovelTest(unittest.TestCase):
    def test_rights_required_and_preview_counts(self) -> None:
        from muse_factory.studio import Studio
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            studio = Studio(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
            with self.assertRaises(FactoryError):
                studio.add_film({"title": "Mưa", "novel_text": BOOK})
            preview = studio.novel_preview({"novel_text": BOOK, "minutes_per_chapter": 1})
            self.assertEqual((preview["chapters"], preview["episodes"]), (3, 3))
            self.assertEqual(preview["titles"][0], "Chương 1: Cơn mưa đầu mùa")
            data = "data:text/plain;base64," + __import__("base64").b64encode(BOOK.encode()).decode()
            self.assertEqual(studio.novel_preview({"novel_file": {"name": "a.txt", "data": data}})["chapters"], 3)
            studio._script_chore = lambda fid, fn, again=None: None      # no writer in this test
            fid = studio.add_film({"title": "Mưa", "novel_text": BOOK, "rights": True})["id"]
            film = studio.lib.film(fid)
            self.assertEqual((film["episodes_planned"], film["script_status"]), (3, "writing"))
            self.assertEqual(json.loads(json.dumps(film["novel"]["groups"]))[2]["title"], "Chương 3: Ga tàu")


if __name__ == "__main__":
    unittest.main()
