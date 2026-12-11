from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from muse_factory import adstory
from muse_factory import campaign as camp
from muse_factory.config import Settings
from muse_factory.library import Library

from test_campaign import upload


class BeatsTest(unittest.TestCase):
    def test_every_length_has_hook_first_cta_last_and_story_order(self) -> None:
        self.assertEqual([adstory.shots_for(x) for x in adstory.LENGTHS], [1, 2, 3, 4, 5, 6, 9, 13, 19])
        self.assertEqual(adstory.beats(1), ["hook"])
        self.assertEqual(adstory.beats(2), ["hook", "cta"])
        self.assertEqual(adstory.beats(4), ["hook", "problem", "solution", "cta"])
        order = list(adstory.BEATS)
        for n in range(3, 20):
            b = adstory.beats(n)
            self.assertEqual((len(b), b[0], b[-1]), (n, "hook", "cta"))
            self.assertEqual(b[1:-1], sorted(b[1:-1], key=order.index))
            self.assertIn("solution", b)

    def test_product_kind_guess(self) -> None:
        self.assertEqual(adstory.guess_kind("Serum vitamin C sáng da"), "my-pham")
        self.assertEqual(adstory.guess_kind("Khoá học tiếng Anh online"), "khoa-hoc")
        self.assertEqual(adstory.guess_kind("App giao đồ ăn"), "ung-dung")
        self.assertEqual(adstory.guess_kind("Spa gội đầu dưỡng sinh"), "dich-vu")
        self.assertEqual(adstory.guess_kind("Nồi inox giữ nhiệt"), "gia-dung")
        self.assertEqual(adstory.guess_kind("xyz"), "khac")


class AdCampaignTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.s = Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db")
        self.lib = Library(self.s)
        face = upload(self.s, "linh.png")
        prod = upload(self.s, "serum.png", b"\x89PNG\r\n\x1a\n" + b"y" * 40)
        place = upload(self.s, "phong.png", b"\x89PNG\r\n\x1a\n" + b"z" * 40)
        self.brief = camp.clean_brief({
            "purpose": "san-pham", "output": "video", "length": 60, "idea": "Serum cho da xỉn màu",
            "product": "Serum Sáng Mai",
            "refs": [{"role": "character", "source": "media", "id": face, "name": "Linh", "note": "cô gái 25 tuổi"},
                     {"role": "product", "source": "media", "id": prod, "name": "Serum Sáng Mai"},
                     {"role": "place", "source": "media", "id": place, "name": "Phòng tắm"}]}, self.s, self.lib)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_length_sets_clip_count_beats_and_framings(self) -> None:
        b = self.brief
        self.assertEqual((b["length"], b["count"], b["seconds"]), (60, 6, 10))
        self.assertEqual(b["beats"], ["hook", "insight", "problem", "solution", "proof", "cta"])
        c = camp.new_campaign(self.s, b)
        self.assertEqual(camp.frame_for(c, 0), "face")
        self.assertEqual(camp.frame_for(c, 5), "space")
        request = camp.plan_request(c, ["NV1", "SP1", "BC1"])
        self.assertIn("Clip 4: Sản phẩm xuất hiện", request)
        self.assertIn("'Serum Sáng Mai' must be said", request)
        self.assertIn("Mỹ phẩm", request)
        self.assertEqual(request.count("Return JSON"), 1)
        legacy = camp.clean_brief({**b, "length": None, "count": 3, "seconds": 10}, self.s, self.lib)
        self.assertEqual((legacy["length"], legacy["count"]), (30, 3))

    def test_plan_lines_speakers_and_locked_prompt(self) -> None:
        c = camp.new_campaign(self.s, self.brief)
        answer = json.dumps({"continuity": "Linh áo len trắng, tóc búi, phòng tắm sáng màu kem", "hook_text": "Da xỉn?",
                             "cta_text": "Mua Serum Sáng Mai", "shots": [
                                 {"title": "Mở", "prompt": "Cận mặt NV1 nhìn gương", "refs": ["NV1"],
                                  "line": "Da mình xỉn quá", "speaker": "NV1"},
                                 {"title": "Nhớ", "prompt": "NV1 thở dài", "refs": ["NV1"], "line": "", "speaker": ""},
                                 {"title": "Đau", "prompt": "NV1 che mặt", "refs": ["NV1"], "line": "Chán thật",
                                  "speaker": "NV9"},
                                 {"title": "Giải", "prompt": "SP1 trên tay NV1", "refs": ["SP1", "NV1"],
                                  "line": "Serum Sáng Mai đây rồi", "speaker": "NV1"}]})
        shots = camp.parse_plan(answer, c)
        self.assertEqual(c["hook_text"], "Da xỉn?")
        self.assertEqual([s["beat"] for s in shots], ["hook", "insight", "problem", "solution"])
        self.assertEqual(shots[2]["speaker"], adstory.NARRATOR)        # unknown speaker -> voice-over
        prompt, files = camp.shot_prompt(self.s, self.lib, c, shots[0])
        self.assertIn("NHỊP QUẢNG CÁO: Hook 3 giây", prompt)
        self.assertIn("LIÊN TỤC", prompt)
        self.assertIn("chỉ Linh nói", prompt)
        self.assertIn("«Da mình xỉn quá»", prompt)
        self.assertIn("Serum Sáng Mai giữ đúng hình dáng", prompt)     # product kept even though not listed
        self.assertIn("bối cảnh đúng như [图3]", prompt)                # and the place
        self.assertEqual(len(files), 3)
        insight, _ = camp.shot_prompt(self.s, self.lib, c, shots[1])
        self.assertNotIn("Serum Sáng Mai giữ đúng", insight)           # no product before the problem is felt
        self.assertIn("KHÔNG THOẠI", insight)
        problem, _ = camp.shot_prompt(self.s, self.lib, c, shots[2])
        self.assertIn("GIỌNG ĐỌC NGOÀI KHUNG HÌNH", problem)
        edited = camp.clean_shots(c, [{**shots[0], "line": "Sửa lời"}, {**shots[1], "speaker": "NV1"}])
        self.assertEqual((edited[0]["line"], edited[0]["beat"]), ("Sửa lời", "hook"))
        self.assertEqual(edited[1]["speaker"], "NV1")
        fallback = camp.fallback_plan(c)
        self.assertEqual([s["beat"] for s in fallback], c["beats"])

    def test_subtitles_follow_the_timeline(self) -> None:
        shots = [{"line": "Một"}, {"line": ""}, {"line": "Ba"}]
        self.assertEqual(adstory.subtitles(shots, [(0, 9.5), (9.5, 19), (19, 28.5)]),
                         [(0.2, 9.35, "Một"), (19.2, 28.35, "Ba")])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_assemble_joins_clips_into_one_ad(self) -> None:
        folder = Path(self.tmp.name) / "ad"
        folder.mkdir()
        clips = []
        for n in range(2):
            path = folder / f"c{n}.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=360x640:rate=24:duration=2",
                            "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-shortest", "-pix_fmt", "yuv420p",
                            str(path)], check=True)
            clips.append(({"line": f"Câu {n}"}, path))
        c = {"aspect": "9:16", "hook_text": "Dừng lại", "cta_text": "Mua ngay"}
        out = adstory.assemble(c, clips, folder)
        self.assertEqual(out, folder / "quang-cao.mp4")
        self.assertTrue(out.is_file() and out.stat().st_size > 1000)


if __name__ == "__main__":
    unittest.main()


class CampaignProgressTest(unittest.TestCase):
    def test_running_clip_reports_elapsed_and_expected_time(self) -> None:
        from muse_factory.store import Store
        from muse_factory.studio import Studio
        with tempfile.TemporaryDirectory() as tmp:
            s = Settings(server="http://127.0.0.1:9", api_key="k", output_dir=Path(tmp) / "out",
                         db_path=Path(tmp) / "out" / "f.db")
            studio = Studio(s)
            brief = camp.clean_brief({"output": "video", "length": 20, "idea": "Serum", "product": "Serum A"},
                                     s, studio.lib)
            c = camp.new_campaign(s, brief)
            c = camp.update(s, c["id"], shots=camp.fallback_plan(c), plan_status="done")
            store = Store(s.db_path)
            try:
                store.sync(camp.batch_name(c["id"]), camp.video_specs(s, studio.lib, c))
                store.mark_running(camp.batch_name(c["id"]), c["shots"][0]["key"], "t1", 1)
            finally:
                store.close()
            view = studio.campaign(c["id"])
            self.assertEqual(view["expect"], studio.CAMP_VIDEO_SECONDS)   # nothing measured yet
            self.assertGreaterEqual(view["slots"], 1)
            first, second = view["shots"]
            self.assertEqual((first["status"], second["status"]), ("working", "queued"))
            self.assertLess(first["elapsed"], 5)
            self.assertNotIn("elapsed", second)
