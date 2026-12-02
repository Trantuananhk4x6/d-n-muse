"""Park only the Muse account that ran out of video quota, keep rendering on the others.

Before: one account's "hết lượt tạo video trong 24 giờ" paused every batch for `quota_wait`
(30 min) although the other accounts still had quota. Now the guard switches that account off
in muse2api (PATCH enabled=false) until its 24 h window has passed, switches it back on by
itself, and tells the runner to retry in a minute on the remaining accounts. Parked accounts
live in output/tam-nghi.json so a restart still wakes them.
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Callable

from .client import ApiError, MuseClient
from .errors import REGION_RE
from .jsonfile import read_json, write_json

RECHECK = 60.0              # retry this soon while another account still has quota
DAILY = 24 * 3600.0
UNKNOWN_PARK = 3 * 3600.0   # out of quota but no "24 giờ" hint (weekly limit...): look again later


class QuotaGuard:
    def __init__(self, client: MuseClient, path: Path, health: Callable[[dict, float], dict],
                 default_wait: float = 1800.0, clock: Callable[[], float] = time.time):
        self.client = client
        self.path = path
        self.health = health
        self.default_wait = default_wait
        self.clock = clock
        self.lock = threading.Lock()
        self.woke: dict[str, float] = {}   # account id -> when it was switched back on

    def parked(self) -> dict[str, float]:
        """account id -> when it is switched back on."""
        try:
            data = read_json(self.path)
        except (OSError, ValueError):
            return {}
        return {str(k): float(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def _save(self, parked: dict[str, float]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self.path, parked, indent=None)

    def _enable(self, aid: str, on: bool) -> bool:
        try:
            self.client.set_account_enabled(aid, on)
        except ApiError as exc:
            return exc.status == 404          # deleted meanwhile: nothing left to switch
        return True

    def wake(self) -> list[str]:
        """Switch back on every parked account whose time has come. Cheap when none is parked."""
        with self.lock:
            parked = self.parked()
            now = self.clock()
            woke = [aid for aid, until in parked.items() if until <= now and self._enable(aid, True)]
            self.woke.update({aid: now for aid in woke})
            if woke:
                self._save({a: u for a, u in parked.items() if a not in woke})
            return woke

    def sweep(self) -> float:
        """Park accounts whose latest task hit the quota, wake expired ones, and return how long
        a batch should wait: a minute while any account can still render, else until the first
        parked account comes back (at most default_wait)."""
        self.wake()
        with self.lock:
            try:
                accounts = self.client.accounts().get("accounts") or []
            except ApiError:
                return self.default_wait
            now = self.clock()
            parked = self.parked()
            live = 0
            for a in accounts:
                aid = str(a.get("id") or "")
                if aid in parked and a.get("enabled", True):
                    parked.pop(aid)               # switched back on by hand: the user decides
                    self.woke[aid] = now
                elif aid in parked and self.health({**a, "enabled": True}, now)["state"] != "limit":
                    if self._enable(aid, True):   # its note no longer says "out of quota" (a misread
                        parked.pop(aid)           # note parked it): render with it again right away
                        self.woke[aid] = now
                        a = {**a, "enabled": True}
                if not aid or aid in parked or not a.get("enabled", True):
                    continue
                state = self.health(a, now)["state"]
                if state == "limit" and float(a.get("checked_at") or 0) <= self.woke.get(aid, 0):
                    state = "ok"                  # that note predates the wake-up: give it a real try
                if state == "limit":
                    if self._enable(aid, False):
                        parked[aid] = self._until(a, now)
                elif state in ("ok", "warn"):
                    live += 1
            self._save(parked)
            if live:
                return RECHECK
            if parked:
                return max(RECHECK, min(self.default_wait, min(parked.values()) - now))
            return self.default_wait

    @staticmethod
    def _until(account: dict, now: float) -> float:
        note = str(account.get("note") or "")
        checked = float(account.get("checked_at") or now)
        if REGION_RE.search(note):            # the account may not make videos here: a lasting limit
            return now + DAILY
        if re.search(r"24\s*(giờ|h|hours?|小时)", note):
            return max(now + RECHECK, checked + DAILY)
        return now + UNKNOWN_PARK
