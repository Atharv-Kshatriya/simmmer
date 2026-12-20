"""Settings from environment variables (and an optional .env file in the working directory)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env loader: KEY=VALUE lines, # comments. Existing env vars win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str
    tz: str
    icon_model: str
    scoreboard_dir: str
    admin_token: str | None


def get_settings() -> Settings:
    _load_dotenv()
    return Settings(
        database_url=os.environ.get("SIMMMER_DATABASE_URL", "sqlite:///simmmer.db"),
        tz=os.environ.get("SIMMMER_TZ", "Asia/Kolkata"),
        icon_model=os.environ.get("SIMMMER_ICON_MODEL", "icon_global"),
        scoreboard_dir=os.environ.get("SIMMMER_SCOREBOARD_DIR", "out/scoreboard"),
        admin_token=os.environ.get("SIMMMER_ADMIN_TOKEN") or None,
    )
