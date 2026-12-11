"""The batch loop: submit up to N jobs, poll, download, verify, retry, resume."""

from __future__ import annotations

import csv
import hashlib
import re
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .brain import Brain
from .client import ApiError, MuseClient, reference_for_api
from .config import Settings
from .errors import FactoryError, Verdict, classify, is_busy
from .heal import insist, is_refusal, soften, text_only
from .media import VideoInfo, join_clips, last_frame, probe, tail_clip
from .store import DONE, PENDING, RUNNING, JobRow, Store

Log = Callable[[str], None]
SERVER_DOWN_WAIT = 60.0
QUEUE_LIMIT = 3600.0   # muse2api fails a task still queued after its queue_timeout (3600 s) itself
MAX_BACKOFF = 900.0


@dataclass
class Outcome:
    counts: dict[str, int]
    fatal: str | None = None
    interrupted: bool = False


_CONTINUITY = re.compile(r"⟦(.*?)⟧", re.S)
_REF_TOKEN = re.compile(r"\[图(\d+)\]")
_TAIL = re.compile(r"(\s*)⟪(.*?)⟫", re.S)


def continuity_prompt(prompt: str, has_frame: bool, has_tail: bool = False) -> str:
    """Film prompts mark the 'continue from [图1]' sentence with ⟦ ⟧. Without a frame
    (previous scene failed) drop it and shift the image tokens down by one. The sentence about
    the previous scene's tail clip sits in ⟪ ⟫ and goes when that clip is not attached."""
    if "⟪" in prompt:
        prompt = _TAIL.sub(lambda m: m.group(1) + m.group(2) if has_tail else "", prompt)
    if "⟦" not in prompt:
        return prompt
    if has_frame:
        return _CONTINUITY.sub(lambda m: m.group(1), prompt)
    text = _CONTINUITY.sub("", prompt).replace("  ", " ").strip()
    return _REF_TOKEN.sub(lambda m: f"[图{max(1, int(m.group(1)) - 1)}]", text)


class Slots:
    """Shared cap on jobs in flight, so parallel batches don't overload the accounts."""

    def __init__(self, limit: int):
        self.limit = limit
        self.used = 0
        self._lock = threading.Lock()

    def take(self, force: bool = False) -> bool:
        with self._lock:
            if not force and self.used >= self.limit:
                return False
            self.used += 1
            return True

    def give(self) -> None:
        with self._lock:
            self.used = max(0, self.used - 1)


def batch_dir(settings: Settings, batch: str) -> Path:
    return settings.output_dir / batch


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def duplicate_of(clip: Path, job: str) -> str | None:
    """The job whose clip in the same folder is byte-identical to this download, else None.
    Several jobs share one Muse account (MultiJobPool), and a busy account can hand the same file
    to two tasks (idea from xt-studio's md5 guard). Only same-size files are hashed; the job's own
    files (<job>.raw.mp4 etc.) never count."""
    try:
        size = clip.stat().st_size
    except OSError:
        return None
    mine = None
    for other in clip.parent.glob("*.mp4"):
        if other == clip or other.name.startswith(f"{job}.") or other.stat().st_size != size:
            continue
        mine = mine or _digest(clip)
        if _digest(other) == mine:
            return other.name.split(".", 1)[0]
    return None


class Runner:
    def __init__(self, settings: Settings, client: MuseClient, store: Store, batch: str,
                 refs_dir: Path, log: Log = print,
                 verify: Callable[[Path], VideoInfo] = probe,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep,
                 slots: Slots | None = None,
                 should_stop: Callable[[], bool] = lambda: False,
                 hold: Callable[[], bool] = lambda: False,
                 chain_ok: Callable[[Path], bool] = lambda clip: True,
                 quota_wait: Callable[[str], float] | None = None,
                 brain: Brain | None = None):
        self.s = settings
        self.brain = brain  # remembers outcomes; sends a rewrite Muse accepted before straight away
        # out of quota -> seconds to wait; Studio parks only the empty account and retries soon
        self.quota_wait = quota_wait or (lambda _message: settings.quota_wait)
        self.chain_ok = chain_ok  # False for a clip whose faces drifted: don't hand its last frame on
        self.hold = hold  # True while a script/image job needs the Muse account: submit nothing new
        self.client = client
        self.store = store
        self.batch = batch
        self.refs_dir = refs_dir
        self.log = log
        self.verify = verify
        self.clock = clock
        self.sleep = sleep
        self.slots = slots or Slots(settings.max_inflight)
        self.should_stop = should_stop
        self.clips_dir = batch_dir(settings, batch) / "clips"
        self.inflight: dict[str, JobRow] = {}
        self.softened: dict[tuple[str, str, int], str] = {}   # refused prompts rewritten, per level
        self.insisted: set[str] = set()   # jobs whose text-only reply got the same prompt + heal.INSIST once
        self.sent: dict[str, str] = {}   # job -> prompt actually sent last (may be a rewrite)
        self.pause_until = 0.0
        self.fatal: str | None = None

    # ---- main loop ---------------------------------------------------------
    def run(self) -> Outcome:
        for row in self.store.rows(self.batch, RUNNING):  # resume after a stop
            self.slots.take(force=True)
            self.inflight[row.job_id] = row
        if self.inflight:
            self.log(f"Tiếp tục theo dõi {len(self.inflight)} job đang chạy dở trên server")
        waiting_logged = False
        interrupted = False
        try:
            while not self.should_stop():
                now = self.clock()
                self._fill(now)
                for row in list(self.inflight.values()):
                    self._poll(row)
                if not self.inflight:
                    nxt = self.store.earliest_pending(self.batch)
                    if self.fatal or nxt is None:
                        break
                    wake = max(nxt, self.pause_until)
                    if wake > now and not waiting_logged:
                        self.log(f"Đang chờ {int(wake - now)}s (thử lại sau lỗi / hết lượt)…")
                        waiting_logged = True
                    self.sleep(max(1.0, min(self.s.poll_interval, wake - now)))
                    continue
                waiting_logged = False
                self.sleep(self.s.poll_interval)
        except KeyboardInterrupt:
            interrupted = True
        finally:
            for _ in self.inflight:  # still running remotely; resumed next time
                self.slots.give()
        if interrupted or self.should_stop():
            self.log("Đã dừng. Job đang chạy vẫn được lưu — chạy lại để làm tiếp.")
            return Outcome(self.store.counts(self.batch), self.fatal, interrupted=True)
        return Outcome(self.store.counts(self.batch), self.fatal)

    def _fill(self, now: float) -> None:
        if self.fatal or now < self.pause_until or self.should_stop() or self.hold():
            return
        statuses = self.store.status_map(self.batch)
        for row in self.store.ready_candidates(self.batch, now):
            dep = statuses.get(row.spec.after) if row.spec.after else None
            if dep and dep[0] in (PENDING, RUNNING):
                continue  # previous scene not finished yet
            if not self.slots.take():
                return
            self._submit(row, dep_output=dep[1] if dep and dep[0] == DONE else None)
            if row.job_id not in self.inflight:
                self.slots.give()
            if self.fatal or self.should_stop():
                return

    # ---- one job -----------------------------------------------------------
    def _submit(self, row: JobRow, dep_output: str | None = None) -> None:
        attempt = row.attempts + 1
        payload = row.spec.payload()
        try:
            refs = list(row.spec.images)
            has_frame = bool(row.spec.chain and dep_output and Path(dep_output).is_file())
            if has_frame and not self.chain_ok(Path(dep_output)):  # type: ignore[arg-type]
                has_frame = False  # start fresh from the character photos, not from a drifted face
                self.log(f"↺ {row.job_id}: cảnh trước lệch mặt, bắt đầu lại từ ảnh nhân vật")
            if has_frame:
                clip = Path(dep_output)  # type: ignore[arg-type]
                frame = self.clips_dir.parent / "frames" / f"{row.spec.after}.jpg"
                if not frame.is_file() or frame.stat().st_mtime < clip.stat().st_mtime:
                    last_frame(clip, frame)  # the previous scene may have been re-rendered since
                refs.insert(0, str(frame))
            prompt = self._prompt(row)
            has_tail = False
            if has_frame and "⟪" in prompt and len(refs) < 10:   # film asks for the previous scene's last seconds too
                tail = self.clips_dir.parent / "frames" / f"{row.spec.after}.tail.mp4"
                try:
                    if not tail.is_file():
                        tail_clip(Path(dep_output), tail)  # type: ignore[arg-type]
                    refs.append(str(tail))   # last reference = the last video token in the prompt
                    has_tail = True
                except FactoryError as exc:
                    self.log(f"… {row.job_id}: không cắt được đuôi cảnh trước, chỉ nối khung cuối ({exc})")
            payload["prompt"] = continuity_prompt(prompt, has_frame, has_tail)
            self.sent[row.job_id] = prompt
            if refs:
                payload["images"] = [reference_for_api(p, self.refs_dir) for p in refs[:10]]  # muse2api: max 10 references
        except (OSError, ValueError, FactoryError) as exc:
            self._fail(row, str(exc))
            return
        try:
            remote_id = self.client.create_video(payload)
        except ApiError as exc:
            self._on_error(row, str(exc), attempt, server_down=exc.status == 0)
            return
        self.store.mark_running(self.batch, row.job_id, remote_id, attempt)
        row.remote_id, row.attempts, row.submitted_at = remote_id, attempt, self.clock()
        self.inflight[row.job_id] = row
        self.log(f"→ {row.job_id}: đã gửi (lần {attempt}) — {row.spec.prompt[:60]}")

    def _prompt(self, row: JobRow) -> str:
        """The spec prompt, or a softened rewrite when Muse refused the last try (gentler each time).
        A prompt Muse refused in an earlier run goes out as the rewrite it finally accepted then."""
        if not is_refusal(row.error):
            fix = self._recall(row.spec.prompt)
            if fix and not row.attempts:
                self.log(f"✎ {row.job_id}: bộ não nhớ Muse từng từ chối mô tả này, gửi luôn bản viết lại đã được nhận")
            return fix or row.spec.prompt
        if text_only(row.error) and (row.job_id not in self.insisted or row.attempts <= 1):
            self.insisted.add(row.job_id)   # a chatty reply, not a "no": same prompt, told to just make it
            return insist(row.spec.prompt)
        level = max(1, row.attempts - (1 if row.job_id in self.insisted else 0))
        key = (row.job_id, row.spec.prompt, level)   # cached so resends after network errors reuse it
        if key not in self.softened:
            chat = getattr(self.client, "chat", None)
            self.softened[key] = soften(row.spec.prompt, level, chat)
        return self.softened[key]

    def _poll(self, row: JobRow) -> None:
        try:
            task = self.client.get_video(row.remote_id or "")
        except ApiError as exc:
            if exc.status == 404:  # server restarted and forgot the task
                self._on_error(row, "server mất task (đã khởi động lại?)", row.attempts,
                               count=False)
            elif exc.status == 0:
                self.log(f"… server không phản hồi, chờ: {exc}")
            else:
                self._on_error(row, str(exc), row.attempts)
            return

        status = str(task.get("status") or "")
        elapsed = self.clock() - row.submitted_at if row.submitted_at else 0.0
        queued = task.get("queue_elapsed")
        running = elapsed - (float(queued) if isinstance(queued, (int, float)) else 0.0)
        if status == "completed":
            self._collect(row, task)
        elif status == "failed":
            error = str(task.get("error") or "Muse báo lỗi không rõ")
            self._on_error(row, error, row.attempts, count=not is_busy(error))
        elif status == "queued":
            # still waiting for a free account on the server: re-sending would only queue a duplicate,
            # and it is not this job's attempt; muse2api fails it after its own queue timeout
            if elapsed > self.s.job_timeout + QUEUE_LIMIT:
                self._on_error(row, f"nằm hàng đợi server quá {int(elapsed // 60)} phút", row.attempts, count=False)
        elif running > self.s.job_timeout:
            self._on_error(row, f"quá {int(self.s.job_timeout)}s chưa xong", row.attempts)

    def _collect(self, row: JobRow, task: dict) -> None:
        result = task.get("result") if isinstance(task.get("result"), dict) else {}
        url = task.get("url") or result.get("url")
        if not url:
            self._on_error(row, "task xong nhưng không có link video", row.attempts)
            return
        dest = self.clips_dir / f"{row.job_id}.mp4"
        try:
            self.client.download(str(url), dest)
        except ApiError as exc:
            if exc.status in (0, 500, 502, 503):
                self.log(f"… {row.job_id}: tải chưa được, thử lại vòng sau ({exc})")
                return
            self._on_error(row, str(exc), row.attempts)
            return
        try:
            if twin := duplicate_of(dest, row.job_id):
                raise ValueError(f"trùng hệt file của {twin} (Muse trả nhầm video của cảnh khác)")
            info = self.verify(dest)
            if info.seconds < self.s.min_video_seconds:
                raise ValueError(f"video chỉ dài {info.seconds:.1f}s")
        except ValueError as exc:
            dest.unlink(missing_ok=True)
            self._on_error(row, f"video tải về hỏng: {exc}", row.attempts)
            return
        self.store.mark_done(self.batch, row.job_id, str(dest), info.seconds)
        self._remember("done", row)
        self._drop(row.job_id)
        self.log(f"✓ {row.job_id}: {info.seconds:.1f}s {info.width}x{info.height} → {dest.name}")

    # ---- errors ------------------------------------------------------------
    def _on_error(self, row: JobRow, message: str, attempt: int,
                  count: bool = True, server_down: bool = False) -> None:
        if row.job_id in self.inflight:   # a render that ran on Muse and failed: account time lost
            self._remember("fail", row, message)
        self._drop(row.job_id)
        now = self.clock()
        kept = attempt - 1  # attempt count that does NOT charge this try
        if server_down:
            self.pause_until = now + SERVER_DOWN_WAIT
            self.store.mark_retry(self.batch, row.job_id, message, self.pause_until, attempts=kept)
            self.log(f"! Server chưa chạy hoặc không kết nối được, chờ {int(SERVER_DOWN_WAIT)}s: {message}")
            return
        verdict = classify(message) if count else Verdict.RETRY
        if verdict is Verdict.FATAL:
            self.fatal = message
            self.store.mark_retry(self.batch, row.job_id, message, 0, attempts=kept)
            self.log(f"✗ DỪNG CẢ LÔ: {message}")
        elif verdict is Verdict.WAIT_QUOTA:
            wait = self.quota_wait(message)
            self.pause_until = now + wait
            self.store.mark_retry(self.batch, row.job_id, message, self.pause_until, attempts=kept)
            self.log(f"! Một tài khoản hết lượt: tạm nghỉ tài khoản đó, chạy tiếp bằng tài khoản khác sau "
                     f"{int(wait)} giây" if wait < self.s.quota_wait else
                     f"! Hết lượt/giới hạn — tạm nghỉ {int(wait // 60)} phút: {message}")
        elif verdict is Verdict.REJECTED and is_refusal(message) and attempt < self.s.max_attempts:
            # Muse refused the content: the next try sends a softened prompt (see _prompt)
            self.store.mark_retry(self.batch, row.job_id, message, now, attempts=attempt)
            self.log(f"↻ {row.job_id}: Muse trả lời bằng chữ thay vì video, gửi lại đúng mô tả kèm lệnh tạo ngay"
                     if text_only(message) and row.job_id not in self.insisted else
                     f"✎ {row.job_id}: Muse từ chối nội dung, viết lại mô tả nhẹ hơn rồi gửi lại")
        elif verdict is Verdict.REJECTED:
            self._fail(row, message)
        elif not count:
            self.store.mark_retry(self.batch, row.job_id, message, now, attempts=kept)
            self.log(f"↻ {row.job_id}: gửi lại ({message})")
        elif attempt >= self.s.max_attempts:
            self._fail(row, f"{message} (đã thử {attempt} lần)")
        else:
            delay = min(self.s.retry_base_delay * 2 ** (attempt - 1), MAX_BACKOFF)
            self.store.mark_retry(self.batch, row.job_id, message, now + delay, attempts=attempt)
            self.log(f"↻ {row.job_id}: lỗi tạm, thử lại sau {int(delay)}s — {message}")

    # ---- memory ------------------------------------------------------------
    def _recall(self, prompt: str) -> str | None:
        try:
            return self.brain.fix_for(prompt) if self.brain else None
        except OSError:
            return None

    def _remember(self, kind: str, row: JobRow, why: str = "") -> None:
        if not self.brain:
            return
        seconds = self.clock() - row.submitted_at if row.submitted_at else 0.0
        sent = self.sent.get(row.job_id, row.spec.prompt)
        try:
            if kind == "done":
                self.brain.done(row.spec.prompt, sent, seconds, healed=sent != row.spec.prompt)
            else:
                self.brain.note("fail", row.spec.prompt, seconds=seconds, why=why, sent=sent)
        except OSError as exc:   # memory is a bonus: never stop a render for it
            self.log(f"… không ghi được bộ não: {exc}")

    def _drop(self, job_id: str) -> None:
        if self.inflight.pop(job_id, None) is not None:
            self.slots.give()

    def _fail(self, row: JobRow, message: str) -> None:
        self._drop(row.job_id)
        self.store.mark_failed(self.batch, row.job_id, message)
        self.log(f"✗ {row.job_id}: BỎ — {message}")


# ---- after the batch -------------------------------------------------------
def join_groups(settings: Settings, store: Store, batch: str, log: Log = print,
                loudnorm: bool = True) -> list[Path]:
    groups: dict[str, list[JobRow]] = defaultdict(list)
    for row in store.rows(batch):
        if row.spec.group:
            groups[row.spec.group].append(row)
    made: list[Path] = []
    final_dir = batch_dir(settings, batch) / "final"
    for name, rows in sorted(groups.items()):
        missing = [r.job_id for r in rows if r.status != DONE or not r.output]
        if missing:
            log(f"– Nhóm {name}: chưa đủ clip ({', '.join(missing)}), bỏ qua nối")
            continue
        rows.sort(key=lambda r: (r.spec.order, r.job_id))
        clips = [Path(r.output) for r in rows if r.output]
        dest = final_dir / f"{name}.mp4"
        if dest.is_file() and dest.stat().st_mtime >= max(c.stat().st_mtime for c in clips):
            made.append(dest)
            continue
        chained = ["seamless" if r.spec.chain else "cut" for r in rows[1:]]
        join_clips(clips, dest, rows[0].spec.aspect, loudnorm=loudnorm,
                   joins=chained if "seamless" in chained else None)
        log(f"★ Nhóm {name}: nối {len(clips)} clip → {dest}")
        made.append(dest)
    return made


def write_report(settings: Settings, store: Store, batch: str) -> Path:
    path = batch_dir(settings, batch) / "report.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "trang_thai", "so_lan", "giay", "file", "nhom", "loi", "prompt"])
        for r in store.rows(batch):
            w.writerow([r.job_id, r.status, r.attempts,
                        f"{r.seconds:.1f}" if r.seconds else "", r.output or "",
                        r.spec.group, r.error or "", r.spec.prompt])
    return path
