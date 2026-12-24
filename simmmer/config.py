"""Settings from environment variables (and an optional .env file in the working directory).

Secrets (tokens, keys, passwords) are read from the environment only; never commit them.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path: Path | None = None) -> None:
    """Minimal .env loader: KEY=VALUE lines, # comments. Existing env vars win.
    SIMMMER_ENV_FILE picks another file, e.g. .env.render to run commands on the hosted database."""
    path = path or Path(os.environ.get("SIMMMER_ENV_FILE") or ".env")
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def _env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    database_url: str
    tz: str
    icon_model: str
    scoreboard_dir: str
    admin_token: str | None
    media_dir: str = "out/media"
    voice_dir: str = "voice"              # recorded phrase clips: voice/<lang>/<clip>.wav
    outbox_dir: str = "out/outbox"
    backup_dir: str = "out/backups"
    backup_keep_days: int = 14
    # Correction of the public ICON forecast: "none" or "lightgbm"
    corrector: str = "none"
    correction_dir: str = "models/area"
    # Messaging: "assisted" (team forwards by hand) or "whatsapp_cloud"
    channel: str = "assisted"
    contact_key: str | None = None
    whatsapp_token: str | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_app_secret: str | None = None
    whatsapp_verify_token: str | None = None
    whatsapp_api_version: str = "v23.0"
    whatsapp_plan_template: str = "heat_plan"
    whatsapp_followup_template: str = "heat_plan_followup"
    # Team alerts: optional JSON webhook (Slack/Discord/Teams-compatible "text" payload)
    alert_webhook_url: str | None = None
    # Optional Google OAuth credentials for the supervisor portal (/portal/google)
    google_client_id: str | None = None
    google_client_secret: str | None = None
    # Ingest rate limit per device
    ingest_max_per_minute: int = 30
    # One-process hosting (free web hosts): `serve` also runs the scheduler and shows the public
    # scoreboard at /scoreboard. Local files may vanish at any restart, so none are relied on.
    single_process: bool = False
    # Hours of minute data the hourly job re-reads. The 16:30 job always re-reads 48 h.
    qc_lookback_hours: int = 48


def get_settings() -> Settings:
    _load_dotenv()
    return Settings(
        database_url=_env("SIMMMER_DATABASE_URL", "sqlite:///simmmer.db"),
        tz=_env("SIMMMER_TZ", "Asia/Kolkata"),
        icon_model=_env("SIMMMER_ICON_MODEL", "icon_global"),
        scoreboard_dir=_env("SIMMMER_SCOREBOARD_DIR", "out/scoreboard"),
        admin_token=_env("SIMMMER_ADMIN_TOKEN"),
        media_dir=_env("SIMMMER_MEDIA_DIR", "out/media"),
        voice_dir=_env("SIMMMER_VOICE_DIR", "voice"),
        outbox_dir=_env("SIMMMER_OUTBOX_DIR", "out/outbox"),
        backup_dir=_env("SIMMMER_BACKUP_DIR", "out/backups"),
        backup_keep_days=int(_env("SIMMMER_BACKUP_KEEP_DAYS", "14")),
        corrector=_env("SIMMMER_CORRECTOR", "none"),
        correction_dir=_env("SIMMMER_CORRECTION_DIR", "models/area"),
        channel=_env("SIMMMER_CHANNEL", "assisted"),
        contact_key=_env("SIMMMER_CONTACT_KEY"),
        whatsapp_token=_env("WHATSAPP_TOKEN"),
        whatsapp_phone_number_id=_env("WHATSAPP_PHONE_NUMBER_ID"),
        whatsapp_app_secret=_env("WHATSAPP_APP_SECRET"),
        whatsapp_verify_token=_env("WHATSAPP_VERIFY_TOKEN"),
        whatsapp_api_version=_env("WHATSAPP_API_VERSION", "v23.0"),
        whatsapp_plan_template=_env("WHATSAPP_PLAN_TEMPLATE", "heat_plan"),
        whatsapp_followup_template=_env("WHATSAPP_FOLLOWUP_TEMPLATE", "heat_plan_followup"),
        alert_webhook_url=_env("SIMMMER_ALERT_WEBHOOK_URL"),
        google_client_id=_env("GOOGLE_CLIENT_ID"),
        google_client_secret=_env("GOOGLE_CLIENT_SECRET"),
        ingest_max_per_minute=int(_env("SIMMMER_INGEST_MAX_PER_MINUTE", "30")),
        single_process=_env("SIMMMER_SINGLE_PROCESS", "0").lower() in ("1", "true", "yes"),
        qc_lookback_hours=int(_env("SIMMMER_QC_LOOKBACK_HOURS", "48")),
    )
