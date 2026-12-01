from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from muse_factory import characters as ch
from muse_factory.client import MuseClient
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.library import Library


def fake_muse_images(fail_on: int | None = None) -> mock.Mock:
    """create_image -> task ids; get_image -> completed (or failed on call N); download writes."""
    client = mock.Mock(spec=MuseClient)
    calls = {"n": 0}

    def create(prompt: str, images: list, aspect: str) -> str:
        calls["n"] += 1
        return f"task{calls['n']}"

    def get(task: str) -> dict:
        if fail_on is not None and task == f"task{fail_on}":
            return {"status": "failed", "error": "bị từ chối"}
        return {"status": "completed", "data": [{"url": f"/v1/media/{task}.webp"}]}

    def download(url: str, dest: Path) -> int:
        dest.write_bytes(b"RIFFwebp" + url.encode())
        return 10
    client.create_image.side_effect = create
    client.get_image.side_effect = get
    client.download.side_effect = download
    return client


class CharacterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        self.char = ch.new_character(self.lib, "Lan", "áo dài trắng", [(b"a", ".jpg")], "giọng Huế")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_new_character_and_photo_numbering(self) -> None:
        self.assertEqual(self.char["photos"], ["photo1.jpg"])
        self.assertEqual(self.char["voice_desc"], "giọng Huế")
        with self.assertRaises(FactoryError):
            ch.new_character(self.lib, " ", "", [(b"a", ".jpg")])
        with self.assertRaises(FactoryError):
            ch.new_character(self.lib, "Không ảnh", "", [])
        out = ch.add_photos(self.lib, self.char["id"], [(b"b", ".png"), (b"c", ".webp")])
        self.assertEqual(out["photos"], ["photo1.jpg", "photo2.png", "photo3.webp"])
        ch.delete_image(self.lib, self.char["id"], "photo2.png")
        out = ch.add_photos(self.lib, self.char["id"], [(b"d", ".jpg")])
        self.assertEqual(out["photos"][-1], "photo4.jpg")       # never reuses a number
        with self.assertRaises(FactoryError):
            ch.add_photos(self.lib, self.char["id"], [(b"x", ".jpg")] * 6)

    def test_make_angles_in_order_with_front_as_sheet(self) -> None:
        client = fake_muse_images()
        out = ch.make_angles(self.lib, client, self.char["id"], poll=lambda _s: None)
        self.assertEqual([a["view"] for a in out["angles"]], [k for k, *_ in ch.ANGLES])
        self.assertEqual(out["sheet"], "goc-chinh-dien.webp")
        self.assertEqual(out["sheet_status"], "done")
        folder = self.lib.char_dir(self.char["id"])
        self.assertTrue(all((folder / a["file"]).is_file() for a in out["angles"]))
        first, second = client.create_image.call_args_list[:2]
        self.assertEqual(len(first.args[1]), 1)                  # front: the photo only
        self.assertEqual(len(second.args[1]), 2)                 # other angles: front + photo
        self.assertIn("[图1][图2]", second.args[0])
        self.assertEqual(client.create_image.call_args_list[-1].args[2], "9:16")   # full body is tall

    def test_make_angles_only_some_views_and_failure(self) -> None:
        out = ch.make_angles(self.lib, fake_muse_images(), self.char["id"], ["nghieng-trai"], poll=lambda _s: None)
        self.assertEqual([a["view"] for a in out["angles"]], ["nghieng-trai"])
        self.assertEqual(out["sheet"], "goc-nghieng-trai.webp")
        with self.assertRaises(FactoryError):
            ch.make_angles(self.lib, fake_muse_images(fail_on=1), self.char["id"], poll=lambda _s: None)
        failed = self.lib.character(self.char["id"])
        self.assertEqual(failed["sheet_status"], "failed")
        self.assertIn("bị từ chối", failed["sheet_error"])

    def test_face_refs_order_and_delete_moves_sheet(self) -> None:
        ch.make_angles(self.lib, fake_muse_images(), self.char["id"], poll=lambda _s: None)
        char = self.lib.character(self.char["id"])
        names = [Path(p).name for p in ch.face_refs(self.lib, char, 6)]
        self.assertEqual(names, ["photo1.jpg", "goc-chinh-dien.webp", "goc-nghieng-trai.webp",
                                 "goc-nghieng-phai.webp", "goc-toan-than.webp"])   # the real photo leads
        ch.add_photos(self.lib, self.char["id"], [(b"p2", ".jpg")])
        char = self.lib.character(self.char["id"])
        self.assertEqual([Path(p).name for p in ch.face_refs(self.lib, char, 3)],
                         ["photo1.jpg", "photo2.jpg", "goc-chinh-dien.webp"])     # every real photo before angles
        self.assertEqual(len(ch.face_refs(self.lib, char, 2)), 2)
        wide = [Path(p).name for p in ch.face_refs(self.lib, char, 3, size="toàn cảnh")]
        self.assertEqual(wide, ["photo1.jpg", "photo2.jpg", "goc-toan-than.webp"])  # wide shot: full body
        out = ch.delete_image(self.lib, self.char["id"], "goc-chinh-dien.webp")
        self.assertEqual(out["sheet"], "goc-nghieng-trai.webp")
        self.assertFalse((self.lib.char_dir(self.char["id"]) / "goc-chinh-dien.webp").exists())

    def test_cannot_delete_last_image(self) -> None:
        with self.assertRaises(FactoryError):
            ch.delete_image(self.lib, self.char["id"], "photo1.jpg")

    def test_voice_upload_replace_and_clear(self) -> None:
        with self.assertRaises(FactoryError):
            ch.set_voice(self.lib, self.char["id"], b"x", ".exe")
        ch.set_voice(self.lib, self.char["id"], b"wav", ".wav")
        out = ch.set_voice(self.lib, self.char["id"], b"mp3", ".MP3")
        folder = self.lib.char_dir(self.char["id"])
        self.assertEqual(out["voice"], "giong.mp3")
        self.assertEqual(sorted(p.name for p in folder.glob("giong.*")), ["giong.mp3"])
        self.assertTrue(ch.voice_ref(self.lib, out).endswith("giong.mp3"))
        cleared = ch.clear_voice(self.lib, self.char["id"])
        self.assertIsNone(cleared["voice"])
        self.assertIsNone(ch.voice_ref(self.lib, cleared))
        self.assertFalse(list(folder.glob("giong.*")))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_voice_from_rendered_clip(self) -> None:
        root = Path(self.tmp.name)
        talking, silent = root / "talk.mp4", root / "silent.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x568:d=3",
                        "-f", "lavfi", "-i", "sine=f=300:d=3", "-pix_fmt", "yuv420p", "-shortest", str(talking)],
                       check=True, capture_output=True)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x568:d=2",
                        "-pix_fmt", "yuv420p", str(silent)], check=True, capture_output=True)
        out = ch.voice_from_clip(self.lib, self.char["id"], talking, "Tập 1, cảnh 2")
        self.assertEqual((out["voice"], out["voice_from"]), ("giong.mp3", "Tập 1, cảnh 2"))
        self.assertGreater((self.lib.char_dir(self.char["id"]) / "giong.mp3").stat().st_size, 1000)
        with self.assertRaises(FactoryError):
            ch.voice_from_clip(self.lib, self.char["id"], silent, "x")


class CastLockTest(unittest.TestCase):
    """The character menu must work in every view: names in a prompt, shared face budget, tokens."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.lib = Library(Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db"))
        self.lan = ch.new_character(self.lib, "Lan", "áo dài trắng", [(b"a", ".jpg"), (b"b", ".jpg")])
        self.lan_anh = ch.new_character(self.lib, "Lan Anh", "", [(b"c", ".jpg")])
        self.minh = ch.new_character(self.lib, "Minh", "", [(b"d", ".jpg")])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_find_cast_whole_words_longest_name_first(self) -> None:
        chars = self.lib.characters()
        names = lambda text: [c["name"] for c in ch.find_cast(text, chars)]  # noqa: E731
        self.assertEqual(names("@minh rủ Lan đi chợ"), ["Minh", "Lan"])       # order of mention, any case
        self.assertEqual(names("Lan Anh cười"), ["Lan Anh"])                  # not also "Lan"
        self.assertEqual(names("Lan Anh gặp Lan"), ["Lan Anh", "Lan"])
        self.assertEqual(names("Lanh lảnh, Minhh"), [])                       # whole words only

    def test_face_crop_leads_close_shots_full_photo_leads_wide(self) -> None:
        folder = self.lib.char_dir(self.lan["id"])
        (folder / ch.crop_name("photo1.jpg")).write_bytes(b"crop")
        lan = self.lib.update_character(self.lan["id"], faces={"photo1.jpg": "mat-photo1.jpg"})
        self.assertEqual([Path(p).name for p in ch.face_refs(self.lib, lan, 3)],
                         ["mat-photo1.jpg", "photo1.jpg", "photo2.jpg"])
        self.assertEqual([Path(p).name for p in ch.face_refs(self.lib, lan, 2, size="toàn cảnh")],
                         ["photo1.jpg", "mat-photo1.jpg"])
        out = ch.delete_image(self.lib, self.lan["id"], "photo1.jpg")         # its crop goes with it
        self.assertEqual(out["faces"], {})
        self.assertFalse((folder / "mat-photo1.jpg").exists())

    def test_lock_block_shares_budget_numbers_tokens_and_fixes_sides(self) -> None:
        people = ch.cast_people(self.lib, [self.lan, self.minh], budget=3)
        self.assertEqual([(n, len(r)) for n, _l, r in people], [("Lan", 1), ("Minh", 1)])
        paths, lines = ch.lock_block(people, offset=2)          # two user images come first
        self.assertEqual(len(paths), 2)
        self.assertIn("KHOÁ NHÂN VẬT Lan: giống hệt chủ thể trong [图3],", lines[0])
        self.assertIn("trang phục cố định: áo dài trắng", lines[0])
        self.assertIn("KHOÁ NHÂN VẬT Minh: giống hệt chủ thể trong [图4],", lines[1])
        self.assertIn("Lan bên trái, Minh bên phải", lines[2])
        squeezed = ch.cast_people(self.lib, [self.lan, self.minh], budget=1)  # no room left for Minh
        paths, lines = ch.lock_block(squeezed)
        self.assertEqual(len(paths), 1)
        self.assertTrue(lines[1].startswith("NHÂN VẬT Minh:"))               # text lock only
        self.assertEqual(ch.lock_block([]), ([], []))
        self.assertEqual(ch.image_count(("a.PNG", "b.mp4", "c.webp", "d.mp3")), 2)

    def test_lock_mode_face_only_or_whole_person_from_the_prompt(self) -> None:
        self.assertEqual(ch.lock_mode("Thay mặt cô ca sĩ bằng Lan"), "mat")
        self.assertEqual(ch.lock_mode("chỉ ghép mặt Minh vào"), "mat")
        self.assertEqual(ch.lock_mode("thay cả người bằng Lan"), "nguoi")
        self.assertEqual(ch.lock_mode("Lan mặc như trong ảnh đi dạo"), "nguoi")
        self.assertEqual(ch.lock_mode("Lan đi dạo"), "")
        self.assertEqual(ch.lock_mode("Lan đi dạo", "mat"), "mat")              # picked by hand wins
        people = ch.cast_people(self.lib, [self.lan], budget=1)
        face = ch.lock_block(people, 0, "mat")[1][0]
        self.assertIn("CHỈ lấy khuôn mặt", face)
        self.assertNotIn("trang phục cố định", face)                            # clothes come from the scene
        whole = ch.lock_block(people, 0, "nguoi")[1][0]
        self.assertIn("Lấy TOÀN BỘ con người trong [图1]", whole)
        self.assertIn("(thêm: áo dài trắng)", whole)

    def test_voice_lock_only_when_someone_speaks(self) -> None:
        ch.set_voice(self.lib, self.minh["id"], b"mp3", ".mp3")
        cast = [self.lib.character(self.lan["id"]), self.lib.character(self.minh["id"])]
        self.assertEqual(ch.voice_lock(self.lib, cast, "Lan và Minh đi dạo trên phố"), ([], []))   # silent shot
        paths, lines = ch.voice_lock(self.lib, cast, 'Minh nói "chào em"', offset=1)
        self.assertEqual(Path(paths[0]).name, "giong.mp3")
        self.assertTrue(lines[0].startswith("KHOÁ GIỌNG Minh:"))
        self.assertIn("[音频2]", lines[0])                                         # after the user's audio
        self.assertEqual(len(ch.voice_lock(self.lib, cast, "Minh: đi thôi")[0]), 1)  # a dialogue line
        self.assertEqual(ch.voice_lock(self.lib, cast, "Minh nói", budget=0), ([], []))   # no free slot
        self.assertEqual(ch.audio_count(("a.mp3", "b.jpg", "c.WAV")), 2)


if __name__ == "__main__":
    unittest.main()
