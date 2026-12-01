"""Load settings: defaults < config.toml < .env < environment variables."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, fields, replace
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    server: str = "http://127.0.0.1:18610"
    api_key: str = ""
    max_inflight: int = 2          # jobs in flight at once; ~= number of healthy accounts
    jobs_per_account: int = 1      # videos one Muse account renders at once (backend/boot_multi.py)
    poll_interval: float = 10.0    # seconds between status polls
    max_attempts: int = 3          # tries per job for temporary errors
    retry_base_delay: float = 60.0  # backoff: base * 2^(attempt-1), max 15 minutes
    quota_wait: float = 1800.0     # pause after "out of quota" before trying again
    job_timeout: float = 1800.0    # give up polling a remote task after this long
    default_aspect: str = "9:16"
    default_duration: int = 10
    min_video_seconds: float = 1.0
    output_dir: Path = PROJECT_ROOT / "output"
    db_path: Path = PROJECT_ROOT / "output" / "factory.db"


def _read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def _coerce(name: str, value: object) -> object:
    kinds = {f.name: f.type for f in fields(Settings)}
    kind = kinds[name]
    if kind == "Path":
        path = Path(str(value))
        return path if path.is_absolute() else PROJECT_ROOT / path
    if kind == "int":
        return int(value)  # type: ignore[arg-type]
    if kind == "float":
        return float(value)  # type: ignore[arg-type]
    return str(value)


def load_settings(root: Path = PROJECT_ROOT, **overrides: object) -> Settings:
    values: dict[str, object] = {}
    toml_path = root / "config.toml"
    if toml_path.is_file():
        with toml_path.open("rb") as fh:
            values.update(tomllib.load(fh).get("factory", {}))

    env = {**_read_dotenv(root / ".env"), **os.environ}
    if env.get("MUSE2API_KEY"):
        values["api_key"] = env["MUSE2API_KEY"]
    if env.get("MUSE2API_PORT") and "server" not in values:
        values["server"] = f"http://127.0.0.1:{env['MUSE2API_PORT']}"
    if env.get("MUSE2API_JOBS_PER_ACCOUNT") and "jobs_per_account" not in values:
        values["jobs_per_account"] = max(1, int(env["MUSE2API_JOBS_PER_ACCOUNT"]))
    if env.get("MUSE_FACTORY_SERVER"):
        values["server"] = env["MUSE_FACTORY_SERVER"]

    values.update({k: v for k, v in overrides.items() if v is not None})
    known = {f.name for f in fields(Settings)}
    unknown = set(values) - known
    if unknown:
        raise ValueError(f"config.toml có khoá lạ: {', '.join(sorted(unknown))}")
    settings = replace(Settings(), **{k: _coerce(k, v) for k, v in values.items()})
    if "db_path" not in values and "output_dir" in values:
        settings = replace(settings, db_path=settings.output_dir / "factory.db")
    return settings
