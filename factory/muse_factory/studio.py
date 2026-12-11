"""Muse Studio: a local web UI (127.0.0.1 only) over the factory and muse2api.

The API key stays on this side; the browser only talks to this server.
"""

from __future__ import annotations

import base64
import csv
import io
import hashlib
import hmac
import json
import math
import mimetypes
import re
import secrets
import shutil
import socket
import subprocess
import urllib.error
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import traceback
import webbrowser
from collections import deque
from dataclasses import dataclass, field
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse

from .claude import ClaudeWriter
from .quota_guard import QuotaGuard
from .client import ApiError, MuseClient
from .config import PROJECT_ROOT, Settings
from .errors import REGION_RE, FactoryError, Verdict, classify, vi_reason
from .characters import (ANGLES, add_photos, analyze_character, audio_count, cast_people, clear_voice, delete_image,
                         find_cast, image_count, lock_block, lock_mode, make_angles, new_character, set_voice,
                         voice_from_clip, voice_lock)
from . import camera, identity, kinds, publish
from .faces import LOOSE
from . import adstory, brain as brainlib, faceswap, likeness, login as loginlib, qc
from .ads import write_ads
from .films import (CLIP_SECONDS, FULL_FILM, MAX_LONG_SECONDS, POST_DEFAULTS, Library, add_take, base_job,
                    chosen_clip, clear_keyframe, ensure_takes, keyframe_path, drop_take, ensure_scene_ids, find_scene, keyframe_todo, long_parts, long_specs,
                    make_keyframes, new_film, voice_pilots, capture_voice, photo_keyframe, pick_take, plan_beats, produce_film, scene_specs, film_plan,
                    style_text, FREE_RENDERS_PER_WEEK, MAX_EPISODES, MAX_SCENES, MB_PER_SCENE, SCENE_SECONDS)
from .media import LOOKS, TRANSITIONS, probe
from .writer import GENRES, import_script, rewrite_episode, save_episodes, write_script
from .jobs import ASPECTS, JobSpec, load_jobs
from . import batch as batchlib
from . import batch_ai
from . import docs as docslib
from .jsonfile import read_json, write_json
from .samples import SampleLibrary, remake_specs
from .runner import Runner, Slots, batch_dir, join_groups, write_report
from .store import FAILED, Store
from .heal import revivable
from . import campaign as camp
from . import remix as remixlib
from . import audio, beatvideo
from .library import new_id
from . import instruments, novel, scoring
from . import lyrics as lyricslib
from . import music as musiclib
from .music import MusicLibrary, compose as compose_song, new_song, styles as music_styles

WEB_DIR = Path(__file__).parent / "web"
JOBS_DIR = PROJECT_ROOT / "jobs"
QUICK = "nhanh"
FACE_LOCK = "Đang khoá mặt: vẽ khung mở đầu"   # film keyframe_status while face-lock stills are drawn
_NAME = re.compile(r"^[0-9A-Za-z._-]{1,80}$")
_ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
_LOOPBACK = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
LAN_COOKIE = "studio_key"


def lan_key(s: Settings) -> str:
    """Access key for other machines on the wifi (studio --lan); kept so shared links stay valid."""
    path = s.output_dir / "lan-key.txt"
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError:
        key = ""
    if not re.fullmatch(r"[0-9A-Za-z_-]{8,64}", key):
        key = secrets.token_urlsafe(9)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key, encoding="utf-8")
    return key


def lan_addresses() -> list[str]:
    """This machine's IPv4 addresses on the local network, the default-route one first."""
    ips: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("10.255.255.255", 1))   # no packet is sent; just picks the outgoing interface
            ips.append(sk.getsockname()[0])
    except OSError:
        pass
    try:
        ips += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    return [ip for ip in dict.fromkeys(ips) if not ip.startswith(("127.", "169.254.", "0."))]
MAX_BODY = 40 * 1024 * 1024




@dataclass
class Run:
    thread: threading.Thread
    stop: threading.Event
    log: deque[str] = field(default_factory=lambda: deque(maxlen=200))


class Studio:
    def __init__(self, settings: Settings):
        self.s = settings
        self.client = MuseClient(settings.server, settings.api_key, timeout=30)
        self.slow = MuseClient(settings.server, settings.api_key, timeout=240)
        self.slots = Slots(settings.max_inflight)
        self.runs: dict[str, Run] = {}
        self.logs: dict[str, deque[str]] = {}
        self.lock = threading.Lock()
        self._stamps: set[str] = set()   # Tạo video ids handed out this second
        self.faceqc = likeness.FaceQC()
        self.faceswap = faceswap.FaceSwap()   # real-face swap after render (consented characters only)
        self.verify = self._verify   # black / frozen / too-short / clearly wrong face -> automatic re-render
        self.lanes = 0           # background jobs that need the Muse account right now (chat, images)
        self.status = MuseClient(settings.server, settings.api_key, timeout=5)  # status polls must never hang
        self._capacity = (0.0, max(1, settings.max_inflight))
        self.lib = Library(settings)
        self.samples = SampleLibrary(settings.output_dir)
        self.songs = MusicLibrary(settings.output_dir)
        instruments.setup(settings.output_dir / instruments.FOLDER_NAME)
        self.inst_job: dict = {}   # real-instrument download: {"done", "total", "error"}
        self.chores: dict[str, threading.Thread] = {}  # sheet / script writers
        self.claude = ClaudeWriter(settings.output_dir / "claude.json")  # optional script writer
        # an account out of video quota is parked alone; the others keep rendering
        self.guard = QuotaGuard(self.client, settings.output_dir / "tam-nghi.json",
                                lambda a, now: account_health(a, now), settings.quota_wait)
        self.client.writer = self.slow.writer = self.claude
        self.revived: dict[tuple[str, str], int] = {}   # (batch, job) -> automatic re-render rounds
        # memory of every render: lessons go to the script writer, accepted rewrites are reused at once
        self.brain = brainlib.ACTIVE = brainlib.Brain(settings.output_dir / brainlib.FOLDER)
        self.logins: dict[str, loginlib.Login] = {}   # open "Đăng nhập Muse" browser windows
        self.teaching: dict[str, dict] = {}   # account id -> {label, state cho|dang|xong|xem|loi, note}
        if settings.output_dir.resolve().is_relative_to(PROJECT_ROOT):   # the real studio, not a test sandbox
            threading.Thread(target=self._learn_history, daemon=True).start()

    def _learn_history(self) -> None:
        """Learn once from muse2api's own task history (refusals, timeouts) and write BAI-HOC.md."""
        try:
            added = self.brain.backfill(PROJECT_ROOT / "backend" / "data" / "tasks.json")
            if added or not self.brain.digest_path.is_file():
                self.brain.write_digest()
        except OSError as exc:
            print(f"[brain] {exc}")

    def brain_view(self) -> dict:
        self.brain.write_digest()
        info = self.brain.lessons()
        return {"digest": self.brain.digest_path.read_text(encoding="utf-8"), "notes": self.brain.notes(),
                "hints": self.brain.hints(), "done": info["done"], "lost": info["lost"], "teach": self.teaching,
                "risky": [w for w, _r, _a in info["risky"][:20]]}

    def save_brain(self, body: dict) -> dict:
        self.brain.save_notes(str(body.get("notes") or "")[:4000])
        return self.brain_view()

    def teach_muse(self) -> dict:
        """Write the factory skill (core rules + lessons) onto every enabled account's Muse VM, one by one."""
        if (t := self.chores.get("teach")) and t.is_alive():
            return {"teach": self.teaching}
        accounts = [a for a in (self.client.accounts().get("accounts") or []) if a.get("enabled", True)]
        if not accounts:
            raise FactoryError("Chưa có tài khoản Muse nào đang bật")
        prompt = brainlib.teach_prompt(brainlib.muse_skill(self.brain.hints()))
        self.teaching = {a["id"]: {"label": a.get("label") or a["id"], "state": "cho", "note": ""} for a in accounts}

        def run() -> None:
            for aid, row in self.teaching.items():
                row["state"] = "dang"
                try:
                    reply = self.slow.chat_on(aid, prompt, timeout=240)
                    ok = "ĐÃ LƯU" in reply.upper() or "DA LUU" in reply.upper()
                    row["state"], row["note"] = ("xong", "") if ok else ("xem", reply[:200])
                except (ApiError, OSError) as exc:
                    row["state"], row["note"] = "loi", vi_reason(str(exc))
        self.chores["teach"] = threading.Thread(target=run, daemon=True, name="teach")
        self.chores["teach"].start()
        return {"teach": self.teaching}

    MUSE_CHORES = ("script", "identity", "keyframes", "angles", "publish", "long", "music", "beat")
    TEXT_CHORES = ("script", "publish", "long", "music", "beat")   # Claude writes these when it has a key: no Muse lane
    RETRY_WAITS = (60.0, 180.0, 600.0)   # Muse down / overloaded / bad answer: try again by itself
    REVIVE_ROUNDS = 2                   # failed clips get re-queued by themselves this many times
    REVIVE_WAIT = 120.0                 # ... after a short rest (Muse is often just busy)
    IDENTITY_WAIT = 900.0               # auto-render waits this long for identity drawing to finish

    def capacity(self) -> int:
        """How many Muse jobs can run at once = healthy accounts x jobs per account (refreshed every
        minute). Sending more than the accounts can take only makes Muse queue and time out."""
        stamp, cached = self._capacity
        if time.time() - stamp > 60:
            if self.guard.wake():                      # a parked account got its quota back
                self._alerts = (0.0, [])
            try:
                stats = (self.status.accounts().get("stats") or {})
                count = int(stats.get("healthy") or stats.get("enabled") or 0) or int(self.status.ready().get("accounts") or 0)
            except (ApiError, ValueError, TypeError):
                count = 0
            count = max(0, count - len(self._no_video()))   # accounts Meta refuses video for take no video slot
            cached = max(1, min(16, count * max(1, self.s.jobs_per_account) or cached))
            self._capacity = (time.time(), cached)
            self.slots.limit = cached
        return cached

    def _quota_wait(self, _message: str) -> float:
        """A job came back "out of quota": park the empty account(s), recount slots, and tell
        the runner how long to wait (a minute while another account can still render)."""
        wait = self.guard.sweep()
        self._capacity = (0.0, self._capacity[1])
        self._alerts = (0.0, [])
        return wait

    def _hold(self) -> bool:
        """Runner asks before submitting a video: hold while a chat/image job waits for an account."""
        if self.lanes <= 0:
            return False
        return self.slots.used >= max(0, self.capacity() - self.lanes)

    def _lane(self, fn: Callable[[], object]) -> Callable[[], object]:
        def run() -> object:
            with self.lock:
                self.lanes += 1
            try:
                deadline = time.time() + 480  # let videos already rendering finish (2-4 min each)
                while self.slots.used and self.slots.used >= self.capacity() and time.time() < deadline:
                    time.sleep(2)
                return fn()
            finally:
                with self.lock:
                    self.lanes -= 1
        return run

    def _verify(self, path: Path) -> object:
        """Runner verify hook: picture QC, then face likeness for film clips (skipped when the
        faceqc container is not running)."""
        info = qc.check(path, cuts_ok=qc.wants_cuts(self._job_prompt(path)))
        try:
            if faceswap.swap_clip(self.lib, self.faceswap, path):   # the real face is back: score that
                info = probe(path)
        except (OSError, urllib.error.URLError, ValueError, subprocess.SubprocessError) as exc:
            print(f"[faceswap] {path.name}: {exc}")   # never block a render: the clip keeps Muse's face
        face = likeness.check_clip(self.lib, self.faceqc, path)
        if face and face.get("restored"):     # the earlier, truer-faced render is back in place
            info = probe(path)
        self._lock_voices(path.parent.parent.name.removeprefix("phim-"), {path.stem: path})
        return info

    def _job_prompt(self, clip: Path) -> str:
        """The prompt a rendered clip (<batch>/clips/<job>.mp4) was made from, "" when unknown."""
        store = Store(self.s.db_path)
        try:
            row = next((r for r in store.rows(clip.parent.parent.name) if r.job_id == clip.stem), None)
        finally:
            store.close()
        return row.spec.prompt if row else ""

    def _lock_voices(self, fid: str, clips: dict[str, Path]) -> None:
        """Khoá giọng: a speaker's first rendered line (their pilot, see films.voice_pilots) gives
        the voice every later line of theirs carries. Runs inside the verify hook, before the pilot
        counts as done, so the lines waiting for it get the voice before they are sent."""
        try:
            film = self.lib.film(fid)
        except (LookupError, OSError, ValueError):
            return   # not a film batch
        caught = False
        for key, job in voice_pilots(self.lib, film).items():
            clip = clips.get(job)
            if not (clip and clip.is_file() and probe(clip).has_audio):
                continue
            name = next(s["speaker"] for e in film["episodes"] for s in e["scenes"]
                        if (s.get("speaker") or "").lower() == key)
            try:
                capture_voice(self.lib, fid, name, clip, job)
                caught = True
            except (FactoryError, OSError) as exc:
                self._say(Library.batch_name(fid))(f"Không tách được giọng {name}: {_show_error(str(exc))}")
        if caught:   # waiting lines now carry the voice ([音频1]); finished ones show as edited
            store = Store(self.s.db_path)
            try:
                store.sync(Library.batch_name(fid), scene_specs(self.lib, self.lib.film(fid), self.samples),
                           keep_done=True)
            finally:
                store.close()

    def _chore(self, key: str, fn: Callable[[], object], again: Callable[[], object] | None = None,
               waiting: Callable[[str], object] | None = None,
               done: Callable[[], object] | None = None) -> None:
        """Run a slow Muse call (character sheet, script) in the background, once per key.
        With `waiting`, a failure is retried by itself after RETRY_WAITS (`again` = how to
        continue, e.g. resume the script); `waiting` shows the countdown on the record.
        `done` runs once after a step succeeds, outside the Muse lane."""
        kind = key.split("-", 1)[0]
        lane = kind in self.MUSE_CHORES and not (kind in self.TEXT_CHORES and self.claude.ready())
        steps = [fn] + ([again or fn] * len(self.RETRY_WAITS) if waiting else [])
        with self.lock:
            if (t := self.chores.get(key)) and t.is_alive():
                return

            def body() -> None:
                for n, step in enumerate(steps):
                    try:
                        (self._lane(step) if lane else step)()
                    except Exception as exc:  # status + error are stored on the record itself
                        if n == len(steps) - 1 or waiting is None:
                            return
                        wait = self.RETRY_WAITS[n]
                        waiting(_retry_note(exc, wait, n + 1, len(steps) - 1))
                        time.sleep(wait)
                        continue
                    if done is not None:
                        done()
                    return
            self.chores[key] = threading.Thread(target=body, name=key, daemon=True)
            self.chores[key].start()

    # ---- runners -------------------------------------------------------------
    def running(self, batch: str) -> bool:
        run = self.runs.get(batch)
        return bool(run and run.thread.is_alive())

    # batches the user paused stay paused after a restart; everything else resumes
    def _paused_path(self) -> Path:
        return self.s.output_dir / "paused.json"

    def paused(self) -> set[str]:
        try:
            return set(read_json(self._paused_path()))  # type: ignore[arg-type]
        except (OSError, ValueError, TypeError):
            return set()

    def _set_paused(self, batch: str, on: bool) -> None:
        with self.lock:
            names = self.paused()
            if (batch in names) == on:
                return
            names = names | {batch} if on else names - {batch}
            write_json(self._paused_path(), sorted(names), indent=None)

    def refs_dir_for(self, batch: str) -> Path:
        if batch == QUICK:
            return batch_dir(self.s, QUICK) / "refs"
        if batch.startswith(("phim-", "tt-") + BEAT_PREFIXES):
            return self.s.output_dir
        return JOBS_DIR

    def recover(self) -> list[str]:
        """After a restart: un-stick records whose background work died with the old process,
        and resume every batch with unfinished jobs unless the user paused it."""
        for film in self.lib.films():
            fid = film["id"]
            # "Studio đã tắt...": left failed by older versions that did not resume by themselves
            if film.get("script_status") == "writing" or (
                    film.get("script_status") == "failed" and (film.get("script_error") or "").startswith("Studio đã tắt")):
                self._resume_script(film)
            if film.get("face_lock_todo"):
                self.render_film(fid)                           # finish the face-lock stills, then render
            elif (film.get("keyframe_status") or "").startswith("Đang"):
                self.film_action(fid, "keyframes", {})          # draws only the missing ones
            ident = film.get("identity_status") or ""
            if ident.startswith("Đang đọc"):
                self.film_action(fid, "identity-analyze", {})
            elif ident.startswith("Đang"):
                self.film_action(fid, "identity-draw", {})      # draws only the missing ones
        for char in self.lib.characters():
            if not (char.get("analysis") or {}).get("checked"):   # never analysed (or faceqc was down)
                self._chore(f"analyze-{char['id']}", lambda cid=char["id"]: self._analyze(cid))
            if char.get("sheet_status") == "working":
                done = {a["view"] for a in char.get("angles") or []}
                self.make_angles(char["id"], [k for k, *_ in ANGLES if k not in done] or None)
        for r in remixlib.all_projects(self.s):  # remix work cut off by the restart
            if r.get("status") == "analysing":
                self._remix_analyse(r["id"])
            elif r.get("status") == "planning":
                self._remix_plan(r["id"])
            elif r.get("status") in ("rendering", "assembling"):
                self.start(remixlib.batch_name(r["id"]), JOBS_DIR)
        for c in camp.all_campaigns(self.s):     # ad plans / pictures cut off by the restart
            if c.get("plan_status") == "working":
                self._plan_campaign(c["id"])
            elif c.get("output") == "image":
                stuck = [sh["key"] for sh in c.get("shots") or [] if sh.get("status") in ("queued", "working")]
                if stuck:
                    self._render_images(c["id"], stuck)
        self._recover_sound()
        store = Store(self.s.db_path)
        try:
            unfinished = [b for b in store.batches()
                          if (c := store.counts(b))["running"] or c["pending"]
                          or any(revivable(r.error) for r in store.rows(b, FAILED))]   # revived in _work
        finally:
            store.close()
        paused = self.paused()
        resumed = [b for b in unfinished if b not in paused or store_running(self.s, b)]
        for name in resumed:
            self.start(name, self.refs_dir_for(name))
        return resumed

    def _recover_sound(self) -> None:
        """Songs still being made and sound videos still being planned / joined carry on."""
        for track in self.songs.tracks():
            if track.get("status") == "working":
                self.track_action(track["id"], "retry", {})
            elif (track.get("vocal") or {}).get("status") == "working" and (track.get("vocal") or {}).get("take"):
                self._sing(track["id"])
        by_id = {c["id"]: c for c in self.lib.characters()}
        for p in self.beat_list():
            cast = [by_id[c] for c in p.get("cast_ids") or [] if c in by_id]
            if p.get("status") == "planning" and p["kind"] == "mv" and p.get("shot_list"):
                self._chore(f"beat-{p['batch'][3:]}", lambda b=p["batch"], s=p["shot_list"], c=cast: self._plan_mv(b, s, c))
            elif p.get("status") == "planning" and p["kind"] == "gn":
                self._chore(f"voice-{p['batch'][3:]}", lambda b=p["batch"], c=cast: self._plan_voice(b, c))
            elif p.get("status") == "joining":
                self._chore(f"join-{p['batch']}", lambda b=p["batch"]: self._produce_beat(b, self._say(b)))

    def _resume_script(self, film: dict) -> None:
        """The writer died with the old process: carry on where it stopped."""
        fid = film["id"]
        if film.get("novel"):                                 # a novel: digests/episodes done are kept
            self._script_chore(fid, lambda: self._write_novel(fid))
            return
        if film.get("kind") != "ad" and film.get("source_script") and not film.get("bible"):
            text = film["source_script"]                      # imported script: read it again
            self._script_chore(fid, lambda: import_script(self.lib, self.slow, fid, text))
            return
        try:
            self.write_script(fid, resume=True)
        except FactoryError:                                  # every episode was already written
            self.lib.update_film(fid, script_status="ready", script_step="")

    def _script_chore(self, fid: str, fn: Callable[[], object], again: Callable[[], object] | None = None) -> None:
        self._chore(f"script-{fid}", fn, again, lambda msg: self.lib.update_film(
            fid, script_status="writing", script_error=None, script_step=msg), lambda: self._auto_render(fid))

    def _auto_render(self, fid: str) -> None:
        """Render tự động: a film whose script just finished starts rendering by itself.
        Identity analysis (import) and drawing (ads) run inside the script chore, before this;
        a manual identity chore still drawing is awaited so the first scenes get its portraits."""
        try:
            film = self.lib.film(fid)
            if not (film.get("auto_render") and film.get("script_status") == "ready"
                    and any(e.get("scenes") for e in film.get("episodes") or [])):
                return
            if (drawing := self.chores.get(f"identity-{fid}")) and drawing.is_alive():
                drawing.join(self.IDENTITY_WAIT)
            self.render_film(fid)
        except Exception as exc:  # the script is fine; "Dựng phim" is still there
            self._say(Library.batch_name(fid))(f"Không tự dựng được: {_show_error(str(exc))}")

    def start(self, batch: str, refs_dir: Path) -> None:
        self._set_paused(batch, False)
        with self.lock:
            if self.running(batch):
                return
            log = self.logs.setdefault(batch, deque(maxlen=200))
            stop = threading.Event()
            thread = threading.Thread(target=self._work, args=(batch, refs_dir, stop, log),
                                      name=f"batch-{batch}", daemon=True)
            self.runs[batch] = Run(thread, stop, log)
            thread.start()

    def stop(self, batch: str) -> None:
        self._set_paused(batch, True)
        run = self.runs.get(batch)
        if run:
            run.stop.set()

    def _work(self, batch: str, refs_dir: Path, stop: threading.Event, log: deque[str]) -> None:
        def say(msg: str) -> None:
            log.append(f"{time.strftime('%H:%M:%S')} {msg}")

        store = Store(self.s.db_path)
        try:
            while True:
                self.capacity()
                out = Runner(self.s, self.client, store, batch, refs_dir, log=say, verify=self.verify,
                             sleep=stop.wait, slots=self.slots, should_stop=stop.is_set, hold=self._hold,
                             chain_ok=lambda clip: not (likeness.weak_clip(clip) or qc.flawed_clip(clip)),
                             quota_wait=self._quota_wait, brain=self.brain).run()
                write_report(self.s, store, batch)
                if out.interrupted or out.fatal:
                    break
                if self._revive(store, batch, say):
                    continue                 # assemble once the revived clips are in
                if batch.startswith("phim-"):
                    self._produce(batch, say)
                elif batch.startswith("dl-"):
                    self._remix_assemble(batch.removeprefix("dl-"), store, say)
                elif batch.startswith("qc-"):
                    self._campaign_assemble(batch.removeprefix("qc-"), store, say)
                elif batch.startswith(BEAT_PREFIXES):
                    self._produce_beat(batch, say)
                else:
                    join_groups(self.s, store, batch, say)
                # jobs queued while we were joining (redo / take / render) would otherwise wait forever
                if stop.is_set() or not store.counts(batch)["pending"]:
                    break
        except Exception as exc:  # keep the server alive; show the reason in the UI
            traceback.print_exc()    # the Studio window keeps where it broke
            say(f"✗ Lỗi: {exc or type(exc).__name__} (Bấm Chạy tiếp để thử lại)")
        finally:
            store.close()

    def _revive(self, store: Store, batch: str, say: Callable[[str], None]) -> int:
        """Failed clips are not left behind: re-queue them (busy Muse, timeouts, refusals that get
        a softer prompt) a couple of rounds before giving up. Broken input stays failed."""
        count = 0
        for row in store.rows(batch, FAILED):
            key = (batch, row.job_id)
            if self.revived.get(key, 0) >= self.REVIVE_ROUNDS or not revivable(row.error):
                continue
            self.revived[key] = self.revived.get(key, 0) + 1
            store.mark_retry(batch, row.job_id, row.error or "", time.time() + self.REVIVE_WAIT, attempts=0)
            count += 1
        if count:
            say(f"↻ Tự dựng lại {count} cảnh lỗi sau {int(self.REVIVE_WAIT // 60)} phút")
        return count

    # ---- views ---------------------------------------------------------------
    def overview(self) -> dict:
        try:
            ready = self.client.ready()
            server = {"ok": True, "accounts": ready.get("accounts", 0)}
        except ApiError as exc:
            server = {"ok": False, "error": str(exc)}
        store = Store(self.s.db_path)
        try:
            batches = []
            for name in store.batches():
                rows = store.rows(name)
                counts = store.counts(name)
                cover = next((r for r in reversed(rows) if r.status == "done" and r.output), None)
                batches.append({
                    "name": name, "counts": counts, "total": len(rows),
                    "running": self.running(name),
                    "cover": _file_url(self.s, cover.output) if cover else None,
                    "aspect": rows[0].spec.aspect if rows else "9:16",
                    "updated": max((r.submitted_at or 0) for r in rows) if rows else 0,
                    "last": (self.logs.get(name) or [""])[-1] if self.logs.get(name) else "",
                })
        finally:
            store.close()
        batches.sort(key=lambda b: (not b["running"], -b["updated"], b["name"]))
        return {"server": server, "batches": batches, "titles": self.titles(),
                "slots": {"used": self.slots.used, "limit": self.slots.limit},
                "account_alerts": self.account_alerts() if server.get("ok") else []}

    CHORE_LABELS = {"script": "Viết kịch bản", "keyframes": "Vẽ khung mở đầu", "identity": "Bộ nhận diện",
                    "angles": "Vẽ góc mặt nhân vật", "produce": "Ghép phim", "publish": "Gói đăng", "music": "Soạn nhạc",
                    "musicqc": "Nghe nhịp bài nhạc", "beat": "Video theo nhạc", "long": "Video dài",
                    "instruments": "Tải bộ nhạc cụ", "campaign": "Quảng cáo", "remix": "Dựng từ video có sẵn"}
    DEFAULT_RENDER_SECONDS = 240.0

    def queue(self) -> dict:
        """Everything the studio is doing, ComfyUI-queue style: renders running (with how long),
        waiting per batch with an ETA from the real median render time, and background chores."""
        now = time.time()
        titles = {QUICK: "Tạo video", **self.titles()}
        store = Store(self.s.db_path)
        try:
            avg = store.render_seconds() or self.DEFAULT_RENDER_SECONDS
            running, batches = [], []
            for name in store.batches():
                rows = store.rows(name)
                active = [r for r in rows if r.status == "running"]
                waiting = [r for r in rows if r.status == "pending"]
                if not active and not waiting:
                    continue
                for r in active:
                    elapsed = max(0.0, now - (r.submitted_at or now))
                    running.append({"batch": name, "title": titles.get(name) or name, "job": r.job_id,
                                    "prompt": r.spec.prompt[:140], "elapsed": round(elapsed), "attempts": r.attempts,
                                    "progress": round(min(0.97, elapsed / avg), 2)})
                batches.append({"batch": name, "title": titles.get(name) or name, "running": len(active),
                                "waiting": len(waiting), "done": sum(1 for r in rows if r.status == "done"),
                                "failed": sum(1 for r in rows if r.status == "failed"), "total": len(rows),
                                "active": self.running(name), "paused": name in self.paused()})
        finally:
            store.close()
        capacity = max(1, self.capacity())
        left = sum(max(0.0, avg - r["elapsed"]) for r in running)
        for b in batches:   # batches share the slots: ETA if the whole queue drains at full capacity
            b["eta"] = round(left / capacity + -(-sum(x["waiting"] for x in batches) // capacity) * avg)                 if b["active"] and not b["paused"] else None
        chores = [{"key": key, "label": self.CHORE_LABELS.get(key.split("-", 1)[0], key.split("-", 1)[0]),
                   "title": titles.get(Library.batch_name(key.split("-", 1)[1].split("-")[0])) if "-" in key else ""}
                  for key, thread in list(self.chores.items()) if thread.is_alive()]
        return {"slots": {"used": self.slots.used, "limit": self.slots.limit, "capacity": capacity},
                "render_seconds": round(avg), "running": sorted(running, key=lambda r: -r["elapsed"]),
                "batches": batches, "chores": chores,
                "eta": round(left / capacity + -(-sum(b["waiting"] for b in batches) // capacity) * avg)
                if running or any(b["waiting"] for b in batches) else 0}

    def batch(self, name: str) -> dict:
        store = Store(self.s.db_path)
        try:
            rows = store.rows(name)
            if not rows and name != QUICK:
                raise LookupError(name)
            jobs = [{
                "id": r.job_id, "status": r.status, "prompt": r.spec.prompt,
                "aspect": r.spec.aspect, "duration": r.spec.duration, "group": r.spec.group,
                "order": r.spec.order, "attempts": r.attempts, "error": r.error,
                "seconds": r.seconds, "submitted_at": r.submitted_at,
                "url": _file_url(self.s, r.output) if r.output else None,
                "face": likeness.clip_score(Path(r.output)) if r.output else None,
            } for r in rows]
            counts = store.counts(name)
        finally:
            store.close()
        final_dir = batch_dir(self.s, name) / "final"
        finals = [{"name": p.stem, "url": _file_url(self.s, str(p))}
                  for p in sorted(final_dir.glob("*.mp4"))]
        view = {"name": name, "jobs": jobs, "counts": counts, "finals": finals,
                "running": self.running(name), "log": list(self.logs.get(name, []))[-40:]}
        if name == QUICK:
            view["long"] = self._long_meta()
        draft = JOBS_DIR / f"{name}.lo.json"
        if draft.is_file():                  # built in the batch editor: can be reopened
            view["draft"] = read_json(draft)
        return view

    def titles(self) -> dict[str, str]:
        out = {Library.batch_name(f["id"]): f["title"] for f in self.lib.films()}
        for folder in self.samples.folders():
            for s in self.samples.samples(folder["id"]):
                for r in s.get("remakes") or []:
                    out[r["batch"]] = f"Tái tạo: {s['name']}"
        for project in self.beat_list():
            out[project["batch"]] = f"{beatvideo.KINDS[project['kind']]}: {project.get('title') or ''}".rstrip(": ")
        return out

    def library(self) -> list[dict]:
        titles = self.titles()
        store = Store(self.s.db_path)
        try:
            items = []
            for name in store.batches():
                for r in store.rows(name, "done"):
                    if r.output:
                        items.append({"batch": name, "id": r.job_id, "prompt": r.spec.prompt,
                                      "aspect": r.spec.aspect, "seconds": r.seconds,
                                      "url": _file_url(self.s, r.output), "kind": "clip",
                                      "t": Path(r.output).stat().st_mtime if Path(r.output).exists() else 0})
                for p in (batch_dir(self.s, name) / "final").glob("*.mp4"):
                    if name in titles and p.stem == FULL_FILM:
                        label = f"{titles[name]}, trọn bộ"
                    elif name in titles and re.fullmatch(r"tap\d+", p.stem):
                        label = f"{titles[name]}, tập {int(p.stem[3:])}"
                    elif name.startswith(BEAT_PREFIXES) and name in titles:
                        label = titles[name]
                    else:
                        label = f"Video hoàn chỉnh {p.stem}"
                    items.append({"batch": name, "id": p.stem, "prompt": label,
                                  "aspect": "", "seconds": None, "kind": "final",
                                  "url": _file_url(self.s, str(p)), "t": p.stat().st_mtime})
        finally:
            store.close()
        return sorted(items, key=lambda i: -i["t"])

    # ---- actions -------------------------------------------------------------
    def quick(self, body: dict) -> dict:
        prompt = str(body.get("prompt") or "").strip()
        aspect = str(body.get("aspect") or self.s.default_aspect)
        duration = int(body.get("duration") or self.s.default_duration)
        source = docslib.docs_block([d for d in body.get("docs") or [] if isinstance(d, dict)])
        if not prompt and source:
            prompt = "Làm video từ nội dung tài liệu đính kèm."
        if not prompt:
            raise FactoryError("Hãy mô tả video bạn muốn")
        if aspect not in ASPECTS or not 1 <= duration <= MAX_LONG_SECONDS:
            raise FactoryError("Tỉ lệ hoặc thời lượng không hợp lệ")
        refs_dir = batch_dir(self.s, QUICK) / "refs"
        media = self._quick_media([str(i) for i in body.get("media") or []])
        if len(body.get("images") or []) + len(media) > batchlib.MAX_REFS:
            raise FactoryError(f"Tối đa {batchlib.MAX_REFS} ảnh, video, âm thanh cho một video")
        images = tuple(_save_data_url(u, refs_dir) for u in body.get("images") or []) + media
        prompt = batchlib.to_muse_tokens(prompt)       # [Video 1] -> [视频1] etc.
        if move := camera.line(body.get("camera")):   # composer's camera preset (Veo-style control)
            prompt += "\n" + move
        count = max(1, min(int(body.get("count") or 1), 8))
        stamp = self._quick_stamp()
        cast = self._cast(body.get("cast"), prompt)
        if body.get("multi") and duration > CLIP_SECONDS:   # "Nhiều cảnh": one sentence -> a multi-shot film
            return self._quick_film(prompt, aspect, duration, cast, source)
        long = duration > CLIP_SECONDS or bool(source)
        # later parts of a long video carry the chained frame instead of the user's media
        budget = batchlib.MAX_REFS - (max(len(images), 1) if long else len(images))
        if cast and budget <= 0:
            raise FactoryError("Đã đủ 10 tư liệu, hãy bớt ảnh/video đính kèm để còn chỗ cho mặt nhân vật")
        people = cast_people(self.lib, cast, budget)
        if long:   # documents: Muse reads them first (background)
            return self._quick_long(prompt, aspect, duration, images, count, stamp, refs_dir, source,
                                    people, [c["id"] for c in cast])
        faces, locks = lock_block(people, image_count(images), lock_mode(prompt, str(body.get("lock_mode") or "")))
        voice, said = voice_lock(self.lib, cast, prompt, audio_count(images),
                                 batchlib.MAX_REFS - len(images) - len(faces))
        faces, locks = faces + voice, locks + said
        text = prompt + ("\n\n" + "\n".join(locks) if locks else "")
        specs = [JobSpec(job_id=f"{stamp}-{i + 1}" if count > 1 else stamp, prompt=text,
                         aspect=aspect, duration=duration, images=images + tuple(faces),
                         extra="" if count == 1 else f"Phiên bản {i + 1}")
                 for i in range(count)]
        if cast:
            likeness.save_cast(batch_dir(self.s, QUICK), {sp.job_id: [c["id"] for c in cast] for sp in specs})
        store = Store(self.s.db_path)
        try:
            store.sync(QUICK, specs)
        finally:
            store.close()
        self.start(QUICK, refs_dir)
        return {"batch": QUICK, "ids": [s.job_id for s in specs], "cast": [c["name"] for c in cast]}

    MAX_CAST = 4   # more faces than this per video and Muse starts mixing them up

    def _cast(self, picked: object, text: str) -> list[dict]:
        """Library characters for one prompt: the ones it names ("Lan", "@Lan") lead, then those
        picked in the form. Unknown ids are ignored (the character may have been deleted)."""
        chars = self.lib.characters()
        by_id = {c["id"]: c for c in chars}
        out = find_cast(text, chars)
        for cid in picked if isinstance(picked, list) else []:
            if str(cid) in by_id and by_id[str(cid)] not in out:
                out.append(by_id[str(cid)])
        return out[:self.MAX_CAST]

    # long quick videos: Muse splits the idea into beats (slow chat call, so in the background),
    # then the parts render chained and join_groups glues them into final/<id>.mp4
    def _long_path(self) -> Path:
        return batch_dir(self.s, QUICK) / "long.json"

    def _long_meta(self) -> dict:
        try:
            return read_json(self._long_path())  # type: ignore[return-value]
        except (OSError, ValueError):
            return {}

    def _set_long(self, base: str, **fields: object) -> None:
        with self.lock:
            meta = self._long_meta()
            meta[base] = {**meta.get(base, {}), **fields}
            write_json(self._long_path(), meta, indent=None)

    SHOT_SECONDS = 7.5   # "Nhiều cảnh": one shot per this many seconds (Muse clips are 5-10 s)

    def _quick_stamp(self) -> str:
        """Job id base for Tạo video: the clock, made unique (…36b, …36c) when several requests land
        in one second; they used to share an id, so each one replaced the previous job."""
        with self.lock:
            clock = time.strftime("%m%d-%H%M%S")
            used = self._stamps if self._stamps and next(iter(self._stamps))[:11] == clock else set()
            stamp = next(clock + suffix for suffix in ["", *"bcdefghijklmnopqrstuvwxyz"] if clock + suffix not in used)
            self._stamps = used | {stamp}
            return stamp

    def _quick_film(self, prompt: str, aspect: str, seconds: int, cast: list[dict], source: str = "") -> dict:
        """Seedance-style multi-shot: one sentence becomes a one-episode film in Xưởng phim. The writer
        breaks it into shots with their own camera, light and sound, the cast keeps its faces (face
        lock), and it renders and assembles by itself (auto_render)."""
        shots = max(2, min(MAX_SCENES, round(seconds / self.SHOT_SECONDS)))
        words = re.sub(r"\s+", " ", prompt.split("\n")[0]).strip().split(" ")
        title = " ".join(words[:8]) + ("…" if len(words) > 8 else "")
        film = self.add_film({"title": title[:80], "idea": (prompt + ("\n" + source if source else ""))[:3000],
                              "aspect": aspect, "cast": [c["id"] for c in cast], "episodes": 1, "scenes": shots,
                              "split": "custom", "style": "dien-anh", "auto_render": True, "chain": True})
        return {"film": film["id"], "scenes": shots, "cast": [c["name"] for c in cast]}

    def _quick_long(self, prompt: str, aspect: str, seconds: int, images: tuple[str, ...],
                    count: int, stamp: str, refs_dir: Path, source: str = "",
                    people: list | None = None, cids: list[str] | None = None) -> dict:
        """source: text of attached documents, read by Muse only while planning the beats."""
        parts = len(long_parts(seconds))
        bases = [stamp if count == 1 else f"{stamp}-{i + 1}" for i in range(count)]
        for base in bases:
            self._set_long(base, prompt=prompt, seconds=seconds, parts=parts, aspect=aspect,
                           created=time.time(), planning=True, docs=bool(source))

        names = ", ".join(f"{n} ({look})" if look else n for n, look, *_ in people or [])
        note = f"\nNhân vật có sẵn (giữ đúng tên): {names}." if names else ""   # the planner keeps their names

        def plan() -> None:
            for i, base in enumerate(bases):
                try:
                    idea = prompt + note
                    beats = plan_beats(self.slow, idea + source, parts, seconds)
                    beats = [prompt if b == idea + source else b for b in beats]  # chat failed: no doc dump
                    specs = long_specs(prompt, aspect, seconds, images, base, beats,
                                       extra="" if count == 1 else f"Phiên bản {i + 1}", people=people)
                    if cids:
                        likeness.save_cast(batch_dir(self.s, QUICK), {sp.job_id: cids for sp in specs})
                    store = Store(self.s.db_path)
                    try:
                        store.sync(QUICK, specs)
                    finally:
                        store.close()
                finally:
                    self._set_long(base, planning=False)
                self.start(QUICK, refs_dir)
        self._chore(f"long-{stamp}", plan)
        return {"batch": QUICK, "ids": bases, "parts": parts, "cast": [p[0] for p in people or []]}

    # ---- batch builder: media tray + rows -------------------------------------
    def _media_view(self, item: dict) -> dict:
        folder = batchlib.media_dir(self.s)
        return {**item, "url": _file_url(self.s, str(folder / item["file"])),
                "thumb_url": _file_url(self.s, str(folder / item["thumb"])) if item.get("thumb") else None}

    def media(self) -> dict:
        items = sorted(batchlib.list_media(self.s).values(), key=lambda i: -i.get("created", 0))
        return {"items": [self._media_view(i) for i in items]}

    def delete_media(self, body: dict) -> dict:
        ids = [str(i) for i in body.get("ids") or []]
        return {"deleted": batchlib.delete_media(self.s, ids)}

    def upload_media(self, filename: str, stream, size: int) -> dict:
        return self._media_view(batchlib.save_media(self.s, filename, stream, size))

    def _quick_media(self, ids: list[str]) -> tuple[str, ...]:
        """Tray ids (videos, audio uploaded from Tạo video) -> file paths, Muse's size limits checked."""
        index = batchlib.list_media(self.s)
        folder = batchlib.media_dir(self.s)
        paths: list[str] = []
        total = 0
        for mid in ids:
            item = index.get(mid)
            if not item or not (folder / item["file"]).is_file():
                raise FactoryError("Một tư liệu đính kèm đã bị xoá, hãy thêm lại")
            paths.append(str(folder / item["file"]))
            total += item.get("bytes") or 0
        if total > batchlib.MAX_TOTAL_BYTES:
            raise FactoryError(f"Tổng tư liệu {total // 2**20} MB, Muse nhận tối đa 100 MB mỗi video")
        return tuple(paths)

    @staticmethod
    def read_doc(filename: str, stream, size: int) -> dict:
        if not 0 < size <= docslib.MAX_DOC_BYTES:
            left = size
            while left > 0 and (chunk := stream.read(min(1 << 20, left))):  # drain, or Windows resets
                left -= len(chunk)
            raise FactoryError("Tài liệu tối đa 30 MB")
        text = docslib.extract_text(filename, stream.read(size))
        return {"name": Path(filename).name[:120], "text": text, "chars": len(text)}

    def build_batch(self, body: dict) -> dict:
        name = re.sub(r"[^0-9A-Za-z._-]+", "-", str(body.get("name") or "")).strip("-.")
        if not name or not _NAME.match(name) or name == QUICK or name.startswith(("phim-", "tt-") + BEAT_PREFIXES):
            raise FactoryError("Tên lô chỉ gồm chữ không dấu, số, - hoặc _")
        rows = body.get("rows")
        picked = [str(c) for c in body.get("cast") or []] if isinstance(body.get("cast"), list) else []
        mode = str(body.get("lock_mode") or "auto")
        chars = self.lib.characters()

        def lock(prompt: str, offset: int, budget: int, audio: int = 0) -> tuple[list[str], list[str], list[str]]:
            named = find_cast(prompt, chars)   # a row naming people uses just them
            cast = named[:self.MAX_CAST] if named else self._cast(picked, "")
            faces, lines = lock_block(cast_people(self.lib, cast, budget), offset, lock_mode(prompt, mode))
            voice, said = voice_lock(self.lib, cast, prompt, audio, budget - len(faces))
            return faces + voice, lines + said, [c["id"] for c in cast]

        jobs_cast: dict[str, list[str]] = {}
        specs = batchlib.build_specs(self.s, rows, join=bool(body.get("join")), chain=bool(body.get("chain")),
                                     lock=lock, cast_out=jobs_cast)
        if jobs_cast:
            likeness.save_cast(batch_dir(self.s, name), jobs_cast)
        draft = {"rows": rows, "join": bool(body.get("join")), "chain": bool(body.get("chain")), "cast": picked}
        write_json(JOBS_DIR / f"{name}.lo.json", draft)        # lets the editor reopen and tweak the batch
        store = Store(self.s.db_path)
        try:
            counts = store.sync(name, specs)
        finally:
            store.close()
        if body.get("start", True):
            self.start(name, JOBS_DIR)
        return {"name": name, "total": len(specs), **counts}

    def import_doc(self, filename: str, stream, size: int) -> dict:
        """Word / Excel / PowerPoint / PDF / text -> items (one per future video); the
        pictures inside go to the media tray, attached to the item they sit in."""
        if not 0 < size <= docslib.MAX_DOC_BYTES:
            left = size
            while left > 0 and (chunk := stream.read(min(1 << 20, left))):  # drain, or Windows resets
                left -= len(chunk)
            raise FactoryError("Tài liệu tối đa 30 MB")
        units = docslib.extract_units(filename, stream.read(size))
        stem = re.sub(r"[^0-9A-Za-zÀ-ỹ_-]+", "-", Path(filename).stem).strip("-")[:40] or "tai-lieu"
        out, pictures = [], 0
        for n, unit in enumerate(units, start=1):
            ids: list[str] = []
            for k, (name, data) in enumerate(unit["images"], start=1):
                if len(ids) >= batchlib.MAX_REFS:
                    break
                try:
                    item = batchlib.save_media(self.s, f"{stem}-{n}-{k}{Path(name).suffix}", io.BytesIO(data), len(data))
                except FactoryError:
                    continue                      # odd picture format: keep the text
                if item["id"] not in ids:
                    ids.append(item["id"])
                    pictures += 1
            out.append({"text": unit["text"], "media": ids})
        return {"name": Path(filename).name[:120], "units": out, "images": pictures}

    def _batch_shape(self, body: dict) -> tuple[str, int, str]:
        aspect = str(body.get("aspect") or self.s.default_aspect)
        if aspect not in ASPECTS:
            aspect = self.s.default_aspect
        try:
            duration = max(1, min(10, int(body.get("duration") or 10)))
        except (TypeError, ValueError):
            duration = 10
        brief = str(body.get("brief") or "")
        cast = self._cast(body.get("cast"), "")
        if cast:   # the writer must name them: a named character gets its face locked when rendering
            people = ", ".join(c["name"] + (f" ({c['description'][:80]})" if c.get("description") else "")
                               for c in cast)
            brief = (f"Nhân vật có sẵn: {people}. Khi cảnh có người, gọi đúng tên các nhân vật này trong prompt "
                     "(không tả lại khuôn mặt, ảnh thật được gắn tự động). " + brief)   # first: brief is cut at 600
        return aspect, duration, brief

    def batch_ideas(self, body: dict) -> dict:
        aspect, duration, brief = self._batch_shape(body)
        return batch_ai.ideas(self.slow, list(body.get("units") or []), brief, aspect, duration,
                              batchlib.list_media(self.s), batchlib.media_dir(self.s))

    def batch_polish(self, body: dict) -> dict:
        aspect, duration, brief = self._batch_shape(body)
        return batch_ai.polish(self.slow, list(body.get("rows") or []), batchlib.list_media(self.s),
                               brief, aspect, duration, batchlib.media_dir(self.s))

    def upload_batch(self, body: dict) -> dict:
        name = re.sub(r"[^0-9A-Za-z._-]+", "-", str(body.get("name") or "")).strip("-.")
        text = str(body.get("csv") or "")
        if body.get("lines"):
            prompts = [ln.strip() for ln in str(body["lines"]).splitlines() if ln.strip()]
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["prompt", "aspect"])
            writer.writerows([p, str(body.get("aspect") or self.s.default_aspect)] for p in prompts)
            text = buf.getvalue()
        if not name or not _NAME.match(name) or name == QUICK:
            raise FactoryError("Tên lô chỉ gồm chữ không dấu, số, - hoặc _")
        if not text.strip():
            raise FactoryError("File CSV trống")
        JOBS_DIR.mkdir(parents=True, exist_ok=True)
        path = JOBS_DIR / f"{name}.csv"
        tmp = path.with_suffix(".upload")
        tmp.write_text(text, encoding="utf-8-sig")
        try:
            specs = load_jobs(tmp, self.s.default_aspect, self.s.default_duration)
        except FactoryError:
            tmp.unlink(missing_ok=True)
            raise
        tmp.replace(path)  # keep the CSV next to its reference images
        store = Store(self.s.db_path)
        try:
            counts = store.sync(name, specs)
        finally:
            store.close()
        if body.get("start", True):
            self.start(name, JOBS_DIR)
        return {"name": name, "total": len(specs), **counts}

    # ---- remix ("Dựng từ video có sẵn") -----------------------------------------
    def _remix_url(self, pid: str, name: str | None) -> str | None:
        return _file_url(self.s, str(remixlib.folder(self.s, pid) / name)) if name else None

    def remixes(self) -> dict:
        items = []
        for r in remixlib.all_projects(self.s):
            frames = r.get("frames") or []
            items.append({"id": r["id"], "title": r.get("title"), "status": r.get("status"),
                          "seconds": r["source"]["seconds"], "created": r.get("created"),
                          "cover": self._remix_url(r["id"], frames[len(frames) // 3]["file"]) if frames else None})
        return {"items": items}

    def remix(self, pid: str) -> dict:
        r = remixlib.load(self.s, pid)
        batch = remixlib.batch_name(pid)
        store = Store(self.s.db_path)
        try:
            jobs = store.status_map(batch)
            errors = {row.job_id: row.error or "" for row in store.rows(batch, FAILED)}
        finally:
            store.close()
        media = batchlib.list_media(self.s)
        folder = batchlib.media_dir(self.s)

        def ref_view(ref: dict) -> dict:
            item = media.get(ref["id"]) or {}
            name = item.get("thumb") or (item.get("file") if item.get("kind") == "image" else None)
            return {**ref, "thumb": _file_url(self.s, str(folder / name)) if name else None,
                    "url": _file_url(self.s, str(folder / item["file"])) if item.get("file") else None,
                    "missing": not item}
        items = []
        for it in r.get("items") or []:
            view = {**it, "status": "ready" if it["kind"] == "asset" else "draft", "url": None, "error": None}
            if it["kind"] == "ai" and it["key"] in jobs:
                status, output = jobs[it["key"]]
                view["status"] = {"pending": "queued", "running": "working"}.get(status, status)
                view["url"] = _file_url(self.s, output) if output and status == "done" else None
                view["error"] = vi_reason(errors[it["key"]]) if it["key"] in errors else None
            items.append(view)
        size = remixlib.out_size(r)
        return {**r, "items": items, "refs": [ref_view(x) for x in r.get("refs") or []],
                "preview_url": self._remix_url(pid, "preview.mp4") if r.get("frames") else None,
                "final_url": self._remix_url(pid, r.get("final")),
                "frames": [{"t": f["t"], "url": self._remix_url(pid, f["file"])} for f in r.get("frames") or []],
                "out": {"width": size[0], "height": size[1], "fps": remixlib.out_fps(r)},
                "error": _show_error(r.get("error")),
                "writer": "claude" if self.claude.ready() else "muse",
                "running": self.running(batch)}

    def remix_upload(self, filename: str, stream, size: int) -> dict:
        r = remixlib.save_source(self.s, filename, stream, size)
        self._remix_analyse(r["id"])
        return self.remix(r["id"])

    def _remix_analyse(self, pid: str) -> None:
        self._chore(f"remixan-{pid}", lambda: remixlib.analyse(self.s, pid))

    def _remix_plan(self, pid: str) -> None:
        remixlib.update(self.s, pid, status="planning", step="AI đang xem video và lên kế hoạch", error=None, note=None)

        def run() -> None:
            r = remixlib.load(self.s, pid)
            title = ""
            try:
                items, title = remixlib.plan(self.s, self.slow, r)
                note = None
            except Exception as exc:  # writer down or unusable answer: still give an editable plan
                items = remixlib.fallback_plan(r)
                note = f"AI chưa lên được kế hoạch ({vi_reason(str(exc))}), đã rải sẵn cảnh chèn cơ bản để bạn sửa."
            changes: dict = {"items": items, "status": "planned", "step": "", "note": note}
            if title and not r.get("title_set"):
                changes["title"] = title
            remixlib.update(self.s, pid, **changes)
        self._chore(f"remixplan-{pid}", run)

    def remix_action(self, pid: str, verb: str, body: dict) -> dict:
        r = remixlib.load(self.s, pid)
        batch = remixlib.batch_name(pid)
        if verb == "delete":
            self.stop(batch)
            remixlib.delete(self.s, pid)
            return {"ok": True}
        if r.get("status") == "analysing":
            raise FactoryError("Đang đọc video gốc, chờ một chút")
        changes = remixlib.clean_brief(self.s, body)
        if changes:
            r = remixlib.update(self.s, pid, **changes)
        if "items" in body:
            r = remixlib.update(self.s, pid, items=remixlib.clean_items(r, body.get("items")))
        if verb == "save":
            return self.remix(pid)
        if verb == "plan":
            self._remix_plan(pid)
            return self.remix(pid)
        if verb == "render":
            specs = remixlib.video_specs(self.s, r)
            if not r.get("items"):
                raise FactoryError("Chưa có cảnh chèn nào. Bấm AI lên kế hoạch hoặc thêm cảnh.")
            store = Store(self.s.db_path)
            try:
                store.prune(batch, {sp.job_id for sp in specs})
                store.sync(batch, specs)
                keys = {str(k) for k in body.get("redo") or []}
                for sp in specs:
                    if sp.job_id in keys:           # "Dựng lại" on one cutaway
                        store.redo(batch, sp)
                store.reset_failed(batch)
            finally:
                store.close()
            for sp in specs:
                self.revived.pop((batch, sp.job_id), None)
            remixlib.update(self.s, pid, status="rendering", step="Muse đang dựng cảnh minh hoạ", error=None, note=None)
            self.start(batch, JOBS_DIR)
            return self.remix(pid)
        raise LookupError(verb)

    def _remix_assemble(self, pid: str, store: Store, say: Callable[[str], None]) -> None:
        try:
            r = remixlib.load(self.s, pid)
        except LookupError:
            return
        batch = remixlib.batch_name(pid)
        if store.counts(batch)["pending"] or r.get("status") not in ("rendering", "assembling"):
            return
        clips = {job: Path(out) for job, (status, out) in store.status_map(batch).items()
                 if status == "done" and out}
        remixlib.update(self.s, pid, status="assembling", step="Bắt đầu ghép")
        try:
            remixlib.assemble(self.s, pid, clips, lambda m: remixlib.update(self.s, pid, step=m))
            say("✓ Đã ghép video hoàn chỉnh")
        except Exception as exc:  # shown on the project with a retry button
            remixlib.update(self.s, pid, status="failed", step="", error=str(exc)[:300])
            say(f"✗ Ghép lỗi: {exc}")

    # ---- ad studio ("Quảng cáo") ----------------------------------------------
    CAMP_VIDEO_SECONDS = 150   # progress estimate before any real render was measured
    CAMP_IMAGE_SECONDS = 75
    def campaign_options(self) -> dict:
        return {"purposes": [{"key": k, "label": label} for k, label, _ in camp.PURPOSES],
                "styles": [{"key": k, "label": v[0]} for k, v in camp.STYLES.items()],
                "image_aspects": list(camp.IMAGE_ASPECTS), "video_aspects": list(camp.VIDEO_ASPECTS),
                "max_shots": camp.MAX_SHOTS, "writer": "claude" if self.claude.ready() else "muse",
                "lengths": list(adstory.LENGTHS),
                "product_kinds": [{"key": k, "label": v[0]} for k, v in adstory.PRODUCT_KINDS.items()],
                "beats": {k: v[0] for k, v in adstory.BEATS.items()}, "narrator": adstory.NARRATOR}

    def campaigns(self) -> dict:
        items = []
        for c in camp.all_campaigns(self.s):
            shots = c.get("shots") or []
            cover = next((self._camp_url(c, sh) for sh in shots if sh.get("file")), None)
            items.append({"id": c["id"], "title": c.get("title"), "output": c.get("output"),
                          "purpose": c.get("purpose"), "count": len(shots), "created": c.get("created"),
                          "cover": cover})
        return {"items": items, "options": self.campaign_options()}

    def _camp_url(self, c: dict, shot: dict) -> str | None:
        if not shot.get("file"):
            return None
        return _file_url(self.s, str(camp.folder(self.s, c["id"]) / shot["file"]))

    def _ref_view(self, ref: dict) -> dict:
        files = camp.ref_files(self.s, self.lib, ref)
        thumb = None
        if ref["source"] == "media":
            item = batchlib.list_media(self.s).get(ref["id"]) or {}
            if item.get("thumb"):
                thumb = _file_url(self.s, str(batchlib.media_dir(self.s) / item["thumb"]))
        elif files:
            thumb = _file_url(self.s, files[0])
        return {**ref, "thumb": thumb, "missing": not files}

    def campaign(self, cid: str) -> dict:
        c = camp.load(self.s, cid)
        video = c.get("output") == "video"
        jobs: dict[str, tuple[str, str | None]] = {}
        errors: dict[str, str] = {}
        started: dict[str, float] = {}
        now = time.time()
        expect = self.CAMP_IMAGE_SECONDS
        if video:
            store = Store(self.s.db_path)
            try:
                jobs = store.status_map(camp.batch_name(cid))
                errors = {r.job_id: r.error or "" for r in store.rows(camp.batch_name(cid), FAILED)}
                started = {r.job_id: r.submitted_at for r in store.rows(camp.batch_name(cid), "running") if r.submitted_at}
                expect = store.render_seconds() or self.CAMP_VIDEO_SECONDS   # measured median of real renders
            finally:
                store.close()
        shots = []
        for sh in c.get("shots") or []:
            view = dict(sh)
            if video and sh["key"] in jobs:
                status, output = jobs[sh["key"]]
                view["status"] = {"pending": "queued", "running": "working"}.get(status, status)
                view["url"] = _file_url(self.s, output) if output and status == "done" else None
                view["error"] = vi_reason(errors[sh["key"]]) if sh["key"] in errors else None
            else:
                view["url"] = None if video else self._camp_url(c, sh)
                view["error"] = vi_reason(sh["error"]) if sh.get("error") else None
            begun = started.get(sh["key"]) if video else sh.get("started")
            if view.get("status") == "working" and begun:
                view["elapsed"] = round(max(0.0, now - begun), 1)   # the page turns it into a progress bar
            shots.append(view)
        drawing = self.chores.get(f"campimg-{cid}")
        final = adstory.final_path(camp.folder(self.s, cid))
        if final.is_file():
            c["final_url"] = _file_url(self.s, str(final)) + f"?v={int(final.stat().st_mtime)}"
        c["kinds"] = [{"key": k, "label": v[0]} for k, v in adstory.PRODUCT_KINDS.items()]
        c["product_kind_auto"] = adstory.kind_of(c)
        c["expect"] = round(expect)
        c["slots"] = self.capacity()
        return {**c, "refs": [self._ref_view(r) for r in c.get("refs") or []], "shots": shots,
                "running": self.running(camp.batch_name(cid)) or bool(drawing and drawing.is_alive())}

    def add_campaign(self, body: dict) -> dict:
        brief = camp.clean_brief(body, self.s, self.lib)
        c = camp.new_campaign(self.s, brief, str(body.get("title") or ""))
        self._plan_campaign(c["id"])
        return self.campaign(c["id"])

    def _plan_campaign(self, cid: str) -> None:
        camp.update(self.s, cid, plan_status="working", plan_error=None)

        def run() -> None:
            c = camp.load(self.s, cid)
            try:
                shots, note = camp.plan(self.s, self.lib, self.slow, c), None
            except Exception as exc:  # writer down or unusable answer: still give a starting plan
                shots = camp.fallback_plan(c)
                note = f"AI chưa lên được kịch bản ({vi_reason(str(exc))}), đã tạo bản gợi ý cơ bản."
            ad = {k: c[k] for k in ("continuity", "hook_text", "cta_text") if k in c}   # set by camp.parse_plan
            camp.update(self.s, cid, shots=shots, plan_status="done", plan_error=note, **ad)
        self._chore(f"camplan-{cid}", run)

    def _campaign_assemble(self, cid: str, store: Store, say: Callable[[str], None]) -> None:
        """A long video ad: once no clip is waiting, join the finished ones in beat order into quang-cao.mp4."""
        try:
            c = camp.load(self.s, cid)
        except LookupError:
            return
        batch = camp.batch_name(cid)
        if not c.get("beats") or store.counts(batch)["pending"]:
            return
        done = {job: Path(out) for job, (status, out) in store.status_map(batch).items() if status == "done" and out}
        clips = [(sh, done[sh["key"]]) for sh in c.get("shots") or [] if sh["key"] in done and done[sh["key"]].is_file()]
        if not clips:
            return
        camp.update(self.s, cid, final_status="Đang ghép quảng cáo", final_error=None)
        try:
            adstory.assemble(c, clips, camp.folder(self.s, cid))
            missing = len(c.get("shots") or []) - len(clips)
            camp.update(self.s, cid, final_status="", final_error=f"Thiếu {missing} cảnh lỗi, bấm Dựng lại cảnh đó rồi "
                        "ghép lại" if missing else None)
            say(f"✓ Đã ghép quảng cáo {len(clips)} cảnh")
        except Exception as exc:  # shown on the campaign with a retry button
            camp.update(self.s, cid, final_status="", final_error=str(exc)[:300])
            say(f"✗ Ghép quảng cáo lỗi: {exc}")

    def campaign_action(self, cid: str, verb: str, body: dict) -> dict:
        c = camp.load(self.s, cid)
        if verb == "delete":
            self.stop(camp.batch_name(cid))
            camp.delete(self.s, cid)
            return {"ok": True}
        if verb == "plan":                       # brief edited -> new shot list
            brief = camp.clean_brief({**c, **body}, self.s, self.lib)
            camp.update(self.s, cid, **brief, title=str(body.get("title") or c["title"])[:80])
            self._plan_campaign(cid)
            return self.campaign(cid)
        if verb == "save":
            c = camp.update(self.s, cid, shots=camp.clean_shots(c, body.get("shots")))
            if camp.retitle(self.s, c):          # edited headlines are printed again, no new picture
                camp.save(self.s, c)
            return self.campaign(cid)
        if verb == "render":
            if "shots" in body:
                c = camp.update(self.s, cid, shots=camp.clean_shots(c, body.get("shots")))
            keys = [str(k) for k in body.get("keys") or []] or None
            if c.get("output") == "video":
                batch = camp.batch_name(cid)
                specs = camp.video_specs(self.s, self.lib, c, keys)
                cast = [r["id"] for r in c.get("refs") or [] if r["role"] == "character" and r["source"] == "char"]
                if cast:   # faceqc checks every clip against these faces and re-renders a drifted one
                    likeness.save_cast(batch_dir(self.s, batch), {sp.job_id: cast for sp in specs})
                store = Store(self.s.db_path)
                try:
                    store.sync(batch, specs)
                    if keys:                       # "Làm lại" on finished clips: render again
                        for spec in specs:
                            store.redo(batch, spec)
                    store.reset_failed(batch)
                finally:
                    store.close()
                self.start(batch, JOBS_DIR)
            else:
                self._render_images(cid, keys)
            return self.campaign(cid)
        if verb == "assemble":                   # join again (after redoing a clip, or a failed join)
            def run() -> None:
                store = Store(self.s.db_path)
                try:
                    self._campaign_assemble(cid, store, lambda _m: None)
                finally:
                    store.close()
            self._chore(f"campjoin-{cid}", run)
            return self.campaign(cid)
        raise LookupError(verb)

    def _render_images(self, cid: str, keys: list[str] | None) -> None:
        key = f"campimg-{cid}"
        if (t := self.chores.get(key)) and t.is_alive():
            raise FactoryError("Đang tạo ảnh cho chiến dịch này, chờ xong rồi bấm tiếp")
        c = camp.load(self.s, cid)
        todo = [sh["key"] for sh in c.get("shots") or []
                if (sh["key"] in keys if keys else not sh.get("file"))]
        if not todo:
            raise FactoryError("Mọi ảnh đã xong. Bấm Làm lại trên ảnh muốn đổi.")
        for k in todo:
            camp.update_shot(self.s, cid, k, status="queued", error=None)

        def one(k: str) -> None:
            def draw() -> None:
                c = camp.load(self.s, cid)
                shot = next((sh for sh in c.get("shots") or [] if sh["key"] == k), None)
                if shot is None:
                    return
                camp.update_shot(self.s, cid, k, status="working", started=time.time())
                try:
                    name = camp.render_image(self.s, self.lib, self.client, c, shot)
                except Exception as exc:  # stored on the shot, shown with a retry button
                    camp.update_shot(self.s, cid, k, status="failed", error=str(exc)[:300])
                    return
                camp.update_shot(self.s, cid, k, status="done", file=name, error=None)
                old = shot.get("file")
                if old and old != name:
                    (camp.folder(self.s, cid) / old).unlink(missing_ok=True)
            self._lane(draw)()

        def run() -> None:  # every healthy account draws at once
            with ThreadPoolExecutor(max_workers=max(1, min(len(todo), self.capacity()))) as pool:
                list(pool.map(one, todo))
        self.chores[key] = threading.Thread(target=run, name=key, daemon=True)
        self.chores[key].start()

    def action(self, name: str, verb: str) -> dict:
        refs_dir = batch_dir(self.s, QUICK) / "refs" if name == QUICK else JOBS_DIR
        if verb == "stop":
            self.stop(name)
        elif verb in ("start", "retry"):
            if verb == "retry":
                store = Store(self.s.db_path)
                try:
                    store.reset_failed(name)
                finally:
                    store.close()
            self.start(name, refs_dir)
        elif verb == "join":
            store = Store(self.s.db_path)
            try:
                made = join_groups(self.s, store, name)
            finally:
                store.close()
            if name.startswith("phim-"):
                self._produce(name, lambda _m: None)
            return {"made": len(made)}
        else:
            raise LookupError(verb)
        return {"ok": True}

    def redo_job(self, name: str, body: dict) -> dict:
        """Dựng lại one finished or failed clip of a quick / batch / remake batch (films have
        their own takes). The face check starts over for it."""
        job = str(body.get("job") or "")
        if name.startswith("phim-"):
            raise FactoryError("Cảnh phim dựng lại trong mục Phim")
        store = Store(self.s.db_path)
        try:
            row = next((r for r in store.rows(name) if r.job_id == job), None)
            if row is None:
                raise LookupError(job)
            if row.status == "running":
                raise FactoryError("Clip này đang dựng")
            if row.output:
                likeness.reset_clip(Path(row.output))
            store.redo(name, row.spec)
        finally:
            store.close()
        self.start(name, self.refs_dir_for(name))
        return {"ok": True}

    def _no_video(self) -> set[str]:
        """Accounts Meta refuses video for where they connect from (cached 30 s; empty on an old muse2api)."""
        stamp, cached = getattr(self, "_novideo", (0.0, set()))
        if time.time() - stamp > 30:
            try:
                cached = self.status.no_video()
            except ApiError:
                cached = set()
            self._novideo = (time.time(), cached)
        return cached

    def accounts(self) -> dict:
        data = self.client.accounts()
        out = []
        parked = self.guard.parked()
        blocked = self._no_video()
        for a in data.get("accounts") or []:
            quota = a.get("quota") or {}
            out.append({
                "id": a.get("id"), "label": a.get("label") or a.get("email") or a.get("id"),
                "enabled": a.get("enabled", True), "ok": a.get("ok"),
                "note": a.get("note") or "", "expires_at": a.get("expires_at"),
                "essential_ok": a.get("essential_ok", False),
                "plan": _vi_plan(quota.get("plan")), "used": quota.get("weekly_used_pct"),
                "reset": _vi_date(quota.get("weekly_reset")),
                "health": (NO_VIDEO_HEALTH if a.get("id") in blocked else
                           _parked_health(parked[a["id"]], str(a.get("note") or "")) if a.get("id") in parked and not a.get("enabled", True)
                           else account_health(a)),
                "proxy": str((a.get("proxy") or {}).get("server") or ""), "no_video": a.get("id") in blocked,
            })
        # every healthy account renders at once; shown so people can see the parallel speed-up
        speed = {"running": self.slots.used, "capacity": self.capacity(),
                 "per_account": max(1, self.s.jobs_per_account)}
        return {"accounts": out, "speed": speed}

    def add_account(self, body: dict) -> dict:
        cookie = str(body.get("cookie") or "").strip()
        if not cookie:
            raise FactoryError("Dán cookie muse.ai vào ô trước")
        res = self.client.add_account(cookie, str(body.get("label") or "").strip())
        if res.get("essential_missing"):
            raise FactoryError("Cookie thiếu hatch_sess. Đăng nhập muse.ai xong rồi lấy lại.")
        return {"added": res.get("count", 0)}

    MAX_LOGINS = 6   # login windows open at once

    def start_login(self, body: dict) -> dict:
        """Open one clean browser window per pasted email (or one blank window); each saves its account by itself.
        body: {emails: "a@x.com | nhãn
...", account: id to log back in}. Passwords in the paste are ignored."""
        account = str(body.get("account") or "").strip()
        wanted = loginlib.parse_emails(str(body.get("emails") or "")) or [("", str(body.get("label") or "").strip())]
        with self.lock:
            self.logins = {k: v for k, v in self.logins.items()
                           if v.is_alive() or time.time() - v.started < 900}
            busy = sum(1 for v in self.logins.values() if v.is_alive())
            if busy + len(wanted) > self.MAX_LOGINS:
                raise FactoryError(f"Đang mở {busy} cửa sổ đăng nhập. Tối đa {self.MAX_LOGINS} cùng lúc, đợi xong bớt rồi thêm.")
            work = self.s.output_dir / "dang-nhap"
            for email, label in wanted:
                lid = secrets.token_hex(4)
                job = loginlib.Login(lid, work, self._login_saver(account), email=email, label=label)
                self.logins[lid] = job
                job.start()
                time.sleep(0.3)   # windows open one after another, not on top of each other
        return self.logins_view()

    def _login_saver(self, account: str) -> Callable[[dict[str, str], dict[str, int], str], str]:
        def save(cookies: dict[str, str], expires: dict[str, int], label: str) -> str:
            known = {a.get("label") or "": a.get("id") for a in (self.client.accounts().get("accounts") or [])}
            target = account or (known.get(label) if label else "")
            if target:
                self.client.update_cookies(target, cookies, expires)
                done = f"Đã đăng nhập lại tài khoản {label or target}."
            else:
                res = self.client.import_cookies(cookies, expires, label)
                done = f"Đã thêm tài khoản {label or (res.get('added') or [{}])[0].get('label', '')}."
            self._capacity = (0.0, self._capacity[1])   # more slots on the next tick
            self._alerts = (0.0, [])
            return done
        return save

    def logins_view(self) -> dict:
        jobs = sorted(self.logins.values(), key=lambda j: j.started)
        return {"logins": [j.view() for j in jobs], "browser": bool(loginlib.find_browser())}

    def delete_account(self, account_id: str) -> dict:
        if not re.fullmatch(r"[0-9A-Za-z_-]{1,64}", account_id):
            raise FactoryError("Tài khoản không hợp lệ")
        try:
            self.client.delete_account(account_id)
        except ApiError as exc:
            if exc.status == 404:
                raise FactoryError("Tài khoản này không còn nữa") from None
            raise
        self._capacity = (0.0, self._capacity[1])     # recount slots on the next tick
        self._alerts = (0.0, [])
        return {"deleted": account_id}

    def account_alerts(self) -> list[dict]:
        """Accounts that are broken or out of quota, for the banner (cached 30 s: polled often)."""
        stamp, cached = getattr(self, "_alerts", (0.0, []))
        if time.time() - stamp < 30:
            return cached
        try:
            data = self.client.accounts()
        except ApiError:
            return cached
        alerts = []
        parked = self.guard.parked()
        blocked = self._no_video()
        for a in data.get("accounts") or []:
            health = (NO_VIDEO_HEALTH if a.get("id") in blocked else
                      _parked_health(parked[a["id"]], str(a.get("note") or "")) if a.get("id") in parked and not a.get("enabled", True)
                      else account_health(a))
            if health["state"] in ("broken", "limit"):
                alerts.append({"id": a.get("id"), "label": a.get("label") or a.get("id"), "state": health["state"],
                               "status": health["label"], "reason": health["reason"]})
        self._alerts = (time.time(), alerts)
        return alerts

    def set_proxy(self, account_id: str, body: dict) -> dict:
        """Test the proxy first (internet + Muse session through it), then save it and give the account video jobs
        again; an empty server removes the proxy."""
        if not re.fullmatch(r"[0-9A-Za-z_-]{1,64}", account_id):
            raise FactoryError("Tài khoản không hợp lệ")
        server = str(body.get("server") or "").strip()
        if server and not re.match(r"^(https?|socks5h?)://\S+$", server, re.I):
            raise FactoryError("Proxy phải có dạng http://máy:cổng hoặc socks5://tên:mật-khẩu@máy:cổng")
        if not server:
            self.slow.set_proxy(account_id, None)
            message = "Đã gỡ proxy, tài khoản đi mạng trực tiếp."
        else:
            try:
                res = self.slow.test_proxy(account_id, server)
            except ApiError as exc:
                raise FactoryError(f"Proxy không dùng được: {_vi_error(str(exc))}") from None
            if not res.get("proxy_reachable"):
                raise FactoryError("Không ra được Internet qua proxy này. Kiểm tra địa chỉ, cổng, tên và mật khẩu.")
            if res.get("session_ok") is False:
                raise FactoryError(f"Proxy chạy (IP {res.get('exit_ip')}) nhưng Muse không nhận phiên đăng nhập qua nó.")
            self.slow.set_proxy(account_id, server)
            message = f"Đã gắn proxy. IP ra ngoài: {res.get('exit_ip')}. Studio thử tạo video lại bằng tài khoản này."
        try:
            self.slow.video_ok(account_id)        # a new route: let the next video job find out
        except ApiError:
            pass
        if account_id in self.guard.parked():     # parked for the region: try it now
            self.client.set_account_enabled(account_id, True)
        self._novideo = (0.0, set())
        self._capacity = (0.0, self._capacity[1])
        self._alerts = (0.0, [])
        return {"ok": True, "message": message}

    def test_account(self, account_id: str) -> dict:
        res = self.slow.test_account(account_id)
        return {"ok": bool(res.get("ok")),
                "message": "Hoạt động tốt" if res.get("ok") else _vi_error(str(res.get("message")))}


    # ---- film studio -----------------------------------------------------------
    def _produce(self, batch: str, say: Callable[[str], None]) -> None:
        film = self.lib.film(batch.removeprefix("phim-"))
        store = Store(self.s.db_path)
        try:
            rows = {r.job_id: r for r in store.rows(batch)}
        finally:
            store.close()
        try:
            produce_film(self.lib, film, rows, batch_dir(self.s, batch) / "final", say)
        except Exception as exc:  # shown on the film with a "Thử lại" button
            self.lib.update_film(film["id"], produce_error=_show_error(str(exc))[:300])
            say(f"✗ Xuất video lỗi: {exc}")
            raise
        if film.get("produce_error"):
            self.lib.update_film(film["id"], produce_error=None)

    def _media_url(self, path: Path | None) -> str | None:
        return _file_url(self.s, str(path)) if path and path.is_file() else None

    # characters
    def _char_view(self, c: dict) -> dict:
        folder = self.lib.char_dir(c["id"])
        labels = {k: label for k, label, _ in ANGLES}

        def url(name: str | None) -> str | None:
            """File URL with its mtime: a redrawn angle keeps its name, the browser must not show the old one."""
            u = self._media_url(folder / name) if name else None
            return f"{u}?v={int((folder / name).stat().st_mtime)}" if u and name else u
        analysis = c.get("analysis") or {}
        crops = [x for x in analysis.get("crops") or [] if (folder / x["file"]).is_file()] if analysis.get("human") else []
        kind = kinds.of(c)
        # angles drawn before the kind existed (or for another kind) used the wrong prompt
        stale = bool(c.get("angles")) and (c.get("angles_kind") or kinds.HUMAN) != kind
        return {**c, "kind": kind, "angles_stale": stale, "photo_urls": [url(n) for n in c.get("photos") or []],
                "images": [{"name": a["file"], "label": labels.get(a["view"], a["view"]), "url": url(a["file"]),
                            "angle": True, "score": a.get("score"), "view": a["view"],
                            "drift": a.get("score") is not None and a["score"] < LOOSE} for a in c.get("angles") or []]
                + [{"name": x["file"], "label": "Mặt (cắt)" if x["kind"] == "face" else "Ngang vai (cắt)",
                    "url": url(x["file"]), "crop": True} for x in crops]
                + [{"name": n, "label": "Ảnh gốc", "url": url(n), "angle": False} for n in c.get("photos") or []],
                "face": {"status": analysis.get("status") or "", "human": bool(analysis.get("human")),
                         "warnings": analysis.get("warnings") or [], "picked": bool(analysis.get("picked")),
                         "candidates": [{**x, "url": url(x["file"])} for x in analysis.get("candidates") or []
                                        if (folder / x["file"]).is_file()]},
                "sheet_url": url(c.get("sheet")) or (url(c["photos"][0]) if c.get("photos") else None),
                "sheet_error": _show_error(c.get("sheet_error")),
                "voice_url": url(c.get("voice")), "busy": c.get("sheet_status") == "working"}

    def characters(self) -> dict:
        return {"characters": [self._char_view(c) for c in self.lib.characters()],
                "angles": [{"key": k, "label": label} for k, label, _ in ANGLES],
                "kinds": [{"key": k, "label": kinds.LABELS[k]} for k in kinds.KINDS]}

    def add_character(self, body: dict) -> dict:
        if body.get("consent") is not True:
            raise FactoryError("Hãy xác nhận bạn có quyền dùng gương mặt này")
        photos = [_decode_image(u) for u in (body.get("photos") or [])[:8]]
        char = new_character(self.lib, str(body.get("name") or ""), str(body.get("description") or ""),
                             photos, str(body.get("voice_desc") or ""), str(body.get("kind") or ""))
        if body.get("voice"):
            set_voice(self.lib, char["id"], *_decode_audio(body["voice"]))
        if body.get("angles", True):
            self.make_angles(char["id"])          # analyses the face first, in the background
        else:
            self._analyze(char["id"])
        return self._char_view(self.lib.character(char["id"]))

    def _stills_film(self, fid: str, batch: str) -> None:
        """Phim từ ảnh switched on: draw a keyframe for every scene that has neither a finished
        clip nor a picture (image quota only), then assemble the episodes (stills.py)."""
        film = self.lib.film(fid)
        store = Store(self.s.db_path)
        try:
            rows = {r.job_id: r for r in store.rows(batch)}
        finally:
            store.close()
        need = [s["id"] for e, ep in enumerate(film.get("episodes") or [], start=1) for s in ep.get("scenes") or []
                if not chosen_clip(rows, e, s) and not keyframe_path(self.lib, film, s)]

        def produce() -> None:
            self._chore(f"produce-{fid}", lambda: self._produce(batch, self._say(batch)))
        if not need:
            produce()
            return
        self.lib.update_film(fid, keyframe_status="Đang vẽ phân cảnh")
        self._chore(f"keyframes-{fid}", lambda: make_keyframes(self.lib, self.slow, fid, need, score=self._keyframe_score),
                    waiting=lambda msg: self.lib.update_film(fid, keyframe_status=f"Đang chờ: {msg}"), done=produce)

    def _keyframe_score(self, film: dict, scene: dict, image: Path) -> float | None:
        return likeness.image_people_score(self.lib, self.faceqc, film, scene, image)

    def _analyze(self, cid: str, chosen: tuple[int, int] | None = None) -> dict:
        """Face analysis + crops (seconds, local faceqc, no Muse call)."""
        return analyze_character(self.lib, self.faceqc, cid, chosen)

    def make_angles(self, cid: str, views: list[str] | None = None) -> dict:
        self.lib.character(cid)
        self.lib.update_character(cid, sheet_status="working", sheet_error=None)

        def run() -> None:
            if not (self.lib.character(cid).get("analysis") or {}).get("status") == "done":
                self._analyze(cid)
            make_angles(self.lib, self.slow, cid, views, qc=self.faceqc)
        self._chore(f"angles-{cid}", run,
                    waiting=lambda msg: self.lib.update_character(cid, sheet_status="working", sheet_error=None,
                                                                  sheet_progress=msg))
        return {"ok": True}

    def character_action(self, cid: str, verb: str, body: dict) -> dict:
        self.lib.character(cid)
        if verb == "angles":
            views = [v for v in body.get("views") or [] if isinstance(v, str)] or None
            return self.make_angles(cid, views)
        if verb == "save":
            changes = {k: str(body[k]).strip()[:limit] for k, limit in
                       (("name", 40), ("description", 400), ("voice_desc", 200)) if body.get(k) is not None}
            if changes.get("name") == "":
                raise FactoryError("Nhân vật cần có tên")
            if kinds.normalize(body.get("kind")):
                changes["kind"] = kinds.normalize(body.get("kind"))
            if isinstance(body.get("face_consent"), bool):   # the user may swap the real face into videos
                changes["face_consent"] = body["face_consent"]
            self.lib.update_character(cid, **changes)
        elif verb == "photos":
            add_photos(self.lib, cid, [_decode_image(u) for u in (body.get("photos") or [])[:8]])
            self._analyze(cid)
        elif verb == "image-delete":
            name = str(body.get("name") or "")
            delete_image(self.lib, cid, name)
            if name.startswith("photo"):
                self._analyze(cid)
        elif verb == "analyze":   # optional {"photo": i, "face": k}: the user says which face is the character
            chosen = (int(body["photo"]), int(body["face"])) if "photo" in body and "face" in body else None
            self._analyze(cid, chosen)
        elif verb == "voice":
            if body.get("clear"):
                clear_voice(self.lib, cid)
            else:
                set_voice(self.lib, cid, *_decode_audio(body.get("voice") or ""))
        elif verb == "delete":
            used = [f["title"] for f in self.lib.films() if cid in f.get("cast", [])]
            if used:
                raise FactoryError(f"Nhân vật đang có trong phim: {', '.join(used)}")
            shutil.rmtree(self.lib.char_dir(cid), ignore_errors=True)
            return {"ok": True}
        else:
            raise LookupError(verb)
        return self._char_view(self.lib.character(cid))

    # films
    def _migrate(self, film: dict) -> dict:
        """Films rendered before scene ids were stable used `tNN-cMM` job ids: move those
        clips onto the new ids (no re-render) and rebuild the episodes with the new joiner."""
        film = ensure_scene_ids(self.lib, film)
        batch = Library.batch_name(film["id"])
        store = Store(self.s.db_path)
        moved = 0
        try:
            old_rows = {r.job_id for r in store.rows(batch) if re.fullmatch(r"t\d{2}-c\d{2}", r.job_id)}
            if old_rows:
                specs = {s.job_id: s for s in scene_specs(self.lib, film, self.samples)}
                for e, ep in enumerate(film.get("episodes") or [], 1):
                    for s, scene in enumerate(ep["scenes"], 1):
                        old = f"t{e:02d}-c{s:02d}"
                        new = specs.get(base_job(e, scene))
                        if old in old_rows and new and store.rename(batch, old, new):
                            moved += 1
        finally:
            store.close()
        if moved:
            batch_final = batch_dir(self.s, batch) / "final"
            for stale in batch_final.glob("tap*.mp4"):
                if not (batch_final / f".{stale.stem}.recipe").exists():
                    stale.unlink(missing_ok=True)  # old hard-cut 30 fps join; rebuilt below
            self._chore(f"produce-{film['id']}", lambda: self._produce(batch, self._say(batch)))
        return film

    def _film_view(self, film: dict, detail: bool = False) -> dict:
        film = self._migrate(film) if detail else ensure_scene_ids(self.lib, film)
        batch = Library.batch_name(film["id"])
        store = Store(self.s.db_path)
        try:
            rows = {r.job_id: r for r in store.rows(batch)}
            hashes = store.hashes(batch) if detail else {}
        finally:
            store.close()
        bases = [base_job(e, s) for e, ep in enumerate(film.get("episodes") or [], 1) for s in ep["scenes"]]
        counts = {"pending": 0, "running": 0, "done": 0, "failed": 0}
        for job in bases:
            if job in rows:
                counts[rows[job].status] += 1
        final_dir = batch_dir(self.s, batch) / "final"
        finals = {p.stem: _file_url(self.s, str(p)) for p in sorted(final_dir.glob("tap*.mp4"))}
        srts = {p.stem: _file_url(self.s, str(p)) for p in sorted(final_dir.glob("tap*.srt"))}
        cover = next((rows[j].output for j in bases if j in rows and rows[j].status == "done" and rows[j].output), None)
        post = {**POST_DEFAULTS, **(film.get("post") or {})}
        view = {**film, "batch": batch, "counts": counts, "total_scenes": len(bases),
                "rendered": any(j in rows for j in bases), "running": self.running(batch),
                "finals": finals, "srts": srts, "full": self._media_url(final_dir / f"{FULL_FILM}.mp4"),
                "cover": _file_url(self.s, cover) if cover else None, "still": self._film_still(film), "post": post,
                "takes_per_scene": int(film.get("takes_per_scene") or 1),
                "music_url": self._media_url(self.lib.film_dir(film["id"]) / post["music"]) if post.get("music") else None,
                "genre_label": GENRES.get(film.get("genre") or "", ("",))[0],
                "busy": self._busy(film["id"]), "plan": film_plan(film),
                "script_error": _show_error(film.get("script_error")),
                "identity_view": self._identity_view(film),
                "product_urls": [self._media_url(self.lib.film_dir(film["id"]) / "product" / n)
                                 for n in (film.get("ad") or {}).get("product_images") or []],
                "script_warnings": film.get("script_warnings") or []}
        if detail:
            view["publish"] = self._publish_view(film, batch)
            try:
                specs = {s.job_id: s.spec_hash() for s in scene_specs(self.lib, film, self.samples)}
            except (FactoryError, LookupError):
                specs = {}
            view["scene_state"] = {
                job: {"status": r.status, "error": r.error, "url": _file_url(self.s, r.output) if r.output else None,
                      "stale": r.status == "done" and job in specs and hashes.get(job) != specs[job],
                      **({"score": scoring.take_report(Path(r.output))}
                         if r.status == "done" and r.output and Path(r.output).is_file() else {})}
                for job, r in rows.items()}
            view["auto_pick"] = {   # scenes with several takes and no manual pick: the take used
                s["id"]: Path(c).stem for e_no, ep in enumerate(film.get("episodes") or [], start=1)
                for s in ep["scenes"] if s.get("takes") and not s.get("pick")
                and (c := chosen_clip(rows, e_no, s)) is not None}
            kdir = self.lib.film_dir(film["id"]) / "keyframes"
            view["keyframes"] = {s["id"]: self._media_url(kdir / s["keyframe"])
                                 for ep in film.get("episodes") or [] for s in ep["scenes"] if s.get("keyframe")}
            view["cast_info"] = [self._char_view(self.lib.character(c)) for c in film["cast"]
                                 if self.lib.char_dir(c).exists()]
            view["log"] = list(self.logs.get(batch, []))[-30:]
        return view

    def _film_still(self, film: dict) -> str | None:
        """A picture for the film card when no clip is rendered yet: the first opening frame drawn,
        else the lead character's front portrait (or the first photo)."""
        kdir = self.lib.film_dir(film["id"]) / "keyframes"
        for ep in film.get("episodes") or []:
            for s in ep["scenes"]:
                if s.get("keyframe") and (url := self._media_url(kdir / s["keyframe"])):
                    return url
        for cid in film.get("cast") or []:
            folder = self.lib.char_dir(cid)
            pick = next(folder.glob("goc-chinh-dien.*"), None) or next(folder.glob("vai-1.*"), None) \
                or next(folder.glob("photo1.*"), None)
            if pick and (url := self._media_url(pick)):
                return url
        return None

    def _resync(self, fid: str) -> None:
        """New identity images change the prompts: give not-yet-rendered scenes the new ones
        (finished scenes stay, marked "Đã sửa"), and keep an active render going."""
        batch = Library.batch_name(fid)
        store = Store(self.s.db_path)
        try:
            if not store.rows(batch):
                return  # never rendered: the next "Dựng phim" picks the new prompts up anyway
            specs = scene_specs(self.lib, self.lib.film(fid), self.samples)
            store.sync(batch, specs, keep_done=True)
            pending = store.counts(batch)["pending"]
        finally:
            store.close()
        if pending and (self.running(batch) or batch not in self.paused()):
            self.start(batch, self.s.output_dir)

    def redo_stale(self, fid: str, lock: bool = True) -> dict:
        batch = Library.batch_name(fid)
        self._lock_voices(fid, {j: Path(o) for j, (st, o) in self._statuses(batch).items() if st == "done" and o})
        film = self._migrate(ensure_scene_ids(self.lib, self.lib.film(fid)))
        specs = {s.job_id: s for s in scene_specs(self.lib, film, self.samples)}
        store = Store(self.s.db_path)
        try:
            hashes = store.hashes(batch)
            done = [r.job_id for r in store.rows(batch, "done")]
            stale = [j for j in done if j in specs and hashes.get(j) != specs[j].spec_hash()]
            todo = keyframe_todo(self.lib, film, set(done) - set(stale)) if lock and stale else []
            if todo and not self._busy(f"keyframes-{fid}"):   # redone shots get their face-lock stills first
                self.lib.update_film(fid, keyframe_status=f"{FACE_LOCK} 0/{len(todo)}")
                self._chore(f"keyframes-{fid}", lambda: self._face_lock(fid, todo),
                            done=lambda: self.redo_stale(fid, lock=False))
                return {"redo": len(stale), "keyframes": len(todo)}
            for job in stale:
                store.redo(batch, specs[job])
        finally:
            store.close()
        if stale:
            self.start(batch, self.s.output_dir)
        return {"redo": len(stale)}

    def _identity_view(self, film: dict) -> dict:
        """Identity bible with image URLs and how many scenes use each entry."""
        ident = film.get("identity") or identity.empty()
        scenes = [s for e in film.get("episodes") or [] for s in e["scenes"]]
        folder = self.lib.film_dir(film["id"]) / "identity"
        chars = []
        for c in ident["characters"]:
            member = self.lib.character(c["cid"]) if c.get("cid") and self.lib.char_dir(c["cid"]).exists() else None
            url = (self._char_view(member)["sheet_url"] if member else
                   self._media_url(folder / c["portrait"]) if c.get("portrait") else None)
            chars.append({**c, "subject": kinds.of(c, member), "image_url": url, "member": member["name"] if member else None,
                          "scenes": sum(1 for s in scenes if c in identity.scene_people(ident, s))})
        locs = [{**loc, "image_url": self._media_url(folder / loc["image"]) if loc.get("image") else None,
                 "scenes": sum(1 for s in scenes if identity.scene_location(ident, s) is loc)}
                for loc in ident["locations"]]
        missing = [c["name"] for c in chars if not c["image_url"] and c["scenes"]] + \
                  [loc["name"] for loc in locs if not loc["image_url"] and loc["scenes"]]
        return {"characters": chars, "locations": locs, "missing": missing,
                "status": film.get("identity_status") or "",
                "untagged": sum(1 for s in scenes if not identity.scene_location(ident, s))}

    def _busy(self, fid: str) -> bool:
        return any((t := self.chores.get(f"{k}-{fid}")) and t.is_alive()
                   for k in ("script", "keyframes", "produce", "identity", "publish"))

    def films(self) -> dict:
        return {"films": [self._film_view(f) for f in self.lib.films()],
                "genres": [{"key": k, "label": v[0]} for k, v in GENRES.items()],
                "limits": {"max_episodes": MAX_EPISODES, "max_scenes": MAX_SCENES, "scene_seconds": SCENE_SECONDS,
                           "free_renders_per_week": FREE_RENDERS_PER_WEEK, "mb_per_scene": MB_PER_SCENE,
                           "accounts": self._accounts_count()}}

    def _accounts_count(self) -> int:
        try:
            return int(self.client.ready().get("accounts") or 0)
        except ApiError:
            return 0

    def film(self, fid: str) -> dict:
        return self._film_view(self.lib.film(fid), detail=True)

    def _novel_text(self, body: dict) -> str:
        """The novel of a "Chuyển thể tiểu thuyết" request (pasted text or an uploaded file), or ""."""
        if not (body.get("novel_text") or body.get("novel_file")):
            return ""
        if not body.get("rights"):
            raise FactoryError("Hãy xác nhận bạn có quyền chuyển thể truyện này (tác giả của bạn, đã được cho phép, "
                               "hoặc truyện đã hết bản quyền).")
        file = body.get("novel_file") or {}
        if file:
            m = re.match(r"^data:[^;,]*;base64,(.+)$", str(file.get("data") or ""), re.S)
            if not m:
                raise FactoryError("File truyện không đọc được")
            return novel.read_book(str(file.get("name") or "truyen.txt"), base64.b64decode(m.group(1)))
        return str(body.get("novel_text") or "").strip()[:novel.MAX_CHARS]

    def novel_preview(self, body: dict) -> dict:
        """How a novel will be split before anything is written (no Muse call)."""
        text = self._novel_text({**body, "rights": True})
        chapters = novel.split_chapters(text)
        groups = novel.group_chapters(chapters)
        per = max(0.5, min(5.0, float(body.get("minutes_per_chapter") or 2)))
        scenes = sum(novel.scene_plan(groups, round(per * 6 * len(groups))))
        return {"chars": len(text), "chapters": len(chapters), "episodes": len(groups), "scenes": scenes,
                "minutes": round(scenes * 10 / 60), "titles": [c["title"] for c in chapters[:6]]}

    def _write_novel(self, fid: str) -> None:
        from .writer import _chat
        novel.write_novel(self.lib, self.slow, fid, _chat)   # _script_chore starts auto-render after

    def add_film(self, body: dict) -> dict:
        if body.get("novel_text") or body.get("novel_file"):
            body = {**body, "split": "custom", "episodes": 1, "scenes": 6, "minutes": None}
        film = new_film(self.lib, body)
        if film.get("kind") == "ad":
            photos = [_decode_image(u) for u in (body.get("product_images") or [])[:4]]
            folder = self.lib.film_dir(film["id"]) / "product"
            folder.mkdir(parents=True, exist_ok=True)
            names = []
            for i, (raw, ext) in enumerate(photos, start=1):
                (folder / f"sanpham{i}{ext}").write_bytes(raw)
                names.append(f"sanpham{i}{ext}")
            film["ad"]["product_images"] = names
            self.lib.save_film(film)
            self.write_script(film["id"])
            return {"id": film["id"]}
        book = self._novel_text(body)
        if book:
            novel.start(self.lib, film["id"], book, body.get("minutes_per_chapter") or 2)
            self.lib.update_film(film["id"], script_status="writing", script_step="Đọc truyện")
            self._script_chore(film["id"], lambda: self._write_novel(film["id"]))
            return {"id": film["id"]}
        text = str(body.get("script_text") or "").strip()
        if text:
            self._script_chore(film["id"], lambda: import_script(self.lib, self.slow, film["id"], text))
            self.lib.update_film(film["id"], script_status="writing", script_step="Đọc kịch bản")
        else:
            self.write_script(film["id"])
        return {"id": film["id"]}

    def _write_ad(self, fid: str) -> None:
        from .writer import _chat
        write_ads(self.lib, self.slow, fid, _chat)
        try:  # same face / location in every shot of a variant
            identity.analyze(self.lib, self.slow, fid, _chat)
            identity.draw(self.lib, self.slow, fid, style_text(self.lib.film(fid)))
        except Exception as exc:  # the ad script is fine; the UI offers "Thử lại"
            self.lib.update_film(fid, identity_status=f"Lỗi bộ nhận diện: {_show_error(str(exc))}")

    def write_script(self, fid: str, resume: bool = False) -> dict:
        film = self.lib.film(fid)
        if film.get("kind") == "ad":
            self.lib.update_film(fid, script_status="writing", script_error=None, script_step="Tìm insight và hook")
            self._script_chore(fid, lambda: self._write_ad(fid))
            return {"ok": True}
        if film.get("novel"):   # "Viết tiếp" of an adaptation continues reading the book
            self.lib.update_film(fid, script_status="writing", script_error=None, script_step="Đọc tiếp truyện")
            self._script_chore(fid, lambda: self._write_novel(fid))
            return {"ok": True}
        if resume and not film.get("bible"):
            resume = False  # nothing to continue from: write from the start
        if resume and len(film.get("episodes") or []) >= film["episodes_planned"]:
            raise FactoryError("Kịch bản đã đủ tập rồi")
        self.lib.update_film(fid, script_status="writing", script_error=None,
                             script_step="Viết tiếp" if resume else "Lập dàn ý")
        self._script_chore(fid, lambda: write_script(self.lib, self.slow, fid, resume=resume),
                           lambda: write_script(self.lib, self.slow, fid, resume=True))
        return {"ok": True}

    def _publish_view(self, film: dict, batch: str) -> dict:
        final_dir = batch_dir(self.s, batch) / "final"
        out = {}
        for e_no in range(1, len(film.get("episodes") or []) + 1):
            data = publish.load(final_dir, e_no)
            if data:
                out[f"tap{e_no:02d}"] = {"cover_url": self._media_url(data.get("cover")),
                                         "title": data.get("title", ""), "description": data.get("description", ""),
                                         "hashtags": data.get("hashtags", []), "cta": data.get("cta", "")}
        return out

    def film_action(self, fid: str, verb: str, body: dict) -> dict:
        film = self.lib.film(fid)
        batch = Library.batch_name(fid)
        if verb == "publish":
            try:
                e_no = int(body.get("episode") or 0)
            except (TypeError, ValueError):
                raise FactoryError("Tập không hợp lệ") from None
            final_dir = batch_dir(self.s, batch) / "final"
            if not 0 < e_no <= len(film.get("episodes") or []) or not (final_dir / f"tap{e_no:02d}.mp4").is_file():
                raise FactoryError(f"Tập {e_no} chưa xuất xong")
            self._chore(f"publish-{fid}", lambda: publish.package(self.lib, self.slow, self.lib.film(fid), final_dir, e_no))
            return {"ok": True}
        if verb == "script":
            return self.write_script(fid, resume=bool(body.get("resume")))
        if verb == "import":
            text = str(body.get("text") or "").strip()
            if not text:
                raise FactoryError("Dán kịch bản vào trước")
            self.lib.update_film(fid, script_status="writing", script_step="Đọc kịch bản")
            self._script_chore(fid, lambda: import_script(self.lib, self.slow, fid, text))
            return {"ok": True}
        if verb == "rewrite":
            index, note = int(body.get("episode") or 0), str(body.get("note") or "")
            self._chore(f"script-{fid}", lambda: rewrite_episode(self.lib, self.slow, fid, index, note))
            return {"ok": True}
        if verb == "save":
            episodes = body.get("episodes")
            if not isinstance(episodes, list) or not episodes:
                raise FactoryError("Kịch bản trống")
            save_episodes(self.lib, fid, episodes)
            return {"ok": True}
        if verb == "post":
            post = {**POST_DEFAULTS, **(film.get("post") or {})}
            if body.get("transition") in TRANSITIONS:
                post["transition"] = body["transition"]
            if body.get("subtitles") in ("none", "file", "burn"):
                post["subtitles"] = body["subtitles"]
            if body.get("look") in LOOKS:
                post["look"] = body["look"]
            if body.get("takes_per_scene") in (1, 2, 3):
                self.lib.update_film(fid, takes_per_scene=body["takes_per_scene"])
            for key in ("title_card", "upscale", "cta_card", "stills"):
                if isinstance(body.get(key), bool):
                    post[key] = body[key]
            if body.get("music_db") is not None:
                post["music_db"] = max(-40.0, min(-6.0, float(body["music_db"])))
            if body.get("remove_music") and post.get("music"):
                (self.lib.film_dir(fid) / post["music"]).unlink(missing_ok=True)
                post["music"] = None
            self.lib.update_film(fid, post=post)
            if body.get("stills") is True:
                self._stills_film(fid, batch)
            return {"ok": True}
        if verb == "render":
            return self.render_film(fid)
        if verb == "produce":
            self._chore(f"produce-{fid}", lambda: self._produce(batch, self._say(batch)))
            return {"ok": True}
        if verb == "keyframes":
            ids = [i for i in body.get("scenes") or [] if isinstance(i, str)] or None
            self.lib.update_film(fid, keyframe_status="Đang vẽ phân cảnh")
            self._chore(f"keyframes-{fid}", lambda: make_keyframes(self.lib, self.slow, fid, ids, score=self._keyframe_score),
                        waiting=lambda msg: self.lib.update_film(fid, keyframe_status=f"Đang chờ: {msg}"))
            return {"ok": True}
        if verb == "scene":
            return self.scene_action(fid, body)
        if verb == "redo-stale":
            return self.redo_stale(fid)
        if verb == "identity-analyze":
            self.lib.update_film(fid, identity_status="Đang đọc kịch bản để lập bộ nhận diện")
            self._chore(f"identity-{fid}", lambda: self._identity_job(fid, analyze=True))
            return {"ok": True}
        if verb == "identity-draw":
            only = [n for n in body.get("only") or [] if isinstance(n, str)] or None
            self.lib.update_film(fid, identity_status="Đang vẽ bộ nhận diện")
            self._chore(f"identity-{fid}", lambda: self._identity_job(fid, only=only))
            return {"ok": True}
        if verb == "identity-edit":
            if body.get("cid") is not None:  # cast a real character (with photos) in a role
                cid = str(body["cid"]) or None
                if cid:
                    self.lib.character(cid)
                with self.lib.lock:
                    fresh = self.lib.film(fid)
                    for c in (fresh.get("identity") or {}).get("characters") or []:
                        if c["name"] == body.get("name"):
                            c["cid"] = cid
                    if cid and cid not in fresh["cast"]:
                        fresh["cast"].append(cid)
                    self.lib.save_film(fresh)
                return {"ok": True}
            identity.edit(self.lib, fid, body)
            return {"ok": True}
        raise LookupError(verb)

    def _identity_job(self, fid: str, analyze: bool = False, only: list[str] | None = None) -> None:
        from .writer import _chat
        try:
            if analyze:
                identity.analyze(self.lib, self.slow, fid, _chat)
            identity.draw(self.lib, self.slow, fid, style_text(self.lib.film(fid)), only)
            self._resync(fid)
        except (ApiError, FactoryError) as exc:
            self.lib.update_film(fid, identity_status=f"Lỗi bộ nhận diện: {_show_error(str(exc))}")
            raise

    def _say(self, batch: str) -> Callable[[str], None]:
        log = self.logs.setdefault(batch, deque(maxlen=200))
        return lambda msg: log.append(f"{time.strftime('%H:%M:%S')} {msg}")

    KEYFRAME_WORKERS = 2   # face-lock stills drawn at once before a film renders (status starts with FACE_LOCK)

    def render_film(self, fid: str) -> dict:
        film = self._migrate(self.lib.film(fid))
        if film.get("script_status") == "writing":
            raise FactoryError("Muse đang viết kịch bản, chờ xong rồi dựng")
        if int(film.get("takes_per_scene") or 1) > 1:   # several takes per scene, the best one is used
            ensure_takes(self.lib, fid, film["takes_per_scene"])
            film = self.lib.film(fid)
        batch = Library.batch_name(fid)
        store = Store(self.s.db_path)
        try:
            done = {j for j, (st, _o) in store.status_map(batch).items() if st in ("done", "running")}
        finally:
            store.close()
        self._lock_voices(fid, {j: Path(o) for j, (st, o) in self._statuses(batch).items() if st == "done" and o})
        film = self.lib.film(fid)
        todo = keyframe_todo(self.lib, ensure_scene_ids(self.lib, film), done)
        if todo and not self._busy(f"keyframes-{fid}"):   # khoá mặt: new shots with people start from a checked still
            self.lib.update_film(fid, keyframe_status=f"{FACE_LOCK} 0/{len(todo)}")
            self._chore(f"keyframes-{fid}", lambda: self._face_lock(fid, todo), done=lambda: self._render_now(fid))
            return {"batch": batch, "scenes": 0, "keyframes": len(todo)}
        if film.get("face_lock_todo"):
            self.lib.update_film(fid, face_lock_todo=None)
        return self._render_now(fid)

    def _statuses(self, batch: str) -> dict[str, tuple[str, str | None]]:
        store = Store(self.s.db_path)
        try:
            return store.status_map(batch)
        finally:
            store.close()

    def _busy(self, key: str) -> bool:
        return bool((t := self.chores.get(key)) and t.is_alive())

    def _face_lock(self, fid: str, todo: list[str]) -> None:
        """Draw the missing first frames in parallel; a scene whose still fails renders without one.
        `face_lock_todo` on the film tells recover() to finish this (make_keyframes rewrites the status)."""
        self.lib.update_film(fid, face_lock_todo=todo)
        count = [0]

        def one(sid: str) -> None:
            try:
                # drawn meanwhile ("Vẽ phân cảnh"): keep that still, a render may already use it
                if not find_scene(self.lib.film(fid), sid)[2].get("keyframe"):
                    make_keyframes(self.lib, self.slow, fid, [sid], score=self._keyframe_score)
            except (ApiError, FactoryError, OSError, LookupError, ValueError):
                pass
            with self.lock:
                count[0] += 1
            self.lib.update_film(fid, keyframe_status=f"{FACE_LOCK} {count[0]}/{len(todo)}")
        with ThreadPoolExecutor(self.KEYFRAME_WORKERS) as pool:
            list(pool.map(one, todo))
        self.lib.update_film(fid, keyframe_status="", face_lock_todo=None)

    def _render_now(self, fid: str) -> dict:
        film = self._migrate(self.lib.film(fid))
        specs = scene_specs(self.lib, film, self.samples)
        batch = Library.batch_name(fid)
        store = Store(self.s.db_path)
        try:
            counts = store.sync(batch, specs, keep_done=True)
            store.prune(batch, {s.job_id for s in specs})
        finally:
            store.close()
        self.start(batch, self.s.output_dir)
        return {"batch": batch, "scenes": len(specs), **counts}

    def scene_action(self, fid: str, body: dict) -> dict:
        sid, action = str(body.get("scene") or ""), str(body.get("action") or "")
        film = ensure_scene_ids(self.lib, self.lib.film(fid))
        e, _s, scene = find_scene(film, sid)
        batch = Library.batch_name(fid)
        if action in ("redo", "take"):
            job = add_take(self.lib, fid, sid) if action == "take" else str(body.get("job") or base_job(e + 1, scene))

            def redo() -> None:
                spec = next((s for s in scene_specs(self.lib, self.lib.film(fid), self.samples) if s.job_id == job), None)
                if not spec:
                    raise LookupError(job)
                store = Store(self.s.db_path)
                try:
                    store.redo(batch, spec)
                finally:
                    store.close()
                self.start(batch, self.s.output_dir)
            key = f"keyframes-{fid}-{sid}"   # one chore per scene: several redos each get their still
            if sid in keyframe_todo(self.lib, film, set()) and not self._busy(key):
                self.lib.update_film(fid, keyframe_status=f"{FACE_LOCK} 0/1")
                self._chore(key, lambda: self._face_lock(fid, [sid]), done=redo)
                return {"job": job}
            redo()
            return {"job": job}
        if action == "pick":
            pick_take(self.lib, fid, sid, str(body.get("job") or "") or None)
            self._chore(f"produce-{fid}", lambda: self._produce(batch, self._say(batch)))
            return {"ok": True}
        if action == "drop-take":
            job = str(body.get("job") or "")
            drop_take(self.lib, fid, sid, job)
            store = Store(self.s.db_path)
            try:
                store.prune(batch, {s.job_id for s in scene_specs(self.lib, self.lib.film(fid), self.samples)})
            finally:
                store.close()
            self._chore(f"produce-{fid}", lambda: self._produce(batch, self._say(batch)))
            return {"ok": True}
        if action == "keyframe":
            self._chore(f"keyframes-{fid}", lambda: make_keyframes(self.lib, self.slow, fid, [sid], score=self._keyframe_score))
            return {"ok": True}
        if action == "clear-keyframe":
            clear_keyframe(self.lib, fid, sid)
            return {"ok": True}
        if action == "keyframe-photo":   # open on the character's real photo (keeps the face best)
            photo_keyframe(self.lib, self.faceqc, fid, sid)
            return {"ok": True}
        if action == "voice":
            name = str(body.get("character") or scene.get("speaker") or "")
            cid = next((c for c in film["cast"] if self.lib.char_dir(c).exists()
                        and self.lib.character(c)["name"] == name), None)
            if not cid:
                raise FactoryError("Người nói không phải nhân vật có hồ sơ")
            store = Store(self.s.db_path)
            try:
                rows = {r.job_id: r for r in store.rows(batch)}
            finally:
                store.close()
            clip = chosen_clip(rows, e + 1, scene)
            if not clip:
                raise FactoryError("Cảnh này chưa dựng xong")
            voice_from_clip(self.lib, cid, clip, f"Tập {e + 1}, cảnh có câu \"{scene.get('dialogue', '')[:40]}\"")
            return {"ok": True}
        raise LookupError(action)

    def upload_music(self, fid: str, filename: str, stream, size: int) -> dict:
        self.lib.film(fid)
        ext = Path(filename).suffix.lower()
        if ext not in (".mp3", ".wav", ".m4a", ".aac", ".ogg"):
            raise FactoryError("Nhạc nền phải là MP3, WAV, M4A, AAC hoặc OGG")
        if not 0 < size <= 200 * 1024 * 1024:
            raise FactoryError("Nhạc nền tối đa 200 MB")
        folder = self.lib.film_dir(fid)
        for old in folder.glob("nhac-nen.*"):
            old.unlink(missing_ok=True)
        dest = folder / f"nhac-nen{ext}"
        with dest.open("wb") as fh:
            left = size
            while left > 0 and (chunk := stream.read(min(1 << 20, left))):
                fh.write(chunk)
                left -= len(chunk)
        film = self.lib.film(fid)
        self.lib.update_film(fid, post={**POST_DEFAULTS, **(film.get("post") or {}), "music": dest.name})
        return {"ok": True}

    # ---- sample library -----------------------------------------------------------
    def _sample_view(self, s: dict) -> dict:
        folder = self.samples.sample_dir(s["folder"], s["id"])

        def url(name: str) -> str | None:
            return _file_url(self.s, str(folder / name)) if (folder / name).is_file() else None
        remakes = []
        store = Store(self.s.db_path)
        try:
            for r in s.get("remakes") or []:
                counts = store.counts(r["batch"])
                final = batch_dir(self.s, r["batch"]) / "final" / "ban-moi.mp4"
                remakes.append({**r, "counts": counts, "running": self.running(r["batch"]),
                                "total": sum(counts.values()),
                                "url": _file_url(self.s, str(final)) if final.is_file() else None})
        finally:
            store.close()
        return {**s, "video_url": url(s["file"]), "thumb_url": url("thumb.jpg"),
                "sheet_url": url("sheet.jpg"), "remakes": remakes}

    def sample_folders(self) -> dict:
        out = []
        for f in self.samples.folders():
            samples = [self._sample_view(s) for s in self.samples.samples(f["id"])]
            out.append({**f, "samples": samples, "style": self.samples.style_text(f["id"])})
        return {"folders": out}

    def add_folder(self, body: dict) -> dict:
        return self.samples.new_folder(str(body.get("name") or ""), str(body.get("notes") or ""))

    def save_folder(self, fid: str, body: dict) -> dict:
        name = str(body.get("name") or "").strip()[:60] or None
        notes = body.get("notes")
        return self.samples.update_folder(fid, name=name,
                                          notes=str(notes).strip()[:1500] if notes is not None else None)

    def upload_sample(self, fid: str, filename: str, stream, size: int) -> dict:
        sample = self.samples.add_sample(fid, filename, stream, size)
        self.analyse_sample(fid, sample["id"])
        return sample

    def analyse_sample(self, fid: str, sid: str) -> dict:
        self.samples.update_sample(fid, sid, status="analyzing", error=None)
        self._chore(f"analyse-{sid}", lambda: self.samples.analyse(fid, sid))
        return {"ok": True}

    def remake(self, fid: str, sid: str, body: dict) -> dict:
        instruction = str(body.get("instruction") or "")[:1200]
        cast = self._cast(body.get("cast"), instruction)[:3]
        faces = cast_people(self.lib, cast, 6)   # [视频1] segment + chained frame leave room for 2 each
        specs = remake_specs(self.samples, fid, sid, faces, instruction,
                             keep_dialogue=bool(body.get("keep_dialogue", True)),
                             chain=bool(body.get("chain", True)),
                             mode=lock_mode(instruction, str(body.get("lock_mode") or "")))
        sample = self.samples.sample(fid, sid)
        batch = f"tt-{sid}-{len(sample.get('remakes') or []) + 1}"
        if cast:
            likeness.save_cast(batch_dir(self.s, batch), {sp.job_id: [c["id"] for c in cast] for sp in specs})
        store = Store(self.s.db_path)
        try:
            store.sync(batch, specs)
        finally:
            store.close()
        remakes = (sample.get("remakes") or []) + [{
            "batch": batch, "created": time.time(), "instruction": instruction,
            "cast": [f[0] for f in faces]}]
        self.samples.update_sample(fid, sid, remakes=remakes)
        self.start(batch, self.s.output_dir)
        return {"batch": batch, "segments": len(specs)}


    # ---- music library ----------------------------------------------------------
    def _track_view(self, tr: dict) -> dict:
        folder = self.songs.dir(tr["id"])
        url = self._media_url(folder / tr["file"]) if tr.get("file") else None
        view = {k: tr.get(k) for k in ("id", "name", "source", "brief", "style", "status", "step",
                                       "warning", "seconds", "bpm", "sections", "created", "sing", "voice")}
        state = tr.get("vocal") or {}
        sung = musiclib.sung_file(self.songs, tr)
        guide = folder / tr["guide"] if tr.get("guide") else None
        return {**view, "url": url, "bars": len(tr.get("bars") or []), "busy": tr.get("status") == "working",
                "error": _show_error(tr.get("error")), "composed": bool((tr.get("score") or {}).get("sections")),
                "lyrics": lyricslib.text_of(tr.get("lyrics") or [], tr.get("score") or {}) if tr.get("lyrics") else "",
                "lines": [{"text": ln["text"], "start": ln["start"], "end": ln["end"],
                           "notes": [[n["t"], n["d"], n["syl"]] for n in ln["notes"]]} for ln in tr.get("lines") or []],
                "guide_url": self._media_url(guide) if guide and guide.is_file() else None,
                "vocal": {"status": state.get("status"), "step": state.get("step"), "strength": state.get("strength"),
                          "offset": state.get("offset"), "error": _show_error(state.get("error")),
                          "busy": self._busy(f"vocal-{tr['id']}") or self._busy(f"lyrics-{tr['id']}"),
                          "url": self._media_url(sung) if sung else None} if state else None}

    def music(self) -> dict:
        return {"tracks": [self._track_view(t) for t in self.songs.tracks()], "styles": music_styles(),
                "projects": [self._beat_view(p) for p in self.beat_list()],
                "instruments": {**instruments.status(), **self.inst_job,
                                "busy": self._busy("instruments-install")}}

    def install_instruments(self) -> dict:
        """Tải bộ nhạc cụ thật (once, in the background; no Muse account involved)."""
        if instruments.ready():
            return {"ok": True}
        self.inst_job = {"done": 0, "total": 0, "error": None}

        def run() -> None:
            try:
                instruments.install(self.s.output_dir / instruments.FOLDER_NAME,
                                    lambda done, total: self.inst_job.update(done=done, total=total))
            except (OSError, FactoryError, ValueError) as exc:
                self.inst_job["error"] = f"Chưa tải xong bộ nhạc cụ: {_show_error(str(exc))}. Bấm tải lại để làm tiếp."
                raise
        self._chore("instruments-install", run)
        return {"ok": True}

    def compose_music(self, body: dict) -> dict:
        track = new_song(self.songs, str(body.get("brief") or ""), str(body.get("style") or ""),
                         body.get("seconds") or 60, str(body.get("name") or ""), sing=bool(body.get("sing")),
                         voice=str(body.get("voice") or "nu"), lyrics_text=str(body.get("lyrics") or ""))
        self._compose(track["id"])
        return self._track_view(track)

    def _compose(self, tid: str) -> None:
        self._chore(f"music-{tid}", lambda: compose_song(self.songs, self.slow, tid))

    def upload_track(self, filename: str, stream, size: int) -> dict:
        track = self.songs.add_upload(filename, stream, size)
        self._chore(f"musicqc-{track['id']}", lambda: self.songs.analyse(track["id"]))
        return self._track_view(track)

    def track_action(self, tid: str, verb: str, body: dict) -> dict:
        track = self.songs.track(tid)
        if verb == "delete":
            self.songs.delete(tid)
            return {"ok": True}
        if verb == "save":
            name = str(body.get("name") or "").strip()[:60]
            if not name:
                raise FactoryError("Bài nhạc cần có tên")
            return self._track_view(self.songs.update(tid, name=name))
        if verb == "retry":
            self.songs.update(tid, status="working", error=None, step="Đang chờ")
            if track.get("source") == "ai":
                self._compose(tid)
            else:
                self._chore(f"musicqc-{tid}", lambda: self.songs.analyse(tid))
            return {"ok": True}
        if verb == "lyrics":                     # new / edited lyrics: melody, guide, re-tuned voice
            text = str(body.get("text") or "")[:6000]
            musiclib.check_lyrics(track, text)
            voice = str(body.get("voice") or "")
            self.songs.update(tid, status="working", step="Đang chờ", error=None)
            self._chore(f"lyrics-{tid}", lambda: musiclib.set_lyrics(self.songs, tid, text, voice))
            return {"ok": True}
        if verb == "retune":                     # same take, another tuning strength / alignment
            offset = body.get("offset")
            strength = str(body.get("strength") or "")
            if not (track.get("vocal") or {}).get("take"):
                raise FactoryError("Chưa có giọng hát cho bài này")
            self._sing(tid, None if offset is None else _signed(offset), strength or None)
            return {"ok": True}
        if verb == "unvocal":
            musiclib.drop_vocal(self.songs, tid)
            return {"ok": True}
        raise LookupError(verb)

    def upload_take(self, tid: str, filename: str, stream, size: int, offset: float, strength: str) -> dict:
        """A take from the recording booth (or an uploaded a-cappella file) for one song."""
        musiclib.save_take(self.songs, tid, filename, stream, size, offset, strength)
        self._sing(tid)
        return self._track_view(self.songs.track(tid))

    def _sing(self, tid: str, offset: float | None = None, strength: str | None = None) -> None:
        state = dict(self.songs.track(tid).get("vocal") or {})
        state.update(status="working", step="Đang chờ", error=None)
        self.songs.update(tid, vocal=state)
        self._chore(f"vocal-{tid}", lambda: musiclib.sing(self.songs, tid, offset=offset, strength=strength))

    # ---- videos from sound (music video / voice) ----------------------------------
    VOICE_MAX = 600   # seconds of voice per video

    def _voice_dir(self) -> Path:
        return self.s.output_dir / "giong" / "tai-len"   # 3 levels deep: /files/ serves it

    def upload_voice(self, filename: str, stream, size: int) -> dict:
        """A voice recording for "Video theo giọng nói": saved, measured and split at pauses."""
        ext = Path(filename).suffix.lower()
        if ext not in audio.AUDIO_EXTS:
            raise FactoryError("Giọng nói phải là MP3, WAV, M4A, AAC, OGG, WEBM (hoặc video có tiếng)")
        if not 0 < size <= 200 * 1024 * 1024:
            raise FactoryError("File giọng tối đa 200 MB")
        folder = self._voice_dir()
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"{time.strftime('%m%d-%H%M%S')}-{secrets.token_hex(2)}{ext}"
        left = size
        with dest.open("wb") as fh:
            while left > 0 and (chunk := stream.read(min(1 << 20, left))):
                fh.write(chunk)
                left -= len(chunk)
        if left:
            dest.unlink(missing_ok=True)
            raise FactoryError("Tải giọng lên bị ngắt giữa chừng")
        seconds = audio.seconds_of(dest)
        if not 1.0 <= seconds <= self.VOICE_MAX:
            dest.unlink(missing_ok=True)
            raise FactoryError(f"Giọng nói cần dài từ 1 giây đến {self.VOICE_MAX // 60} phút")
        pieces = audio.speech_pieces(seconds, audio.silences(dest))
        return {"upload": dest.name, "seconds": round(seconds, 1), "pieces": len(pieces),
                "url": self._media_url(dest)}

    def beat_list(self) -> list[dict]:
        out = []
        for path in self.s.output_dir.glob(f"*/{beatvideo.PROJECT}"):
            if path.parent.name.startswith(BEAT_PREFIXES):
                try:
                    out.append(read_json(path))
                except (OSError, ValueError):
                    continue
        return sorted(out, key=lambda p: -p.get("created", 0))

    def _beat_view(self, p: dict) -> dict:
        store = Store(self.s.db_path)
        try:
            counts = store.counts(p["batch"])
        finally:
            store.close()
        final = batch_dir(self.s, p["batch"]) / "final" / "video.mp4"
        view = {k: p.get(k) for k in ("batch", "kind", "title", "status", "step", "warning", "created",
                                      "aspect", "shots", "seconds", "cast", "singer")}
        return {**view, "error": _show_error(p.get("error")), "counts": counts,
                "running": self.running(p["batch"]), "url": self._media_url(final),
                "label": beatvideo.KINDS[p["kind"]]}

    def _set_beat(self, batch: str, **fields: object) -> dict:
        with self.lock:
            folder = batch_dir(self.s, batch)
            return beatvideo.save_project(folder, {**beatvideo.read_project(folder), **fields})

    def _shots(self, track: dict, body: dict) -> list[dict]:
        if track.get("status") != "ready":
            raise FactoryError("Bài nhạc chưa sẵn sàng")
        return beatvideo.cut_plan(track, str(body.get("pace") or "vua"), _num(body.get("start")),
                                  _num(body.get("end")) or None,
                                  int(_num(body.get("max_clips")) or beatvideo.MAX_CLIPS))

    def beat_preview(self, body: dict) -> dict:
        """How a song would be cut (no Muse): shot count and lengths, before spending quota."""
        shots = self._shots(self.songs.track(str(body.get("track") or "")), body)
        lengths = [s["end"] - s["start"] for s in shots]
        return {"shots": len(shots), "seconds": round(sum(lengths), 1),
                "shortest": round(min(lengths), 1), "longest": round(max(lengths), 1)}

    def create_beat(self, body: dict) -> dict:
        kind = str(body.get("kind") or "")
        if kind not in beatvideo.KINDS:
            raise FactoryError("Chọn loại video")
        aspect = str(body.get("aspect") or self.s.default_aspect)
        if aspect not in ASPECTS:
            raise FactoryError("Khung hình không hợp lệ")
        text = str(body.get("brief") or "").strip()[:1500]
        cast = self._cast(body.get("cast"), text)
        pid = new_id()
        batch = f"{kind}-{pid}"
        folder = batch_dir(self.s, batch)
        project = {"batch": batch, "kind": kind, "created": time.time(), "aspect": aspect, "status": "planning",
                   "step": "Đang chuẩn bị", "error": None, "cast": [c["name"] for c in cast],
                   "cast_ids": [c["id"] for c in cast], "mode": lock_mode(text, str(body.get("lock_mode") or "")),
                   "brief": text, "face_lock": body.get("face_lock", True) is not False}
        if kind == "mv":
            track = self.songs.track(str(body.get("track") or ""))
            if not text and not body.get("singer"):
                raise FactoryError("Hãy mô tả ý tưởng video cho bài nhạc")
            shots = self._shots(track, body)
            sing = body.get("sing")
            singer = str(body.get("singer") or "")
            if singer not in beatvideo.SINGERS:
                raise FactoryError("Chọn cách ca sĩ hát")
            if singer and not track.get("lines"):
                raise FactoryError("Bài này chưa có lời. Thêm lời ở thư viện nhạc để có ca sĩ hát")
            if singer == "voice" and not musiclib.sung_file(self.songs, track):
                raise FactoryError("Bài này chưa có giọng hát đã thu. Vào Phòng thu để thu hoặc tải giọng lên")
            if singer and not text:
                text = f"MV ca nhạc: {(project['cast'] or ['ca sĩ'])[0]} hát bài {track.get('name') or ''}"
                project["brief"] = text
            project.update(singer=singer, voice=track.get("voice") or "nu", lyric_subs=bool(body.get("lyric_subs")))
            project.update(track=track["id"], shot_list=shots, title=str(body.get("title") or "").strip()[:80] or track.get("name"),
                           bpm=track.get("bpm"), spans=[[s["start"], s["end"]] for s in shots], shots=len(shots),
                           seconds=round(shots[-1]["end"] - shots[0]["start"], 1),
                           rhythm=body.get("rhythm", True) is not False,
                           sing=bool(beatvideo._SING.search(text)) if sing in (None, "auto") else bool(sing))
            beatvideo.save_project(folder, project)
            self._chore(f"beat-{pid}", lambda: self._plan_mv(batch, shots, cast))
        else:
            path = self._voice_dir() / Path(str(body.get("upload") or "x")).name
            if not body.get("upload") or not path.is_file():
                raise FactoryError("Hãy tải giọng nói lên trước")
            seconds = audio.seconds_of(path)
            pieces = audio.speech_pieces(seconds, audio.silences(path))
            lines = beatvideo.assign_lines(pieces, str(body.get("transcript") or "")[:20000])
            music = str(body.get("music") or "")
            if music:
                self.songs.file(self.songs.track(music))      # must exist and be ready
            project.update(voice=path.name, title=str(body.get("title") or "").strip()[:80] or "Video nói",
                           spans=[list(p) for p in pieces], lines=lines, shots=len(pieces), seconds=round(seconds, 1),
                           music=music, subtitles=bool(body.get("subtitles")),
                           chain=body.get("chain", True) is not False)
            beatvideo.save_project(folder, project)
            self._chore(f"voice-{pid}", lambda: self._plan_voice(batch, cast))
        return self._beat_view(project)

    def _plan_mv(self, batch: str, shots: list[dict], cast: list[dict]) -> None:
        """Write a picture per shot, then (face lock) draw first frames, then queue the shots."""
        folder = batch_dir(self.s, batch)
        p = beatvideo.read_project(folder)
        try:
            track = self.songs.track(p["track"])
            singer = p.get("singer") or ""
            lines = track.get("lines") if singer else None
            sung = {s["i"]: w for s in shots if (w := beatvideo.sung_words(lines or [], s))} if lines else {}
            self._set_beat(batch, step=f"AI đang viết {len(shots)} cảnh")
            texts, warning = beatvideo.write_shots(self.slow, p["brief"], shots, p["cast"],
                                                   float(p.get("bpm") or 0), bool(p.get("sing")), sung)
            self._set_beat(batch, texts=texts, warning=warning)
            targets = beatvideo.mv_face_targets(shots, texts, p["cast"], lines, singer) \
                if p.get("face_lock", True) and cast else {}
            if targets:
                people = cast_people(self.lib, cast, 6)
                jobs = {i: (texts[i - 1], [x for x in people if x[0] in who]) for i, who in targets.items()}
                self._beat_faces(batch, jobs, lambda: self._mv_jobs(batch, cast))
                return
            self._mv_jobs(batch, cast)
        except Exception as exc:
            self._set_beat(batch, status="failed", step="", error=str(exc)[:300])
            raise

    def _mv_jobs(self, batch: str, cast: list[dict]) -> None:
        folder = batch_dir(self.s, batch)
        p = beatvideo.read_project(folder)
        try:
            shots = p["shot_list"]
            track = self.songs.track(p["track"])
            singer = p.get("singer") or ""
            lines = track.get("lines") if singer else None
            self._set_beat(batch, step="Đang cắt nhạc cho từng cảnh")
            frames = self._beat_frames(folder, p)
            budget = batchlib.MAX_REFS - (1 if p.get("rhythm") or singer else 0) - (1 if frames else 0)
            people = cast_people(self.lib, cast, min(budget, 6))
            song = self.songs.file(track)
            ref = None
            if singer == "voice":
                ref = musiclib.dry_file(self.songs, track)
            elif singer == "muse":
                guide = self.songs.dir(track["id"]) / (track.get("guide") or musiclib.GUIDE)
                ref = guide if guide.is_file() else song
            specs = beatvideo.mv_specs(p, shots, p["texts"], people, p.get("mode") or "", song, folder / "refs",
                                       p["aspect"], bool(p.get("rhythm")), lines=lines, singer_ref=ref,
                                       keyframes=frames)
            self._start_beat(batch, specs, p)
        except Exception as exc:
            self._set_beat(batch, status="failed", step="", error=str(exc)[:300])
            raise

    BEAT_FACE_WORKERS = 2

    def _beat_faces(self, batch: str, jobs: dict[int, tuple[str, list]], then: Callable[[], None]) -> None:
        """Khoá mặt for a music / voice video: one face-checked first frame per shot (Muse images,
        in the Muse lane), then `then` queues the clips. A still that fails leaves its shot
        without one (it renders from the face photos as before)."""
        folder = batch_dir(self.s, batch)
        p = beatvideo.read_project(folder)
        mode, aspect = p.get("mode") or "", p["aspect"]
        self._set_beat(batch, step=f"Khoá mặt: đang vẽ khung mở đầu 0/{len(jobs)}", keyframes={})
        count = [0]

        anchor: list[tuple[Path, list[str]]] = []

        def one(item: tuple[int, tuple[str, list]]) -> None:
            i, (body, people) = item
            refs = {x[0]: [Path(r) for r in x[2]] for x in people if x[2] and (x[3] if len(x) > 3 else kinds.HUMAN) == kinds.HUMAN}
            try:
                path, score = beatvideo.draw_keyframe(
                    self.slow, body, people, mode, aspect, folder / "khung" / f"{i:03d}.webp",
                    score=lambda img: likeness.refs_score(self.faceqc, refs, img),
                    anchor=anchor[0] if anchor else None)
                with self.lock:
                    fresh = beatvideo.read_project(folder)
                    fresh.setdefault("keyframes", {})[str(i)] = {"file": f"{i:03d}.webp", "score": score}
                    beatvideo.save_project(folder, fresh)
                if i == first and not anchor:
                    anchor.append((path, [x[0] for x in people]))
            except (ApiError, FactoryError, OSError, ValueError):
                pass
            with self.lock:
                count[0] += 1
            self._set_beat(batch, step=f"Khoá mặt: đang vẽ khung mở đầu {count[0]}/{len(jobs)}")

        first = beatvideo.pick_anchor(jobs)

        def run() -> None:
            try:
                one((first, jobs[first]))            # the look every other still copies
                with ThreadPoolExecutor(self.BEAT_FACE_WORKERS) as pool:
                    list(pool.map(one, sorted((i, j) for i, j in jobs.items() if i != first)))
            except Exception as exc:
                self._set_beat(batch, status="failed", step="", error=str(exc)[:300])
                raise
        self._chore(f"keyframes-{batch}", run, done=then)

    @staticmethod
    def _beat_frames(folder: Path, p: dict) -> dict[int, Path]:
        frames = {}
        for key, item in (p.get("keyframes") or {}).items():
            path = folder / "khung" / item["file"]
            if path.is_file():
                frames[int(key)] = path
        return frames

    def _plan_voice(self, batch: str, cast: list[dict]) -> None:
        folder = batch_dir(self.s, batch)
        p = beatvideo.read_project(folder)
        try:
            people = cast_people(self.lib, cast[:2], 5)
            if p.get("face_lock", True) and people:
                scene = p.get("brief") or "Một người nói chuyện tự nhiên với người xem."
                jobs = {n: (f"{scene.strip()} Góc máy: {beatvideo.CAMERAS[(n - 1) % len(beatvideo.CAMERAS)]}. "
                            f"{p['cast'][0]} đang nói, miệng hơi mở.", people)
                        for n in beatvideo.voice_anchors(len(p["spans"]), bool(p.get("chain")))}
                self._beat_faces(batch, jobs, lambda: self._voice_jobs(batch, cast))
                return
            self._voice_jobs(batch, cast)
        except Exception as exc:
            self._set_beat(batch, status="failed", step="", error=str(exc)[:300])
            raise

    def _voice_jobs(self, batch: str, cast: list[dict]) -> None:
        folder = batch_dir(self.s, batch)
        p = beatvideo.read_project(folder)
        try:
            self._set_beat(batch, step="Đang cắt giọng theo từng câu")
            people = cast_people(self.lib, cast[:2], 5)
            specs = beatvideo.voice_specs([tuple(x) for x in p["spans"]], p["lines"], self._voice_dir() / p["voice"],
                                          folder / "refs", p["cast"][0] if p["cast"] else "", p.get("brief") or "",
                                          people, p.get("mode") or "", p["aspect"], bool(p.get("chain")),
                                          keyframes=self._beat_frames(folder, p))
            self._start_beat(batch, specs, p)
        except Exception as exc:
            self._set_beat(batch, status="failed", step="", error=str(exc)[:300])
            raise

    def _start_beat(self, batch: str, specs: list[JobSpec], p: dict) -> None:
        if p.get("cast_ids"):
            likeness.save_cast(batch_dir(self.s, batch), {sp.job_id: p["cast_ids"] for sp in specs})
        store = Store(self.s.db_path)
        try:
            store.sync(batch, specs)
        finally:
            store.close()
        self._set_beat(batch, status="rendering", step="Muse đang dựng các cảnh", error=None)
        self.start(batch, self.s.output_dir)

    def _produce_beat(self, batch: str, say: Callable[[str], None]) -> None:
        """All clips of a music / voice video are in: cut them on the sound and join."""
        folder = batch_dir(self.s, batch)
        try:
            p = beatvideo.read_project(folder)
        except (OSError, ValueError):
            return
        store = Store(self.s.db_path)
        try:
            rows = sorted(store.rows(batch), key=lambda r: (r.spec.order, r.job_id))
        finally:
            store.close()
        if not rows or any(r.status in ("pending", "running") for r in rows):
            return
        clips = [Path(r.output) if r.status == "done" and r.output and Path(r.output).is_file() else None
                 for r in rows]
        if not any(clips):
            self._set_beat(batch, status="failed", step="", error="Muse chưa dựng được cảnh nào")
            return
        missing = sum(1 for c in clips if c is None)
        self._set_beat(batch, status="joining",
                       step="Đang ghép video theo " + ("nhạc" if p["kind"] == "mv" else "giọng"))
        try:
            spans = [(float(a), float(b)) for a, b in p["spans"]][:len(clips)]
            dest = folder / "final" / "video.mp4"
            if p["kind"] == "mv":
                track = self.songs.track(p["track"])
                sound = self.songs.file(track)
                singer = p.get("singer") or ""
                lines = track.get("lines") or []
                if singer == "voice":
                    sound = musiclib.sung_file(self.songs, track) or sound
                elif singer == "muse" and lines:
                    self._set_beat(batch, step="Đang lấy giọng ca sĩ AI, chỉnh cao độ và trộn với nhạc")
                    shots = p.get("shot_list") or []
                    flags = [bool(beatvideo.sung_words(lines, s)) for s in shots][:len(clips)]
                    flags += [False] * (len(clips) - len(flags))
                    made = beatvideo.muse_vocal(clips, spans, flags, track.get("score") or {}, sound,
                                                folder / "final" / "bai-hat.m4a", float(track.get("seconds") or 0)
                                                or audio.seconds_of(sound))
                    sound = made or sound
                cues = lyricslib.cues(lyricslib.lines_between(lines, spans[0][0], spans[-1][1]), spans[0][0]) \
                    if singer and p.get("lyric_subs") else None
                beatvideo.assemble(clips, spans, sound, dest, p["aspect"], skip_head=True, cues=cues,
                                   burn=bool(cues))
            else:
                bed = self.songs.file(self.songs.track(p["music"])) if p.get("music") else None
                beatvideo.assemble(clips, spans, self._voice_dir() / p["voice"], dest, p["aspect"],
                                   skip_head=False, music_bed=bed, srt_lines=p.get("lines"),
                                   burn=bool(p.get("subtitles")), polish=True)
        except Exception as exc:
            self._set_beat(batch, status="failed", step="", error=str(exc)[:300])
            say(f"✗ Ghép video lỗi: {exc}")
            raise
        note = f" ({missing} cảnh lỗi được thay bằng cảnh liền trước)" if missing else ""
        self._set_beat(batch, status="done", step="", error=None, warning=(p.get("warning") or "") + note)
        say(f"★ Đã ghép video{note}")

    def beat_action(self, batch: str, verb: str) -> dict:
        folder = batch_dir(self.s, batch)
        if not batch.startswith(BEAT_PREFIXES) or not beatvideo.project_path(folder).is_file():
            raise LookupError(batch)
        if verb == "assemble":
            self._produce_beat(batch, self._say(batch))
        elif verb == "delete":
            self.stop(batch)
            store = Store(self.s.db_path)
            try:
                store.prune(batch, set())
            finally:
                store.close()
            shutil.rmtree(folder, ignore_errors=True)
            self._set_paused(batch, False)
        else:
            raise LookupError(verb)
        return {"ok": True}


# ---- helpers -----------------------------------------------------------------
BEAT_PREFIXES = ("mv-", "gn-")


def _num(value: object) -> float:
    try:
        return max(0.0, float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _signed(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _show_error(msg: str | None) -> str | None:
    """Older records may hold raw Chinese errors from muse2api: show them in Vietnamese."""
    if msg and re.search(r"[一-鿿]", msg):
        head = msg.split(":", 1)[0] if msg.startswith("Dừng ở tập") else ""
        return (head + ": " if head else "") + vi_reason(msg)
    return msg


def _retry_note(exc: Exception, wait: float, n: int, total: int) -> str:
    """'Muse lỗi (reason). Tự thử lại sau 3 phút, lần 1/3' -- shown while a chore waits to retry."""
    reason = vi_reason(str(exc)).split(". Bấm ")[0].rstrip(". ")[:160]
    after = f"{round(wait / 60)} phút" if wait >= 60 else f"{round(wait)} giây"
    return f"Muse lỗi ({reason}). Tự thử lại sau {after}, lần {n}/{total}"


def store_running(s: Settings, batch: str) -> bool:
    """A paused batch with jobs still rendering remotely must be polled to collect them."""
    store = Store(s.db_path)
    try:
        return store.counts(batch)["running"] > 0
    finally:
        store.close()


def _file_url(s: Settings, path: str) -> str | None:
    try:
        rel = Path(path).resolve().relative_to(s.output_dir.resolve())
    except ValueError:
        return None
    return "/files/" + "/".join(rel.parts)


def _decode_image(url: str) -> tuple[bytes, str]:
    m = re.match(r"^data:image/(png|jpeg|webp);base64,(.+)$", str(url), re.S)
    if not m:
        raise FactoryError("Ảnh phải là PNG, JPG hoặc WEBP")
    raw = base64.b64decode(m.group(2), validate=False)
    if len(raw) > 20 * 1024 * 1024:
        raise FactoryError("Ảnh quá 20 MB")
    return raw, {"png": ".png", "jpeg": ".jpg", "webp": ".webp"}[m.group(1)]


_MEDIA_TYPES = {
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".m4v": "video/mp4",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
    ".flac": "audio/flac", ".opus": "audio/ogg", ".srt": "text/plain; charset=utf-8",
}
_AUDIO_EXT = {"mpeg": ".mp3", "mp3": ".mp3", "wav": ".wav", "x-wav": ".wav", "wave": ".wav", "mp4": ".m4a",
              "x-m4a": ".m4a", "m4a": ".m4a", "aac": ".aac", "ogg": ".ogg", "webm": ".ogg"}


def _decode_audio(url: str) -> tuple[bytes, str]:
    m = re.match(r"^data:audio/([a-z0-9.+-]+);base64,(.+)$", str(url), re.S)
    if not m or m.group(1) not in _AUDIO_EXT:
        raise FactoryError("Giọng mẫu phải là MP3, WAV, M4A, AAC hoặc OGG")
    raw = base64.b64decode(m.group(2), validate=False)
    if len(raw) > 20 * 1024 * 1024:
        raise FactoryError("Giọng mẫu tối đa 20 MB")
    return raw, _AUDIO_EXT[m.group(1)]


def _save_data_url(url: str, folder: Path) -> str:
    raw, ext = _decode_image(url)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (hashlib.sha256(raw).hexdigest()[:16] + ext)
    if not path.exists():
        path.write_bytes(raw)
    return str(path)


_MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split(), start=1)}


def _vi_plan(plan: str | None) -> str | None:
    """'Free plan' -> 'Gói Free'."""
    if not plan:
        return None
    return "Gói " + re.sub(r"\s*plan$", "", plan.strip(), flags=re.I)


def _vi_date(text: str | None) -> str | None:
    """'Dec 7' -> '7/12' (Muse shows English month names)."""
    m = re.match(r"^([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})", (text or "").strip())
    if not m or m.group(1).lower() not in _MONTHS:
        return text
    return f"{int(m.group(2))}/{_MONTHS[m.group(1).lower()]}"


ACCOUNT_SOON = 12 * 3600       # warn when the muse.ai login expires within this
ACCOUNT_NOTE_FRESH = 6 * 3600  # a task error older than this is not worth a warning
_NOTE_PREFIX = re.compile(r"^(任务异常|代理异常|助手超时|保活未确认[^:]*|测试未确认[^:]*)\s*[:：]\s*"
                          r"(模型未生成媒体，仅返回文本\s*[:：]\s*)?")


def _when(ts: float) -> str:
    return time.strftime("%H:%M %d/%m", time.localtime(ts))


REGION_REASON = ("Muse không cho tài khoản này tạo video ở khu vực hiện tại (giới hạn cố định của tài khoản, "
                 "không phải hết lượt). Studio dùng các tài khoản khác")


def _parked_health(until: float, note: str = "") -> dict:
    if REGION_RE.search(note):
        return {"state": "limit", "label": "Không tạo được video",
                "reason": f"{REGION_REASON}; thử lại lúc {_when(until)}."}
    return {"state": "limit", "label": "Tạm nghỉ",
            "reason": f"Hết lượt tạo video nên Studio tạm tắt tài khoản này, tự bật lại lúc {_when(until)}. "
                      "Các tài khoản khác vẫn dựng bình thường."}


NO_VIDEO_HEALTH = {"state": "limit", "label": "Không tạo được video ở khu vực này",
                   "reason": "Meta chặn tạo video ở nơi tài khoản này kết nối (giới hạn lâu dài). Tài khoản vẫn vẽ ảnh và "
                             "viết kịch bản. Muốn dựng video: dán proxy ở nước Muse làm video được (ví dụ Mỹ) vào ô Proxy "
                             "bên dưới rồi bấm Lưu."}


def account_health(a: dict, now: float | None = None) -> dict:
    """One muse2api account -> {"state": ok|warn|limit|broken|off, "label", "reason"} in Vietnamese.
    muse2api overwrites `note` on every success, keep-alive or failure, so it is the latest word."""
    now = now or time.time()
    note = str(a.get("note") or "")
    checked = float(a.get("checked_at") or 0)
    expires = float(a.get("expires_at") or 0)
    quota = a.get("quota") or {}

    def out(state: str, reason: str) -> dict:
        labels = {"ok": "Hoạt động", "warn": "Cần để ý", "limit": "Hết lượt", "broken": "Hỏng", "off": "Đang tắt"}
        return {"state": state, "label": labels[state], "reason": reason}

    if not a.get("enabled", True):
        return out("off", "Đang tắt, Studio không dùng tài khoản này.")
    if not a.get("essential_ok", True):
        return out("broken", "Cookie thiếu hatch_sess. Đăng nhập muse.ai rồi nhập lại cookie.")
    if expires and expires < now:
        return out("broken", f"Phiên đăng nhập đã hết hạn lúc {_when(expires)}. Đăng nhập lại muse.ai rồi nhập lại cookie.")
    detail = _NOTE_PREFIX.sub("", note).strip()
    if a.get("ok") is False:
        return out("broken", f"Không đăng nhập được: {vi_reason(detail) if detail else 'muse.ai từ chối phiên này'}. "
                             "Đăng nhập lại muse.ai rồi nhập lại cookie.")
    if detail and REGION_RE.search(note):
        return out("limit", REGION_REASON + ".")
    if detail and not note.startswith("会话") and classify(note) is Verdict.WAIT_QUOTA:
        back = checked + 24 * 3600 if re.search(r"24\s*(giờ|h|hours?|小时)", note) and checked else 0
        if not back or back > now:
            return out("limit", "Hết lượt tạo video" + (f" trong 24 giờ, dùng lại khoảng {_when(back)}" if back else "")
                       + ". Studio tự chạy tiếp khi có lượt.")
    used = quota.get("weekly_used_pct")
    if isinstance(used, (int, float)) and used >= 100:
        return out("limit", f"Hết lượt tuần, làm mới ngày {_vi_date(quota.get('weekly_reset')) or 'đầu tuần sau'}.")
    if expires and expires - now < ACCOUNT_SOON:
        return out("warn", f"Phiên đăng nhập hết hạn lúc {_when(expires)}. Đăng nhập lại muse.ai và nhập lại cookie trước giờ đó.")
    if detail and not note.startswith("会话") and checked and now - checked < ACCOUNT_NOTE_FRESH:
        return out("warn", f"Lỗi gần nhất lúc {_when(checked)}: {vi_reason(detail)}")
    if isinstance(used, (int, float)) and used >= 85:
        return out("warn", f"Đã dùng {used:.0f}% lượt tuần, làm mới ngày {_vi_date(quota.get('weekly_reset')) or 'đầu tuần sau'}.")
    return out("ok", "Hoạt động tốt.")


def _vi_error(msg: str) -> str:
    if "401" in msg or "登出" in msg or "认证失败" in msg:
        return "Hết phiên đăng nhập. Đăng nhập lại muse.ai rồi thêm lại."
    if "超时" in msg:
        return "Muse phản hồi chậm, thử lại sau."
    return msg[:160]


# ---- HTTP --------------------------------------------------------------------
def make_handler(studio: Studio, lan_key: str | None = None) -> type[BaseHTTPRequestHandler]:
    """lan_key: other machines may connect, but only with this key (link ?key=… sets a cookie)."""
    s = studio.s

    class Handler(BaseHTTPRequestHandler):
        server_version = "MuseStudio"

        def log_message(self, *_args: object) -> None:
            pass

        # ---- plumbing
        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            return host in _ALLOWED_HOSTS

        def _local(self) -> bool:
            return self.client_address[0] in _LOOPBACK

        def _allowed(self) -> bool:
            """This machine: Host check (blocks DNS rebinding). Wifi guests: the access key cookie."""
            if self._local():
                return self._host_ok()
            if not lan_key:
                return False
            try:
                morsel = SimpleCookie(self.headers.get("Cookie") or "").get(LAN_COOKIE)
            except CookieError:
                morsel = None
            return bool(morsel) and hmac.compare_digest(morsel.value.encode(), lan_key.encode())

        def _lan_login(self) -> bool:
            """GET /?key=<key> from a wifi guest: remember the key in a cookie, then drop it from the URL."""
            if not lan_key or self._local():
                return False
            key = (parse_qs(urlparse(self.path).query).get("key") or [""])[0]
            if not key or not hmac.compare_digest(key.encode(), lan_key.encode()):
                return False
            self.send_response(303)
            self.send_header("Location", urlparse(self.path).path or "/")
            self.send_header("Set-Cookie", f"{LAN_COOKIE}={lan_key}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True

        def _denied(self) -> None:
            if self._local() or urlparse(self.path).path.startswith("/api/"):
                return self._error(403, "forbidden")
            body = ("<!doctype html><meta charset=utf-8><title>Muse Studio</title>"
                    "<body style='font:16px system-ui;background:#11131a;color:#eee;padding:40px'>"
                    "<h2>Muse Studio</h2><p>Cần mở bằng link có mã truy cập. Hãy xin link từ người giữ máy.</p>").encode()
            self.send_response(403)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: object) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _error(self, code: int, message: str) -> None:
            self._json(code, {"error": message})

        def _body(self) -> dict:
            size = int(self.headers.get("Content-Length") or 0)
            if size > MAX_BODY:
                raise FactoryError("Dữ liệu gửi lên quá lớn (tối đa 40 MB)")
            data = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(data, dict):
                raise FactoryError("Dữ liệu không hợp lệ")
            return data

        def _guard(self, fn) -> None:
            try:
                fn()
            except FactoryError as exc:
                self._error(400, str(exc))
            except ApiError as exc:
                self._error(502, "Server Muse chưa chạy. Mở start.bat." if exc.status == 0
                            else _vi_error(str(exc)))
            except LookupError:
                self._error(404, "Không tìm thấy")
            except (ValueError, json.JSONDecodeError) as exc:
                self._error(400, f"Dữ liệu không hợp lệ: {exc}")
            except Exception as exc:  # never drop the connection without an answer
                self._error(500, f"Lỗi máy chủ: {type(exc).__name__}: {str(exc)[:200]}")

        # ---- GET
        def do_GET(self) -> None:
            if self._lan_login():
                return None
            if not self._allowed():
                return self._denied()
            path = unquote(urlparse(self.path).path)
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(path.removeprefix("/static/"))
            if path.startswith("/files/"):
                return self._file(path.removeprefix("/files/"))
            if path == "/sample.csv":
                return self._send_file(JOBS_DIR / "example.csv", "text/csv; charset=utf-8",
                                       download="mau-hang-loat.csv")
            routes = {
                "/api/overview": studio.overview,
                "/api/library": lambda: {"items": studio.library()},
                "/api/accounts": studio.accounts,
                "/api/brain": studio.brain_view,
                "/api/logins": studio.logins_view,
                "/api/claude": studio.claude.view,
                "/api/characters": studio.characters,
                "/api/films": studio.films,
                "/api/samples": studio.sample_folders,
                "/api/media": studio.media,
                "/api/campaigns": studio.campaigns,
                "/api/remix": studio.remixes,
                "/api/music": studio.music,
                "/api/queue": studio.queue,
            }
            if path in routes:
                return self._guard(lambda: self._json(200, routes[path]()))
            m = re.match(r"^/api/batches/([^/]+)$", path)
            if m and _NAME.match(m.group(1)):
                return self._guard(lambda: self._json(200, studio.batch(m.group(1))))
            m = re.match(r"^/api/films/([0-9a-z]+)$", path)
            if m:
                return self._guard(lambda: self._json(200, studio.film(m.group(1))))
            m = re.match(r"^/api/remix/([0-9a-f]{10})$", path)
            if m:
                return self._guard(lambda: self._json(200, studio.remix(m.group(1))))
            m = re.match(r"^/api/campaigns/([0-9a-f]{10})$", path)
            if m:
                return self._guard(lambda: self._json(200, studio.campaign(m.group(1))))
            self._error(404, "Không tìm thấy")

        # ---- POST (custom header => browsers must preflight => blocks other sites)
        def do_POST(self) -> None:
            if not self._allowed() or self.headers.get("X-Studio") != "1":
                left = min(int(self.headers.get("Content-Length") or 0), 1 << 20)
                while left > 0 and (chunk := self.rfile.read(min(65536, left))):  # drain, or Windows resets
                    left -= len(chunk)
                self.close_connection = True
                return self._error(403, "forbidden")
            path = urlparse(self.path).path

            m = re.match(r"^/api/films/([0-9a-z]+)/music$", path)
            if m:  # raw audio body
                name = (parse_qs(urlparse(self.path).query).get("name") or ["nhac.mp3"])[0]
                size = int(self.headers.get("Content-Length") or 0)
                return self._guard(lambda: self._json(200, studio.upload_music(m.group(1), name, self.rfile, size)))
            if path == "/api/batches/import":  # raw document body -> items + pictures (Hàng loạt)
                name = (parse_qs(urlparse(self.path).query).get("name") or ["tai-lieu.docx"])[0]
                size = int(self.headers.get("Content-Length") or 0)
                return self._guard(lambda: self._json(200, studio.import_doc(name, self.rfile, size)))
            if path == "/api/doc":  # raw document body -> its text (Tạo video attachments)
                name = (parse_qs(urlparse(self.path).query).get("name") or ["tai-lieu.txt"])[0]
                size = int(self.headers.get("Content-Length") or 0)
                return self._guard(lambda: self._json(200, studio.read_doc(name, self.rfile, size)))
            if path == "/api/remix":  # raw source video body, streamed to disk
                name = (parse_qs(urlparse(self.path).query).get("name") or ["video.mp4"])[0]
                size = int(self.headers.get("Content-Length") or 0)
                return self._guard(lambda: self._json(200, studio.remix_upload(name, self.rfile, size)))
            m = re.match(r"^/api/music/([0-9a-z]+)/vocal$", path)
            if m:  # a take from the booth / an a-cappella upload, streamed to disk
                query = parse_qs(urlparse(self.path).query)
                name = (query.get("name") or ["giong.webm"])[0]
                size = int(self.headers.get("Content-Length") or 0)
                return self._guard(lambda: self._json(200, studio.upload_take(
                    m.group(1), name, self.rfile, size, _signed((query.get("offset") or ["0"])[0]),
                    (query.get("strength") or ["vua"])[0])))
            if path in ("/api/music/upload", "/api/voice/upload"):  # raw audio body, streamed to disk
                name = (parse_qs(urlparse(self.path).query).get("name") or ["nhac.mp3"])[0]
                size = int(self.headers.get("Content-Length") or 0)
                fn = studio.upload_track if path == "/api/music/upload" else studio.upload_voice
                return self._guard(lambda: self._json(200, fn(name, self.rfile, size)))
            if path == "/api/media":  # raw media body for the batch tray, streamed to disk
                name = (parse_qs(urlparse(self.path).query).get("name") or ["file"])[0]
                size = int(self.headers.get("Content-Length") or 0)
                return self._guard(lambda: self._json(200, studio.upload_media(name, self.rfile, size)))
            m = re.match(r"^/api/samples/([0-9a-z]+)/upload$", path)
            if m:  # raw video body, streamed to disk (not JSON, can be large)
                name = (parse_qs(urlparse(self.path).query).get("name") or ["video.mp4"])[0]
                size = int(self.headers.get("Content-Length") or 0)
                return self._guard(lambda: self._json(200, studio.upload_sample(
                    m.group(1), name, self.rfile, size)))

            def handle() -> None:
                if path == "/api/samples":
                    return self._json(200, studio.add_folder(self._body()))
                m = re.match(r"^/api/samples/([0-9a-z]+)/(save|delete)$", path)
                if m:
                    if m.group(2) == "save":
                        return self._json(200, studio.save_folder(m.group(1), self._body()))
                    studio.samples.delete_folder(m.group(1))
                    return self._json(200, {"ok": True})
                m = re.match(r"^/api/samples/([0-9a-z]+)/([0-9a-z]+)/(remake|delete|analyse)$", path)
                if m:
                    fid, sid, verb = m.groups()
                    if verb == "remake":
                        return self._json(200, studio.remake(fid, sid, self._body()))
                    if verb == "analyse":
                        return self._json(200, studio.analyse_sample(fid, sid))
                    studio.samples.delete_sample(fid, sid)
                    return self._json(200, {"ok": True})
                if path == "/api/quick":
                    return self._json(200, studio.quick(self._body()))
                if path == "/api/batches":
                    return self._json(200, studio.upload_batch(self._body()))
                if path == "/api/batches/ideas":
                    return self._json(200, studio.batch_ideas(self._body()))
                if path == "/api/batches/polish":
                    return self._json(200, studio.batch_polish(self._body()))
                if path == "/api/batches/build":
                    return self._json(200, studio.build_batch(self._body()))
                if path == "/api/media/delete":
                    return self._json(200, studio.delete_media(self._body()))
                if path == "/api/claude":
                    body = self._body()
                    return self._json(200, studio.claude.save(
                        body.get("api_key") or None, body.get("model") or None, bool(body.get("clear"))))
                if path == "/api/claude/test":
                    return self._json(200, studio.claude.test())
                if path == "/api/accounts":
                    return self._json(200, studio.add_account(self._body()))
                if path == "/api/accounts/login":
                    return self._json(200, studio.start_login(self._body()))
                if path == "/api/brain/teach":
                    return self._json(200, studio.teach_muse())
                if path == "/api/brain":
                    return self._json(200, studio.save_brain(self._body()))
                m = re.match(r"^/api/accounts/([^/]+)/delete$", path)
                if m:
                    return self._json(200, studio.delete_account(m.group(1)))
                m = re.match(r"^/api/accounts/([^/]+)/proxy$", path)
                if m:
                    return self._json(200, studio.set_proxy(unquote(m.group(1)), self._body()))
                m = re.match(r"^/api/accounts/([^/]+)/test$", path)
                if m:
                    return self._json(200, studio.test_account(m.group(1)))
                if path == "/api/characters":
                    return self._json(200, studio.add_character(self._body()))
                if path == "/api/kind-guess":   # live hint in the new-character form
                    body = self._body()
                    kind = kinds.guess(str(body.get("name") or ""), str(body.get("description") or ""))
                    return self._json(200, {"kind": kind, "label": kinds.LABELS[kind]})
                m = re.match(r"^/api/characters/([0-9a-z]+)/([a-z-]+)$", path)
                if m:
                    return self._json(200, studio.character_action(m.group(1), m.group(2), self._body()))
                m = re.match(r"^/api/remix/([0-9a-f]{10})/(save|plan|render|delete)$", path)
                if m:
                    return self._json(200, studio.remix_action(m.group(1), m.group(2), self._body()))
                if path == "/api/campaigns":
                    return self._json(200, studio.add_campaign(self._body()))
                m = re.match(r"^/api/campaigns/([0-9a-f]{10})/(plan|save|render|delete|assemble)$", path)
                if m:
                    return self._json(200, studio.campaign_action(m.group(1), m.group(2), self._body()))
                if path == "/api/music/instruments":
                    return self._json(200, studio.install_instruments())
                if path == "/api/music/compose":
                    return self._json(200, studio.compose_music(self._body()))
                m = re.match(r"^/api/music/([0-9a-z]+)/(delete|save|retry|lyrics|retune|unvocal)$", path)
                if m:
                    return self._json(200, studio.track_action(m.group(1), m.group(2), self._body()))
                if path == "/api/beatvideos":
                    return self._json(200, studio.create_beat(self._body()))
                if path == "/api/beatvideos/preview":
                    return self._json(200, studio.beat_preview(self._body()))
                m = re.match(r"^/api/beatvideos/((?:mv|gn)-[0-9a-z]+)/(assemble|delete)$", path)
                if m:
                    return self._json(200, studio.beat_action(m.group(1), m.group(2)))
                if path == "/api/films":
                    return self._json(200, studio.add_film(self._body()))
                if path == "/api/novel/preview":
                    return self._json(200, studio.novel_preview(self._body()))
                m = re.match(r"^/api/films/([0-9a-z]+)/([a-z-]+)$", path)
                if m:
                    return self._json(200, studio.film_action(m.group(1), m.group(2), self._body()))
                m = re.match(r"^/api/batches/([^/]+)/(start|stop|retry|join)$", path)
                if m and _NAME.match(m.group(1)):
                    return self._json(200, studio.action(m.group(1), m.group(2)))
                m = re.match(r"^/api/batches/([^/]+)/redo$", path)
                if m and _NAME.match(m.group(1)):
                    return self._json(200, studio.redo_job(m.group(1), self._body()))
                raise LookupError(path)
            self._guard(handle)

        # ---- files
        def _static(self, name: str) -> None:
            target = (WEB_DIR / name).resolve()
            if WEB_DIR.resolve() not in target.parents or not target.is_file():
                return self._error(404, "Không tìm thấy")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype.endswith("javascript"):
                ctype += "; charset=utf-8"
            self._send_file(target, ctype)

        def _file(self, rel: str) -> None:
            """Media under output/ only, by extension (no .db/.json/.txt)."""
            parts = rel.split("/")
            if not 3 <= len(parts) <= 5 or not all(_NAME.match(p) for p in parts) or parts[-1].startswith("."):
                return self._error(404, "Không tìm thấy")
            target = s.output_dir.joinpath(*parts)
            ctype = _MEDIA_TYPES.get(target.suffix.lower())
            if not ctype or not target.is_file():
                return self._error(404, "Không tìm thấy")
            download = target.name if target.suffix.lower() == ".srt" else None
            self._send_file(target, ctype, download=download)

        def _send_file(self, path: Path, ctype: str, download: str | None = None) -> None:
            size = path.stat().st_size
            start, end = 0, size - 1
            rng = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
            if rng and size:
                if rng.group(1):
                    start = int(rng.group(1))
                    end = int(rng.group(2)) if rng.group(2) else end
                else:  # suffix range: last N bytes
                    start = max(0, size - int(rng.group(2) or 0))
                end = min(end, size - 1)
                if start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1 if size else 0))
            self.send_header("Cache-Control", "no-cache")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{download}"')
            self.end_headers()
            if not size:
                return
            with path.open("rb") as fh:
                fh.seek(start)
                left = end - start + 1
                try:
                    while left > 0 and (chunk := fh.read(min(1 << 20, left))):
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the video player moved on (seek / close)

    return Handler


class StudioServer(ThreadingHTTPServer):
    """A page load fires ~15 parallel requests (modules, styles, fonts, API polls) and phones on the
    wifi add more. Python's default listen backlog of 5 made Windows refuse some of them, a refused
    ES module stops the whole app, and the page sat on "Đang kết nối"."""
    request_queue_size = 128
    daemon_threads = True
    # Windows lets a second process bind a port already in use when SO_REUSEADDR is set, so two
    # Studios could run at once and both send every job to Muse. Ask for the port exclusively.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve(settings: Settings, port: int = 18620, open_browser: bool = True, lan: bool = False) -> None:
    if not settings.api_key:
        raise FactoryError("Chưa có MUSE2API_KEY trong .env — chạy start.bat trước")
    studio = Studio(settings)
    resumed = studio.recover()
    if resumed:
        print(f"Chạy tiếp {len(resumed)} lô dở dang: {', '.join(resumed)}", flush=True)
    key = lan_key(settings) if lan else None
    httpd = StudioServer(("0.0.0.0" if lan else "127.0.0.1", port), make_handler(studio, key))
    url = f"http://127.0.0.1:{port}/"
    print(f"Muse Studio: {url}  (Ctrl+C để tắt)", flush=True)
    if lan:
        ips = lan_addresses()
        print("Người cùng wifi mở link (có mã truy cập, đừng gửi cho người lạ):", flush=True)
        for ip in ips or ["<IP máy này>"]:
            print(f"  http://{ip}:{port}/?key={key}", flush=True)
        print(f"Đổi mã: xoá {settings.output_dir / 'lan-key.txt'} rồi mở lại.", flush=True)
    if open_browser:
        threading.Timer(0.6, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for run in studio.runs.values():
            run.stop.set()
        httpd.server_close()
