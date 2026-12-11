"""Start muse2api with N parallel jobs per Muse account (upstream allows exactly one).

muse2api already renders every job in its own isolated Chromium context, but its
AccountPoolManager leases an account for the whole job, so one account = one video at a
time. This boot file swaps in a pool that lets each account take MUSE2API_JOBS_PER_ACCOUNT
generation jobs at once, then serves the unchanged app. The upstream repo stays untouched.

`busy_accounts` keeps its upstream meaning for everything else ("the account is doing
something"): account tests, proxy edits and the browser warm-up still only run on an idle
account and still block new jobs while they run.

    MUSE2API_JOBS_PER_ACCOUNT=2   (1 = upstream behaviour)
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time

# Docker copies this file into /app next to app.py; a native run (start-native.bat) keeps it beside
# the ./muse2api clone instead.
_HERE = os.path.dirname(os.path.abspath(__file__))
_APP_DIR = "/app" if os.path.isfile("/app/app.py") else os.path.join(_HERE, "muse2api")
sys.path.insert(0, _APP_DIR)

import uvicorn  # noqa: E402

import app as muse2api  # noqa: E402

PER_ACCOUNT = max(1, int(os.environ.get("MUSE2API_JOBS_PER_ACCOUNT", "1")))
# A job lease older than this was never released (a job thread died or hung): a video times out
# after MUSE2API_VIDEO_TIMEOUT (900 s) and a chat after 600 s, so 30 min is safely past any real job.
# Without this, leaked leases block every account and all new tasks sit "queued" forever.
LEASE_MAX = float(os.environ.get("MUSE2API_LEASE_MAX_SECONDS", "1800"))

# Some accounts are logged in fine but Meta has no video generation for them ("tính năng tạo video hiện
# không khả dụng cho tài khoản này ở khu vực của bạn ... giới hạn cố định"). They still draw pictures and
# chat, so they stay in the pool, but video jobs skip them. Learned from that answer, kept in data/.
NO_VIDEO_FILE = os.environ.get("MUSE2API_NO_VIDEO_FILE", "/app/data/no_video_accounts.json")
NO_VIDEO_TEXT = re.compile(r"không khả dụng cho tài khoản|không khả dụng ở khu vực|国家/地区不可用|所在(?:的)?地区不可用|"
                           r"not available (?:for|in) (?:this|your) (?:account|region|country)|"
                           r"unavailable in your (?:region|country)", re.I)
_job = threading.local()   # the kind ("video", "image", ...) of the job this thread is leasing for


def _load_no_video() -> set[str]:
    try:
        with open(NO_VIDEO_FILE, encoding="utf-8") as fh:
            return {str(a) for a in json.load(fh)}
    except (OSError, ValueError, TypeError):
        return set()


NO_VIDEO: set[str] = _load_no_video()


def mark_no_video(account_id: str) -> None:
    if account_id in NO_VIDEO:
        return
    NO_VIDEO.add(account_id)
    print(f"[boot_multi] account {account_id}: Meta has no video for it, pictures/chat only", flush=True)
    try:
        with open(NO_VIDEO_FILE, "w", encoding="utf-8") as fh:
            json.dump(sorted(NO_VIDEO), fh)
    except OSError:
        pass


class MultiJobPool(muse2api.AccountPoolManager):
    def __init__(self, store) -> None:
        super().__init__(store)
        self.jobs: dict[str, int] = {}   # generation leases per account
        self.solo: set[str] = set()      # exclusive leases (warm-up)
        self.since: dict[str, list[float]] = {}   # start time of each job lease per account

    def _expire(self) -> None:
        """Drop job leases held longer than LEASE_MAX (caller holds self.cond)."""
        now = time.monotonic()
        for aid, starts in list(self.since.items()):
            stale = [t for t in starts if now - t > LEASE_MAX]
            if not stale:
                continue
            self.since[aid] = [t for t in starts if now - t <= LEASE_MAX]
            left = max(0, self.jobs.get(aid, 0) - len(stale))
            print(f"[boot_multi] account {aid}: {len(stale)} job lease(s) older than {LEASE_MAX:.0f}s "
                  f"released (leaked)", flush=True)
            if left:
                self.jobs[aid] = left
            else:
                self.jobs.pop(aid, None)
                self.since.pop(aid, None)
                if aid not in self.solo:
                    self.busy_accounts.discard(aid)

    def _blocked(self, exclusive: bool) -> set[str]:
        """Accounts this lease may not take: any busy one for exclusive work; for a job,
        accounts held exclusively (warm-up / manual operation) or already at capacity."""
        if exclusive:
            return set(self.busy_accounts)
        full = {a for a in self.busy_accounts if not 0 < self.jobs.get(a, 0) < PER_ACCOUNT}
        return full | NO_VIDEO if getattr(_job, "kind", None) == "video" else full

    def acquire(self, account_id=None, preferred_id=None, rotate=True, force_rotate=False,
                timeout=60.0, record_use=True) -> dict:
        exclusive = not record_use  # only the browser warm-up leases without recording use
        deadline = None if timeout is None else time.monotonic() + timeout
        with self.cond:
            while True:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise muse2api.MuseGenerationError("等待空闲账号超时，当前所有账号均处于繁忙中")
                self._expire()
                blocked = self._blocked(exclusive)
                acc = None
                if account_id:
                    acc = self.store.get_account(account_id)
                    if not acc or not acc.get("enabled", True):
                        raise muse2api.MuseAuthError(f"指定账号 {account_id} 不存在或已禁用")
                    if account_id in blocked:
                        acc = None
                else:
                    # least-loaded first: an idle account beats a second job on a busy one
                    for limit in sorted({self.jobs.get(a, 0) for a in self.busy_accounts} | {0}):
                        skip = blocked | {a for a in self.busy_accounts if self.jobs.get(a, 0) > limit}
                        pref = preferred_id if preferred_id not in skip else None
                        acc = self.store.pick_account(preferred_id=pref, rotate=rotate,
                                                      force_rotate=force_rotate, exclude_ids=skip,
                                                      record_use=record_use)
                        if acc:
                            break
                if acc:
                    aid = acc["id"]
                    self.busy_accounts.add(aid)
                    if exclusive:
                        self.solo.add(aid)
                    else:
                        self.jobs[aid] = self.jobs.get(aid, 0) + 1
                        self.since.setdefault(aid, []).append(time.monotonic())
                    return acc
                live = [a for a in self.store.accounts if a.get("enabled", True) and a.get("cookies")]
                if not live:
                    raise muse2api.MuseAuthError("没有可用账号，请先在管理页面导入 cookie")
                self.cond.wait(timeout=0.5 if remaining is None else min(remaining, 0.5))

    def release(self, account_id) -> None:
        if not account_id:
            return
        with self.cond:
            if account_id in self.solo:
                self.solo.discard(account_id)
            elif self.jobs.get(account_id, 0) > 1:
                self.jobs[account_id] -= 1
                if self.since.get(account_id):
                    self.since[account_id].pop(0)      # the oldest lease ends first (good enough)
                self.cond.notify_all()
                return
            else:
                self.jobs.pop(account_id, None)
                self.since.pop(account_id, None)
            self.busy_accounts.discard(account_id)  # manual operations land here too
            self.cond.notify_all()


def _with_kind(run):
    """Wrap app._run_generation_locked: tell the pool what kind of job is leasing, and learn which
    account answered "no video here" so later video jobs go elsewhere."""
    def wrapped(prompt, kind, timeout, account_id=None, *args, **kwargs):
        used: list[str] = []
        report = kwargs.get("on_account")

        def track(aid, *more):
            used.append(aid)
            if report:
                report(aid, *more)
        kwargs["on_account"] = track
        _job.kind = kind
        try:
            return run(prompt, kind, timeout, account_id, *args, **kwargs)
        except Exception as exc:
            if kind == "video" and used and NO_VIDEO_TEXT.search(str(exc)):
                mark_no_video(used[-1])
            raise
        finally:
            _job.kind = None
    return wrapped


def _host_cookies(apply):
    """Since 2026-10-27 muse.ai keeps part of the session in host-only `__Host-hatch_*` cookies. Chromium
    rejects a `__Host-` cookie set with a domain, and upstream sets every cookie on (.)muse.ai, so those were
    silently dropped (idea from siri2moon/moonreel). Set them again bound to the URL instead."""
    def wrapped(self, page, cookies, expires=None):
        apply(self, page, cookies, expires)
        now = time.time()
        for name, value in (cookies or {}).items():
            if not (value and name.startswith("__Host-")):
                continue
            try:
                exp = float((expires or {}).get(name) or 0)
            except (TypeError, ValueError):
                exp = 0.0
            try:
                page.send("Network.setCookie", {"name": name, "value": value, "url": "https://muse.ai/",
                                                "path": "/", "secure": True,
                                                "expires": exp if exp > now + 3600 else now + 7 * 86400})
            except Exception:  # noqa: BLE001 - one bad cookie must not stop the page from opening
                pass
    return wrapped


from fastapi import Body, Depends, HTTPException  # noqa: E402


@muse2api.app.post("/x/accounts/{aid}/chat")
def chat_on_account(aid: str, payload: dict = Body(...), _=Depends(muse2api.auth)):
    """One chat turn on a chosen account (upstream always rotates). The Studio uses it to teach every account's
    Muse agent the factory's skill file, which lives on that account's own VM."""
    acc = muse2api.store.get_account(aid)
    if not acc or not acc.get("cookies"):
        raise HTTPException(404, "account not found")
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(400, "empty prompt")
    timeout = int(payload.get("timeout") or muse2api.CFG.chat_timeout)
    text = "".join(muse2api.safe_chat_stream(acc["cookies"], prompt, acc.get("cookies_exp"), timeout, account_id=aid))
    return {"account": aid, "text": text}


@muse2api.app.get("/x/no-video")
def no_video_accounts(_=Depends(muse2api.auth)):
    """Accounts Meta refuses video for (learned from its answers); they still draw pictures and chat."""
    return {"accounts": sorted(NO_VIDEO)}


@muse2api.app.post("/x/accounts/{aid}/video-ok")
def video_ok(aid: str, _=Depends(muse2api.auth)):
    """Give an account video jobs again (e.g. it got a proxy in a country where Muse makes videos)."""
    NO_VIDEO.discard(aid)
    try:
        with open(NO_VIDEO_FILE, "w", encoding="utf-8") as fh:
            json.dump(sorted(NO_VIDEO), fh)
    except OSError:
        pass
    return {"account": aid, "video": True}


import engine as _engine  # noqa: E402

_engine.MuseEngine._apply_cookies = _host_cookies(_engine.MuseEngine._apply_cookies)

if PER_ACCOUNT > 1:
    muse2api.ACCOUNT_POOL = MultiJobPool(muse2api.store)
    muse2api._run_generation_locked = _with_kind(muse2api._run_generation_locked)
    print(f"[boot_multi] {PER_ACCOUNT} parallel jobs per Muse account", flush=True)

if __name__ == "__main__":
    # Docker: 0.0.0.0 inside the container (compose publishes 127.0.0.1 only). Native: loopback only,
    # because /v1/media needs no key.
    uvicorn.run(muse2api.app, host=os.environ.get("MUSE2API_BIND", "0.0.0.0"),
                port=int(os.environ.get("MUSE2API_PORT", "18610")))
