"""Atomic JSON writes that survive Windows file locking.

On Windows `os.replace` fails with PermissionError while another thread has the target
open for reading (the web UI polls film/character JSON every few seconds). Retry briefly
instead of losing the write.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path


def write_json(path: Path, data: object, indent: int | None = 1, tries: int = 40) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(3)}.tmp")  # unique: writers never collide
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
    for attempt in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == tries - 1:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.025 * (attempt + 1))


def read_json(path: Path, tries: int = 20) -> object:
    """Read, retrying briefly if a writer is swapping the file in (Windows)."""
    for attempt in range(tries):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.02 * (attempt + 1))
    raise PermissionError(path)
