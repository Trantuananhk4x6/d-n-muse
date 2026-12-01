"""JSON-on-disk store for characters and films (output/characters, output/films)."""

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path

from .config import Settings
from .jsonfile import read_json, write_json


def new_id() -> str:
    return time.strftime("%m%d") + secrets.token_hex(3)


class Library:
    def __init__(self, settings: Settings):
        self.root = settings.output_dir
        self.lock = threading.RLock()

    # ---- paths
    def char_dir(self, cid: str) -> Path:
        return self.root / "characters" / cid

    def film_dir(self, fid: str) -> Path:
        return self.root / "films" / fid

    @staticmethod
    def batch_name(fid: str) -> str:
        return f"phim-{fid}"

    # ---- generic json
    def _read(self, path: Path) -> dict:
        try:
            return read_json(path)  # type: ignore[return-value]
        except FileNotFoundError:
            raise LookupError(path.parent.name) from None

    def _write(self, path: Path, data: dict) -> None:
        write_json(path, data)

    def _list(self, folder: str, name: str) -> list[dict]:
        items = []
        for path in sorted((self.root / folder).glob(f"*/{name}")):
            try:
                items.append(read_json(path))
            except (OSError, ValueError):
                continue
        return sorted(items, key=lambda i: -i.get("created", 0))

    # ---- characters
    def characters(self) -> list[dict]:
        return self._list("characters", "character.json")

    def character(self, cid: str) -> dict:
        return self._read(self.char_dir(cid) / "character.json")

    def save_character(self, data: dict) -> dict:
        with self.lock:
            self._write(self.char_dir(data["id"]) / "character.json", data)
        return data

    def update_character(self, cid: str, **changes: object) -> dict:
        with self.lock:
            data = self.character(cid)
            data.update(changes)
            return self.save_character(data)

    # ---- films
    def films(self) -> list[dict]:
        return self._list("films", "film.json")

    def film(self, fid: str) -> dict:
        return self._read(self.film_dir(fid) / "film.json")

    def save_film(self, data: dict) -> dict:
        with self.lock:
            self._write(self.film_dir(data["id"]) / "film.json", data)
        return data

    def update_film(self, fid: str, **changes: object) -> dict:
        with self.lock:
            data = self.film(fid)
            data.update(changes)
            return self.save_film(data)
