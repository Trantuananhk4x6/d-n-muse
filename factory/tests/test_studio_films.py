"""Film studio endpoints through the real HTTP handler (fake Muse behind it)."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from muse_factory.characters import ANGLES, new_character
from muse_factory.config import Settings
from muse_factory.errors import FactoryError
from muse_factory.films import base_job, new_film
from muse_factory.jobs import JobSpec
from muse_factory.library import Library
from muse_factory.media import VideoInfo
from muse_factory.store import Store
from muse_factory.studio import Studio, make_handler
from muse_factory.writer import save_episodes

from fake_server import FakeMuse

PNG = "data:image/png;base64,iVBORw0KGgo="
MP3 = "data:audio/mpeg;base64,SUQzBAAAAAAA"


class StudioFilmsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fake = FakeMuse(polls_to_finish=1).__enter__()
        self.settings = Settings(server=self.fake.url, api_key="k", poll_interval=0.05,
                                 output_dir=root / "out", db_path=root / "out" / "f.db")
        self.studio = Studio(self.settings)
        self.studio.verify = lambda _path: VideoInfo(10.0, 720, 1280, True)
        self.studio.RETRY_WAITS = ()   # failures stay visible here; RecoverTest covers the auto-retry
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.studio))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.lib = self.studio.lib

    def tearDown(self) -> None:
        for run in self.studio.runs.values():
            run.stop.set()
            run.thread.join(5)
        for chore in self.studio.chores.values():
            chore.join(10)
        self.httpd.shutdown()
        self.httpd.server_close()
        self.fake.__exit__()
        self.tmp.cleanup()

    def call(self, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data else "GET")
        req.add_header("Content-Type", "application/json")
        if data:
            req.add_header("X-Studio", "1")
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def film_with_scenes(self, cast: list[str] | None = None) -> dict:
        film = new_film(self.lib, {"title": "Thử", "episodes": 1, "scenes": 2, "cast": cast or [], "chain": False})
        return save_episodes(self.lib, film["id"], [{"title": "Một", "scenes": [
            {"shot": "cảnh một", "speaker": "Ông chủ", "dialogue": "Chào"}, {"shot": "cảnh hai"}]}])

    def wait(self, check, timeout: float = 15.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = check()
            if value:
                return value
            time.sleep(0.05)
        self.fail("timed out")

    # ---- characters
    def test_character_create_save_voice(self) -> None:
        code, body = self.call("/api/characters", {"name": "Lan", "photos": [PNG], "angles": False})
        self.assertEqual(code, 400)                               # consent is required
        code, char = self.call("/api/characters", {"name": "Lan", "photos": [PNG], "consent": True,
                                                   "angles": False, "voice": MP3, "voice_desc": "trầm"})
        self.assertEqual(code, 200, char)
        self.assertEqual(char["voice"], "giong.mp3")
        self.assertEqual(char["images"][0]["label"], "Ảnh gốc")
        cid = char["id"]
        code, saved = self.call(f"/api/characters/{cid}/save", {"name": "Lan Anh", "voice_desc": "giọng Huế"})
        self.assertEqual((code, saved["name"], saved["voice_desc"]), (200, "Lan Anh", "giọng Huế"))
        self.assertEqual(self.call(f"/api/characters/{cid}/save", {"name": " "})[0], 400)
        code, cleared = self.call(f"/api/characters/{cid}/voice", {"clear": True})
        self.assertEqual((code, cleared["voice"], cleared["voice_url"]), (200, None, None))
        self.assertEqual(self.call(f"/api/characters/{cid}/voice", {"voice": "data:text/plain;base64,AA=="})[0], 400)
        self.assertEqual(self.call(f"/api/characters/{cid}/nope", {})[0], 404)
        code, listing = self.call("/api/characters")
        self.assertEqual([c["name"] for c in listing["characters"]], ["Lan Anh"])
        self.assertEqual(len(listing["angles"]), len(ANGLES))

    def test_character_kind_guess_save_and_stale_angles(self) -> None:
        code, hint = self.call("/api/kind-guess", {"name": "Mèo Mun", "description": ""})
        self.assertEqual((code, hint["kind"], hint["label"]), (200, "con-vat", "Con vật"))
        code, char = self.call("/api/characters", {"name": "Mun", "description": "con mèo đen", "photos": [PNG],
                                                   "consent": True, "angles": False})
        self.assertEqual((code, char["kind"], char["angles_stale"]), (200, "con-vat", False))
        cid = char["id"]
        # angles drawn by the old human-only prompt are flagged until redrawn for the right kind
        self.lib.update_character(cid, angles=[{"view": "chinh-dien", "file": "photo1.png"}])
        self.assertTrue(self.call("/api/characters")[1]["characters"][0]["angles_stale"])
        self.lib.update_character(cid, angles_kind="con-vat")
        self.assertFalse(self.call("/api/characters")[1]["characters"][0]["angles_stale"])
        code, saved = self.call(f"/api/characters/{cid}/save", {"kind": "do-vat"})
        self.assertEqual((saved["kind"], saved["angles_stale"]), ("do-vat", True))
        self.assertEqual(self.call(f"/api/characters/{cid}/save", {"kind": "rồng"})[1]["kind"], "do-vat")

    def test_character_in_a_film_cannot_be_deleted(self) -> None:
        char = new_character(self.lib, "Minh", "", [(b"x", ".png")])
        self.film_with_scenes([char["id"]])
        code, body = self.call(f"/api/characters/{char['id']}/delete", {})
        self.assertEqual(code, 400)
        self.assertIn("Thử", body["error"])

    # ---- films
    def test_post_settings_are_validated(self) -> None:
        film = self.film_with_scenes()
        code, _ = self.call(f"/api/films/{film['id']}/post", {
            "transition": "black", "subtitles": "file", "title_card": False, "upscale": True, "music_db": -60})
        self.assertEqual(code, 200)
        post = self.lib.film(film["id"])["post"]
        self.assertEqual((post["transition"], post["subtitles"], post["title_card"], post["upscale"],
                          post["music_db"]), ("black", "file", False, True, -40.0))
        self.call(f"/api/films/{film['id']}/post", {"transition": "xoay", "subtitles": "ẩn", "upscale": "yes"})
        post = self.lib.film(film["id"])["post"]
        self.assertEqual((post["transition"], post["subtitles"], post["upscale"]), ("black", "file", True))
        self.assertEqual(self.call(f"/api/films/{film['id']}/khong-co", {})[0], 404)

    def test_photo_film_draws_missing_pictures_then_assembles(self) -> None:
        film = self.film_with_scenes()
        fid = film["id"]
        drawn: list[list[str]] = []
        produced: list[str] = []
        with mock.patch("muse_factory.studio.make_keyframes", side_effect=lambda *a, **k: drawn.append(a[3])), \
                mock.patch.object(self.studio, "_produce", side_effect=lambda batch, _say: produced.append(batch)):
            self.assertEqual(self.call(f"/api/films/{fid}/post", {"stills": True})[0], 200)
            self.wait(lambda: produced, 10)
        self.assertTrue(self.lib.film(fid)["post"]["stills"])
        scenes = [s["id"] for ep in self.lib.film(fid)["episodes"] for s in ep["scenes"]]
        self.assertEqual(drawn, [scenes])                 # nothing rendered yet: every scene needs a picture
        self.assertEqual(produced, [f"phim-{fid}"])

    def test_render_draws_face_lock_stills_first(self) -> None:
        lan = new_character(self.lib, "Lan", "áo dài trắng", [(b"img", ".png")])
        film = new_film(self.lib, {"title": "Khoá", "episodes": 1, "scenes": 2, "cast": [lan["id"]], "chain": False})
        film = save_episodes(self.lib, film["id"], [{"title": "Một", "scenes": [
            {"shot": "Lan đứng dưới mưa", "characters": ["Lan"]}, {"shot": "phố vắng"}]}])
        fid = film["id"]
        drawn: list[list[str]] = []

        def draw(lib, _client, fid, ids, score=None):            # Muse images are not in the fake server
            drawn.append(ids)
            fresh = lib.film(fid)
            scene = next(s for s in fresh["episodes"][0]["scenes"] if s["id"] == ids[0])
            folder = lib.film_dir(fid) / "keyframes"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "k.webp").write_bytes(b"RIFF")
            scene["keyframe"] = "k.webp"
            return lib.save_film(fresh)
        with mock.patch("muse_factory.studio.make_keyframes", side_effect=draw):
            code, res = self.call(f"/api/films/{fid}/render", {})
            self.assertEqual((code, res["keyframes"]), (200, 1))      # only the scene with a person
            view = self.wait(lambda: (v := self.call(f"/api/films/{fid}")[1])["counts"]["done"] == 2 and v, 30)
        self.assertEqual(len(drawn), 1)
        first, second = view["episodes"][0]["scenes"]
        self.assertTrue(first.get("keyframe"))
        self.assertFalse(second.get("keyframe"))
        self.assertEqual(view["keyframe_status"], "")
        prompts = [c["prompt"] for c in self.fake.created if "KHUNG MỞ ĐẦU" in c.get("prompt", "")]
        self.assertEqual(len(prompts), 1)                              # the video starts from that still
        # two scene redos in a row: each one gets its own still before it renders again
        self.lib.update_film(fid, episodes=[{**view["episodes"][0], "scenes": [
            {**s, "keyframe": None, "characters": ["Lan"]} for s in view["episodes"][0]["scenes"]]}])
        with mock.patch("muse_factory.studio.make_keyframes", side_effect=draw):
            for s in view["episodes"][0]["scenes"]:
                self.assertEqual(self.call(f"/api/films/{fid}/scene", {"scene": s["id"], "action": "redo"})[0], 200)
            self.wait(lambda: len(drawn) == 3, 30)
            for chore in list(self.studio.chores.values()):
                chore.join(10)
        self.assertEqual(sorted(d[0] for d in drawn[1:]), sorted(s["id"] for s in view["episodes"][0]["scenes"]))

    def test_pilot_clip_locks_the_voice_for_waiting_lines(self) -> None:
        import shutil
        if not shutil.which("ffmpeg"):
            self.skipTest("needs ffmpeg")
        from test_films import make_clip
        film = new_film(self.lib, {"title": "Giọng", "episodes": 1, "scenes": 2, "chain": False})
        film = save_episodes(self.lib, film["id"], [{"title": "Một", "scenes": [
            {"shot": "Lan một mình", "characters": ["Lan"], "speaker": "Lan", "dialogue": "Chào"},
            {"shot": "Lan đi", "characters": ["Lan"], "speaker": "Lan", "dialogue": "Đi thôi"}]}])
        fid, batch = film["id"], f"phim-{film['id']}"
        pilot, later = (base_job(1, s) for s in film["episodes"][0]["scenes"])
        from muse_factory.films import scene_specs
        store = Store(self.settings.db_path)
        try:
            store.sync(batch, scene_specs(self.lib, film))
            row = next(r for r in store.rows(batch) if r.job_id == later)   # rows sort by job id, not scene order
            self.assertEqual(json.loads(row.spec.to_json())["after"], pilot)
            clip = self.settings.output_dir / batch / "clips" / f"{pilot}.mp4"
            clip.parent.mkdir(parents=True, exist_ok=True)
            self.studio._lock_voices(fid, {pilot: make_clip(clip)})   # what the verify hook does
            row = next(r for r in store.rows(batch) if r.job_id == later)
            self.assertEqual(row.spec.after, "")                         # no longer waits
            self.assertTrue(row.spec.images[-1].endswith(".mp3"))        # and speaks with Lan's voice
            self.assertIn("lan", self.lib.film(fid)["voices"])
        finally:
            store.close()

    def test_render_then_edit_marks_scene_stale_and_take_pick(self) -> None:
        film = self.film_with_scenes()
        fid = film["id"]
        jobs = [base_job(1, s) for s in film["episodes"][0]["scenes"]]
        code, res = self.call(f"/api/films/{fid}/render", {})
        self.assertEqual((code, res["scenes"]), (200, 2))
        view = self.wait(lambda: (v := self.call(f"/api/films/{fid}")[1])["counts"]["done"] == 2 and v)
        self.assertEqual(view["total_scenes"], 2)
        self.assertTrue(all(view["scene_state"][j]["status"] == "done" for j in jobs))
        self.assertFalse(any(view["scene_state"][j]["stale"] for j in jobs))

        episodes = view["episodes"]
        episodes[0]["scenes"][0]["shot"] = "cảnh một, đã sửa"
        self.assertEqual(self.call(f"/api/films/{fid}/save", {"episodes": episodes})[0], 200)
        view = self.call(f"/api/films/{fid}")[1]
        self.assertTrue(view["scene_state"][jobs[0]]["stale"])
        self.assertFalse(view["scene_state"][jobs[1]]["stale"])
        self.wait(lambda: not self.studio.running(view["batch"]))
        created = len(self.fake.created)
        self.call(f"/api/films/{fid}/render", {})               # keep_done: the stale scene is not re-rendered
        self.wait(lambda: not self.studio.running(view["batch"]))
        self.assertEqual(len(self.fake.created), created)

        sid = episodes[0]["scenes"][0]["id"]
        code, res = self.call(f"/api/films/{fid}/scene", {"scene": sid, "action": "redo"})
        self.assertEqual((code, res["job"]), (200, jobs[0]))
        self.wait(lambda: len(self.fake.created) == created + 1)
        # NOTE: wait for the batch thread to finish post-production first; a job added while
        # the thread is still alive is not picked up (Studio.start no-ops) -- reported upstream.
        self.wait(lambda: not self.studio.running(view["batch"]))

        code, res = self.call(f"/api/films/{fid}/scene", {"scene": sid, "action": "take"})
        take = res["job"]
        self.assertEqual(take, f"{jobs[0]}-b2")
        self.wait(lambda: self.call(f"/api/films/{fid}")[1]["scene_state"].get(take, {}).get("status") == "done")
        code, _ = self.call(f"/api/films/{fid}/scene", {"scene": sid, "action": "pick", "job": take})
        self.assertEqual(code, 200)
        self.assertEqual(self.lib.film(fid)["episodes"][0]["scenes"][0]["pick"], take)
        self.assertEqual(self.call(f"/api/films/{fid}/scene", {"scene": "s000000", "action": "pick"})[0], 404)
        self.assertEqual(self.call(f"/api/films/{fid}/scene", {"scene": sid, "action": "bay"})[0], 404)

    def test_voice_from_scene_needs_a_cast_member(self) -> None:
        film = self.film_with_scenes()
        sid = film["episodes"][0]["scenes"][0]["id"]
        code, body = self.call(f"/api/films/{film['id']}/scene", {"scene": sid, "action": "voice"})
        self.assertEqual(code, 400)                               # "Ông chủ" is a side role

    def test_film_list_and_detail(self) -> None:
        film = self.film_with_scenes()
        code, listing = self.call("/api/films")
        self.assertEqual(code, 200)
        self.assertEqual([f["id"] for f in listing["films"]], [film["id"]])
        self.assertTrue(any(g["key"] == "tong-tai" for g in listing["genres"]))
        code, view = self.call(f"/api/films/{film['id']}")
        self.assertEqual((view["rendered"], view["counts"]["done"], view["keyframes"]), (False, 0, {}))
        self.assertEqual(self.call("/api/films/0000nope")[0], 404)

    # ---- long films: plan, limits, resume
    def test_film_detail_has_plan_and_warnings(self) -> None:
        film = new_film(self.lib, {"title": "Dài", "minutes": 13})
        self.lib.update_film(film["id"], script_warnings=["Tập 2 chỉ có 9/11 cảnh"])
        code, detail = self.call(f"/api/films/{film['id']}")
        self.assertEqual(code, 200, detail)
        self.assertEqual((detail["plan"]["renders"], detail["plan"]["free_weeks"], detail["plan"]["scenes"]), (78, 3, 78))
        self.assertEqual(detail["script_warnings"], ["Tập 2 chỉ có 9/11 cảnh"])
        code, listing = self.call("/api/films")
        self.assertEqual(code, 200)
        limits = listing["limits"]
        self.assertEqual((limits["max_episodes"], limits["max_scenes"], limits["free_renders_per_week"]), (60, 30, 35))
        self.assertIn("accounts", limits)
        self.assertIn("plan", listing["films"][0])

    def test_resume_without_bible_starts_from_scratch(self) -> None:
        film = new_film(self.lib, {"title": "Mới", "split": "custom", "episodes": 2, "scenes": 2})
        self.lib.update_film(film["id"], episodes=[{"title": "cũ", "scenes": [{"id": "s000000", "shot": "x"}]}])
        code, _ = self.call(f"/api/films/{film['id']}/script", {"resume": True})
        self.assertEqual(code, 200)
        for chore in list(self.studio.chores.values()):
            chore.join(15)
        out = self.lib.film(film["id"])  # FakeMuse has no chat: the fresh start fails at the bible step
        self.assertEqual(out["script_status"], "failed")
        self.assertEqual(out["episodes"], [])                     # a fresh start wipes the old partial script
        self.assertIn("Dừng ở tập 1", out["script_error"])

    def test_resume_keeps_written_episodes_and_full_script_is_refused(self) -> None:
        film = new_film(self.lib, {"title": "Dở", "split": "custom", "episodes": 2, "scenes": 2})
        one = [{"title": "Một", "scenes": [{"shot": "a"}, {"shot": "b"}]}]
        save_episodes(self.lib, film["id"], one)
        self.lib.update_film(film["id"], episodes_planned=2, bible={"logline": "L", "episodes": [{"n": 1}, {"n": 2}]})
        code, _ = self.call(f"/api/films/{film['id']}/script", {"resume": True})
        self.assertEqual(code, 200)
        for chore in list(self.studio.chores.values()):
            chore.join(15)
        out = self.lib.film(film["id"])
        self.assertEqual([e["title"] for e in out["episodes"]], ["Một"])    # kept; continuing failed at episode 2
        self.assertIn("Dừng ở tập 2", out["script_error"])
        self.lib.update_film(film["id"], episodes_planned=1, script_status="ready")
        code, body = self.call(f"/api/films/{film['id']}/script", {"resume": True})
        self.assertEqual(code, 400)
        self.assertIn("đủ tập", body["error"])

    # ---- render tự động
    def auto_render_run(self, flag: object, fail: bool = False) -> tuple[list[str], dict]:
        film = new_film(self.lib, {"title": "Tự dựng", "split": "custom", "episodes": 1, "scenes": 2})
        fid = film["id"]
        if flag is None:
            self.lib.save_film({k: v for k, v in self.lib.film(fid).items() if k != "auto_render"})
        else:
            self.lib.update_film(fid, auto_render=flag)

        def fake_write(lib, _client, fid, resume=False):
            if fail:
                lib.update_film(fid, script_status="failed", script_error="Muse hỏng")
                raise FactoryError("Muse hỏng")
            save_episodes(lib, fid, [{"title": "Một", "scenes": [{"shot": "a"}, {"shot": "b"}]}])
            return lib.update_film(fid, script_status="ready", script_step="")

        calls: list[str] = []
        with mock.patch("muse_factory.studio.write_script", fake_write), \
                mock.patch.object(self.studio, "render_film", side_effect=lambda f: calls.append(f) or {}):
            self.assertEqual(self.call(f"/api/films/{fid}/script", {})[0], 200)
            for chore in list(self.studio.chores.values()):
                chore.join(15)
        return calls, self.lib.film(fid)

    def test_auto_render_starts_rendering_when_the_script_is_ready(self) -> None:
        calls, film = self.auto_render_run(True)
        self.assertEqual(film["script_status"], "ready")
        self.assertEqual(calls, [film["id"]])

    def test_auto_render_off_or_missing_waits_for_the_user(self) -> None:
        for flag in (False, None):
            calls, film = self.auto_render_run(flag)
            self.assertEqual((film["script_status"], calls), ("ready", []), flag)

    def test_auto_render_skips_a_failed_script(self) -> None:
        calls, film = self.auto_render_run(True, fail=True)
        self.assertEqual((film["script_status"], calls), ("failed", []))

    def test_auto_render_really_queues_the_scenes(self) -> None:
        film = self.film_with_scenes()
        self.lib.update_film(film["id"], auto_render=True)
        self.studio._auto_render(film["id"])
        batch = self.call(f"/api/films/{film['id']}")[1]["batch"]
        self.wait(lambda: self.call(f"/api/films/{film['id']}")[1]["counts"]["done"] == 2)
        self.wait(lambda: not self.studio.running(batch))

    def test_auto_render_error_is_logged_not_raised(self) -> None:
        film = self.film_with_scenes()
        self.lib.update_film(film["id"], auto_render=True)
        with mock.patch.object(self.studio, "render_film", side_effect=FactoryError("hết chỗ")):
            self.studio._auto_render(film["id"])
        log = list(self.studio.logs[Library.batch_name(film["id"])])
        self.assertTrue(any("Không tự dựng được" in line and "hết chỗ" in line for line in log), log)


class RecoverTest(unittest.TestCase):
    """Studio restarts: stuck background states are cleared, unfinished batches resume."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.fake = FakeMuse(polls_to_finish=1).__enter__()
        self.settings = Settings(server=self.fake.url, api_key="k", poll_interval=0.05,
                                 output_dir=root / "out", db_path=root / "out" / "f.db")
        self.studio = Studio(self.settings)
        self.studio.verify = lambda _path: VideoInfo(10.0, 720, 1280, True)
        self.lib = self.studio.lib

    def tearDown(self) -> None:
        for run in self.studio.runs.values():
            run.stop.set()
            run.thread.join(10)
        self.fake.__exit__()
        self.tmp.cleanup()

    def add_batch(self, name: str) -> None:
        store = Store(self.settings.db_path)
        try:
            store.sync(name, [JobSpec(job_id="a", prompt="x", aspect="9:16", duration=10)])
        finally:
            store.close()

    def counts(self, name: str) -> dict:
        store = Store(self.settings.db_path)
        try:
            return store.counts(name)
        finally:
            store.close()

    def test_recover_unsticks_records_and_resumes_only_unpaused_batches(self) -> None:
        film = new_film(self.lib, {"title": "Kẹt", "split": "custom", "episodes": 3, "scenes": 2})
        save_episodes(self.lib, film["id"], [{"title": "Một", "scenes": [{"shot": "a"}]}])
        self.lib.update_film(film["id"], script_status="writing", script_step="Viết tập 2/3",
                             keyframe_status="Đang vẽ phân cảnh 2/5")
        self.lib.update_film(film["id"], identity_status="Đang vẽ bộ nhận diện 1/3: Lan")
        idle = new_film(self.lib, {"title": "Yên", "split": "custom", "episodes": 1, "scenes": 2})
        self.lib.update_film(idle["id"], keyframe_status="Lỗi vẽ phân cảnh: x")
        locking = new_film(self.lib, {"title": "Khoá", "split": "custom", "episodes": 1, "scenes": 1})
        self.lib.update_film(locking["id"], face_lock_todo=["s000001"], keyframe_status="Đang vẽ phân cảnh 1/1")
        char = new_character(self.lib, "Lan", "", [(b"img", ".jpg")])
        self.lib.update_character(char["id"], sheet_status="working", sheet_progress="2/4",
                                  angles=[{"view": "chinh-dien", "file": "goc-chinh-dien.webp"}])
        self.add_batch("lo-chay")
        self.add_batch("lo-dung")
        self.studio._set_paused("lo-dung", True)
        calls: list = []
        self.studio.write_script = lambda fid, resume=False: calls.append(("script", fid, resume))
        self.studio.film_action = lambda fid, verb, body: calls.append((verb, fid))
        self.studio.make_angles = lambda cid, views=None: calls.append(("angles", cid, views))
        self.studio.render_film = lambda fid: calls.append(("render", fid))

        resumed = self.studio.recover()

        self.assertEqual(resumed, ["lo-chay"])
        # unfinished background work carries on by itself instead of waiting for a click
        self.assertCountEqual(calls, [("script", film["id"], True), ("keyframes", film["id"]),
                                      ("identity-draw", film["id"]), ("render", locking["id"]),
                                      ("angles", char["id"], [k for k, *_ in ANGLES if k != "chinh-dien"])])
        self.assertFalse(self.studio.running("lo-dung"))
        deadline = time.time() + 15
        while time.time() < deadline and self.counts("lo-chay")["done"] != 1:
            time.sleep(0.05)
        self.assertEqual(self.counts("lo-chay")["done"], 1)
        self.assertEqual(self.counts("lo-dung")["pending"], 1)
        self.assertEqual(self.studio.paused(), {"lo-dung"})

    def test_failed_chore_retries_by_itself_and_resumes(self) -> None:
        self.studio.RETRY_WAITS = (0.0, 0.0)
        calls: list[str] = []
        notes: list[str] = []

        def first() -> None:
            calls.append("first")
            raise FactoryError("Dừng ở tập 3: Muse phản hồi quá chậm. Bấm Viết tiếp để làm tiếp.")

        def again() -> None:
            calls.append("again")
            if len(calls) < 3:
                raise FactoryError("Muse bận")

        self.studio._chore("test-1", first, again, notes.append)
        self.studio.chores["test-1"].join(5)
        self.assertEqual(calls, ["first", "again", "again"])
        self.assertEqual(len(notes), 2)
        self.assertIn("Tự thử lại sau 0 giây, lần 1/2", notes[0])
        self.assertNotIn("Bấm", notes[0])

    def test_chore_gives_up_after_the_last_retry(self) -> None:
        self.studio.RETRY_WAITS = (0.0,)
        calls: list[str] = []

        def boom() -> None:
            calls.append("x")
            raise FactoryError("hỏng")

        self.studio._chore("test-2", boom, waiting=lambda _msg: None)
        self.studio.chores["test-2"].join(5)
        self.assertEqual(calls, ["x", "x"])

    def test_paused_batch_with_jobs_still_rendering_is_polled(self) -> None:
        self.add_batch("lo-dang")
        store = Store(self.settings.db_path)
        try:
            store.mark_running("lo-dang", "a", "t-remote", 1)
        finally:
            store.close()
        self.studio._set_paused("lo-dang", True)
        self.assertEqual(self.studio.recover(), ["lo-dang"])

    def test_stop_writes_paused_json_and_start_clears_it(self) -> None:
        path = self.settings.output_dir / "paused.json"
        self.studio.stop("lo-x")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), ["lo-x"])
        self.studio.stop("lo-y")
        self.assertEqual(self.studio.paused(), {"lo-x", "lo-y"})
        self.studio.start("lo-x", self.settings.output_dir)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), ["lo-y"])
        path.write_text("{bad json", encoding="utf-8")
        self.assertEqual(self.studio.paused(), set())                  # a corrupt file never blocks startup

    def test_refs_dir_for_each_kind_of_batch(self) -> None:
        from muse_factory import studio as studio_mod
        self.assertEqual(self.studio.refs_dir_for("phim-0101abcdef"), self.settings.output_dir)
        self.assertEqual(self.studio.refs_dir_for("tt-0101abcdef-1"), self.settings.output_dir)
        self.assertEqual(self.studio.refs_dir_for("nhanh"), self.settings.output_dir / "nhanh" / "refs")
        self.assertEqual(self.studio.refs_dir_for("lo-csv"), studio_mod.JOBS_DIR)


if __name__ == "__main__":
    unittest.main()
