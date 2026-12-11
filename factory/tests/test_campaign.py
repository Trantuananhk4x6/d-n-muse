from __future__ import annotations

import base64
import io
import json
import subprocess
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from muse_factory import campaign as camp
from muse_factory.batch import save_media
from muse_factory.client import ApiError, MuseClient
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.library import Library
from muse_factory.studio import Studio

# 1x1 PNG
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def upload(s: Settings, name: str, data: bytes = PNG) -> str:
    return save_media(s, name, io.BytesIO(data), len(data))["id"]


class FakeImages:
    """Muse image endpoints: refuse prompts containing REFUSE until softened."""

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.refs: list[int] = []

    def create_image(self, prompt: str, images: list[str], aspect: str = "3:4", idempotency: str = "") -> str:
        self.prompts.append(prompt)
        self.refs.append(len(images))
        return f"t{len(self.prompts)}"

    def get_image(self, task: str) -> dict:
        prompt = self.prompts[int(task[1:]) - 1]
        if "REFUSE" in prompt and "lành mạnh" not in prompt:
            return {"status": "failed", "error": "模型未生成媒体，仅返回文本: no"}
        return {"status": "completed", "data": [{"url": f"/v1/media/{task}.png"}]}

    def download(self, url: str, dest: Path) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(PNG)
        return len(PNG)

    def chat(self, prompt: str, system: str = "", images: list | None = None) -> str:
        raise ApiError(404, "no chat")


class CampaignTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.s = Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db")
        self.lib = Library(self.s)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def brief(self, **kw: object) -> dict:
        p = upload(self.s, "noi.png")
        b = upload(self.s, "bep.png", PNG + b"x")
        body = {"purpose": "san-pham", "output": "image", "count": 3, "idea": "Nồi inox giữ nhiệt",
                "refs": [{"role": "product", "source": "media", "id": p, "name": "Nồi inox"},
                         {"role": "place", "source": "media", "id": b, "name": "Bếp"}], **kw}
        return camp.clean_brief(body, self.s, self.lib)

    def test_brief_tags_refs_per_role_and_keeps_given_tags(self) -> None:
        c = self.brief()
        self.assertEqual([r["tag"] for r in c["refs"]], ["SP1", "BC1"])
        p = c["refs"][0]["id"]
        c2 = camp.clean_brief({"refs": [{"role": "product", "source": "media", "id": p, "tag": "SP2"},
                                        {"role": "product", "source": "media", "id": p}]}, self.s, self.lib)
        self.assertEqual([r["tag"] for r in c2["refs"]], ["SP2", "SP1"])
        self.assertEqual(c["aspect"], "1:1")
        video = self.brief(output="video", aspect="4:3")
        self.assertEqual(video["aspect"], "9:16")          # videos only take Muse's video ratios
        with self.assertRaises(FactoryError):
            camp.clean_brief({"refs": [{"role": "product", "source": "media", "id": "missing"}]}, self.s, self.lib)
        with self.assertRaises(FactoryError):
            camp.clean_brief({}, self.s, self.lib)

    def test_animal_character_ref_is_not_locked_as_a_person(self) -> None:
        cat = upload(self.s, "meo.png")
        c = camp.new_campaign(self.s, self.brief(refs=[
            {"role": "character", "source": "media", "id": cat, "name": "Bông", "subject": "con-vat"},
            {"role": "character", "source": "media", "id": cat, "name": "Mèo Mun"},
            {"role": "character", "source": "media", "id": cat, "name": "Lan"}]))
        self.assertEqual([r.get("subject") for r in c["refs"]], ["con-vat", None, None])
        self.assertEqual([camp.ref_kind(self.lib, r) for r in c["refs"]], ["con-vat", "con-vat", "nguoi"])
        prompt, _files = camp.shot_prompt(self.s, self.lib, c, {"prompt": "NV1 nằm cạnh NV3", "refs": ["NV1", "NV3"]})
        self.assertIn("Bông là con vật (không phải người)", prompt)
        self.assertIn("Lan giữ đúng gương mặt", prompt)
        self.assertIn("animal character, NOT a person", camp.plan_request(c, []))

    def test_plan_is_parsed_and_tags_become_ordered_tokens(self) -> None:
        c = camp.new_campaign(self.s, self.brief(text="title"))
        answer = "```json\n" + json.dumps({"shots": [
            {"title": "Bếp tối", "prompt": "BC1 ấm áp, SP1 trên bàn đá, hơi nước bốc lên", "refs": ["BC1"],
             "headline": "Giữ ấm cả bữa"},
            {"title": "Cận", "prompt": "Cận SP1 với logo", "refs": ["SP1", "XX9"]},
        ]}) + "\n```"
        shots = camp.parse_plan(answer, c)
        self.assertEqual(len(shots), 2)
        self.assertEqual(shots[0]["refs"], ["BC1", "SP1"])     # tags named in the prompt are attached too
        self.assertEqual(shots[1]["refs"], ["SP1"])            # unknown tags dropped
        prompt, files = camp.shot_prompt(self.s, self.lib, c, shots[0])
        self.assertEqual(len(files), 2)
        self.assertIn("Nồi inox [图1]", prompt)                 # products before places
        self.assertIn("Bếp [图2]", prompt)
        self.assertNotIn("Giữ ấm cả bữa", prompt)               # the studio prints the headline itself
        self.assertIn("Chừa phần dưới khung", prompt)
        self.assertNotIn("SP1", prompt)
        self.assertEqual(len(camp.fallback_plan(c)), 3)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_headline_is_printed_and_follows_edits_without_redrawing(self) -> None:
        c = camp.new_campaign(self.s, self.brief(text="title"))
        base = camp.folder(self.s, c["id"])
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=400x500:d=1",
                        "-frames:v", "1", str(base / "a01-x-1.png")], check=True, capture_output=True)
        shot = camp._shot(1, "A", "SP1 trên bàn", ["SP1"], "Sáng nào cũng cần nhau")
        shot["file"] = "a01-x-1.png"
        c["shots"] = [shot]
        self.assertTrue(camp.retitle(self.s, c))
        titled = shot["file"]
        self.assertIn(camp.TITLED, titled)
        self.assertTrue((base / titled).is_file())
        self.assertEqual(camp.raw_name(titled, base), "a01-x-1.png")
        self.assertFalse(camp.retitle(self.s, c))                      # nothing changed
        shot["headline"] = "Ấm cả bữa"
        self.assertTrue(camp.retitle(self.s, c))
        self.assertNotEqual(shot["file"], titled)
        c["text"] = "none"
        self.assertTrue(camp.retitle(self.s, c))
        self.assertEqual(shot["file"], "a01-x-1.png")                  # back to the clean picture

    def test_headline_lines_break_at_punctuation(self) -> None:
        self.assertEqual(camp._lines("Ngụm đầu, đầu óc nhẹ tênh"), ["Ngụm đầu,", "đầu óc nhẹ tênh"])
        self.assertEqual(camp._lines("Giữ ấm cả bữa"), ["Giữ ấm cả bữa"])
        self.assertEqual(len(camp._lines("Chậm một chút mới ngon")), 2)

    def test_every_shot_gets_its_own_framing_and_close_ups_drop_faces(self) -> None:
        lan = upload(self.s, "lan.png", PNG + b"lan")
        base = self.brief()
        refs = [{"role": "character", "source": "media", "id": lan, "name": "Lan"}] + [
            {k: r[k] for k in ("role", "source", "id", "name")} for r in base["refs"]]
        c = camp.new_campaign(self.s, camp.clean_brief({"purpose": "san-pham", "output": "image", "count": 4,
                                                        "idea": "Nồi inox", "refs": refs}, self.s, self.lib))
        tags = {r["role"]: r["tag"] for r in c["refs"]}
        self.assertIn("character", tags)
        frames = [camp.frame_for(c, n) for n in range(4)]
        self.assertEqual(len(set(frames)), 4)                       # never the same framing twice
        request = camp.plan_request(c, [])
        for n, f in enumerate(frames, start=1):
            self.assertIn(f"- Shot {n}: {camp.FRAMES[f][1]}", request)
        close = next(n for n, f in enumerate(frames) if not camp.FRAMES[f][2])
        items = [{"prompt": f"{tags['character']} và {tags.get('product', '')}", "refs": list(tags.values())}] * 4
        shots = camp.parse_plan(json.dumps({"shots": items}), c)
        self.assertNotIn(tags["character"], shots[close]["refs"])   # no face reference in a no-people shot
        prompt, _files = camp.shot_prompt(self.s, self.lib, c, shots[close])
        self.assertTrue(prompt.startswith("KHUNG HÌNH: "))
        for shot in camp.fallback_plan(c):
            self.assertIn(shot["frame"], camp.FRAMES)

    def test_planner_sees_reference_pictures_and_falls_back_without_them(self) -> None:
        c = camp.new_campaign(self.s, self.brief())
        calls: list[int] = []

        def chat(prompt: str, system: str = "", images: list | None = None) -> str:
            calls.append(len(images or []))
            if images:
                raise ApiError(400, "no vision")
            return json.dumps({"shots": [{"prompt": "SP1 đẹp"}]})
        client = mock.Mock(spec=MuseClient)
        client.chat.side_effect = chat
        with mock.patch.object(camp, "_thumb", return_value=b"jpg"):
            shots = camp.plan(self.s, self.lib, client, c)
        self.assertEqual(calls, [2, 0])
        self.assertEqual(shots[0]["refs"], ["SP1"])

    def test_refused_image_is_softened_then_drawn(self) -> None:
        c = camp.new_campaign(self.s, self.brief())
        shot = camp._shot(1, "x", "REFUSE SP1 ôm chặt", ["SP1"])
        fake = FakeImages()
        name = camp.render_image(self.s, self.lib, fake, c, shot, poll=lambda _s: None)
        self.assertTrue((camp.folder(self.s, c["id"]) / name).is_file())
        self.assertEqual(len(fake.prompts), 2)
        self.assertIn("lành mạnh", fake.prompts[1])
        self.assertEqual(fake.refs, [1, 1])

    def test_busy_or_slow_server_never_queues_a_picture_twice(self) -> None:
        c = camp.new_campaign(self.s, self.brief())
        shot = camp._shot(1, "x", "SP1 trên bàn", ["SP1"])

        class Busy(FakeImages):
            def __init__(self) -> None:
                super().__init__()
                self.keys: list[str] = []
                self.full, self.lost = 2, 1

            def create_image(self, prompt, images, aspect="3:4", idempotency=""):
                self.keys.append(idempotency)
                if self.full:                       # Muse: "Image queue is full; retry later"
                    self.full -= 1
                    raise ApiError(429, "Image queue is full; retry later")
                if len(self.prompts) and idempotency in self.keys[:-1]:
                    return f"t{len(self.prompts)}"  # same key -> the task already queued
                return super().create_image(prompt, images, aspect)

            def get_image(self, task):
                if self.lost:                       # one slow poll: keep the task, do not resend
                    self.lost -= 1
                    raise ApiError(0, "timed out")
                return super().get_image(task)

        fake, waits = Busy(), []
        name = camp.render_image(self.s, self.lib, fake, c, shot, poll=waits.append)
        self.assertTrue((camp.folder(self.s, c["id"]) / name).is_file())
        self.assertEqual(len(fake.prompts), 1)               # drawn once
        self.assertEqual(len(set(fake.keys)), 1)             # every retry carried the same key
        self.assertTrue(all(w >= 10 for w in waits))         # waited its turn, no hammering

    def test_edited_shots_keep_results_of_unchanged_ones(self) -> None:
        c = camp.new_campaign(self.s, self.brief())
        c["shots"] = [dict(camp._shot(1, "a", "SP1 một", ["SP1"]), file="x.webp", status="done")]
        out = camp.clean_shots(c, [{"key": c["shots"][0]["key"], "prompt": "SP1 một", "refs": ["SP1", "ZZ1"]},
                                   {"prompt": "  "}, {"prompt": "mới", "refs": ["BC1"]}])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["file"], "x.webp")
        self.assertEqual(out[0]["refs"], ["SP1"])
        self.assertEqual(out[1]["refs"], ["BC1"])

    def test_video_specs_one_job_per_shot(self) -> None:
        c = camp.new_campaign(self.s, self.brief(output="video", seconds=5))
        c["shots"] = [camp._shot(1, "a", "SP1 xoay", ["SP1"]), camp._shot(2, "b", "BC1", ["BC1"])]
        specs = camp.video_specs(self.s, self.lib, c)
        self.assertEqual([sp.duration for sp in specs], [5, 5])
        self.assertEqual(specs[0].aspect, "9:16")
        self.assertIn("[图1]", specs[0].prompt)
        self.assertEqual(len(specs[1].images), 2)   # a video ad keeps its product in every clip


class VisionContentTest(unittest.TestCase):
    def test_claude_gets_image_blocks_before_the_text(self) -> None:
        from muse_factory.claude import _content
        self.assertEqual(_content("hi", None), "hi")
        blocks = _content("hi", [("image/jpeg", b"abc")])
        self.assertEqual(blocks[0]["source"], {"type": "base64", "media_type": "image/jpeg", "data": "YWJj"})
        self.assertEqual(blocks[-1], {"type": "text", "text": "hi"})


class StudioCampaignTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.s = Settings(api_key="k", output_dir=root / "out", db_path=root / "out" / "f.db")
        self.studio = Studio(self.s)
        self.studio._capacity = (time.time(), 2)

    def tearDown(self) -> None:
        for t in self.studio.chores.values():
            t.join(10)
        self.tmp.cleanup()

    def wait(self) -> None:
        for t in list(self.studio.chores.values()):
            t.join(10)

    def test_plan_then_draw_every_shot(self) -> None:
        pid = upload(self.s, "sp.png")
        self.studio.slow.chat = lambda prompt, system="", images=None: json.dumps(  # type: ignore[method-assign]
            {"shots": [{"title": "Một", "prompt": "SP1 trên bàn"}, {"title": "Hai", "prompt": "SP1 cận cảnh"}]})
        fake = FakeImages()
        self.studio.client = fake  # type: ignore[assignment]
        with mock.patch.object(camp, "_thumb", return_value=None):
            view = self.studio.add_campaign({"count": 2, "idea": "Nồi",
                                             "refs": [{"role": "product", "source": "media", "id": pid}]})
            self.wait()
        cid = view["id"]
        view = self.studio.campaign(cid)
        self.assertEqual(view["plan_status"], "done")
        self.assertEqual([s["title"] for s in view["shots"]], ["Một", "Hai"])
        self.assertTrue(view["refs"][0]["thumb"].startswith("/files/"))
        self.studio.campaign_action(cid, "render", {})
        self.wait()
        view = self.studio.campaign(cid)
        self.assertEqual([s["status"] for s in view["shots"]], ["done", "done"])
        self.assertTrue(all(s["url"].startswith(f"/files/quang-cao/{cid}/") for s in view["shots"]))
        with self.assertRaises(FactoryError):                       # nothing left to draw
            self.studio.campaign_action(cid, "render", {})
        key = view["shots"][0]["key"]
        old = view["shots"][0]["url"]
        time.sleep(1.1)                                             # file names carry the second
        self.studio.campaign_action(cid, "render", {"keys": [key]})
        self.wait()
        self.assertNotEqual(self.studio.campaign(cid)["shots"][0]["url"], old)
        self.assertEqual(self.studio.campaigns()["items"][0]["id"], cid)
        self.studio.campaign_action(cid, "delete", {})
        self.assertEqual(self.studio.campaigns()["items"], [])

    def test_restart_resumes_pictures_that_were_being_drawn(self) -> None:
        pid = upload(self.s, "sp.png")
        c = camp.new_campaign(self.s, camp.clean_brief(
            {"count": 1, "refs": [{"role": "product", "source": "media", "id": pid}]}, self.s, self.studio.lib))
        shot = dict(camp._shot(1, "a", "SP1", ["SP1"]), status="working")
        camp.update(self.s, c["id"], shots=[shot], plan_status="done")
        self.studio.client = FakeImages()  # type: ignore[assignment]
        self.studio.recover()
        self.wait()
        self.assertEqual(self.studio.campaign(c["id"])["shots"][0]["status"], "done")

    def test_writer_failure_still_gives_a_plan(self) -> None:
        def down(prompt: str, system: str = "", images: list | None = None) -> str:
            raise ApiError(0, "down")
        self.studio.slow.chat = down  # type: ignore[method-assign]
        view = self.studio.add_campaign({"count": 3, "idea": "Áo thun"})
        self.wait()
        view = self.studio.campaign(view["id"])
        self.assertEqual(len(view["shots"]), 3)
        self.assertIn("bản gợi ý cơ bản", view["plan_error"])


if __name__ == "__main__":
    unittest.main()
