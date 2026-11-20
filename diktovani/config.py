"""Konfigurace a cesty. Jediné místo pro výchozí hodnoty."""

from __future__ import annotations

import logging
import logging.handlers
import os
from dataclasses import dataclass, field
from pathlib import Path

HOME = Path.home()
APP_DIR = Path(os.environ.get("DIKTOVANI_HOME", HOME / "Library/Application Support/Diktovani"))
CONFIG_FILE = APP_DIR / "config.env"
LOG_DIR = Path(os.environ.get("DIKTOVANI_LOG_DIR", HOME / "Library/Logs/Diktovani"))
LOCK_FILE = APP_DIR / "app.lock"

APP_LABEL = "cz.diktovani.app"
WHISPER_LABEL = "cz.diktovani.whisper"

SAMPLE_RATE = 16000


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "ano", "on"}


def _float(value: str | None, default: float) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except ValueError:
        return default


@dataclass
class Config:
    gemini_api_key: str = ""
    live_model: str = "gemini-3.5-transcribe-live"
    flash_model: str = "gemini-3.5-flash-lite"
    whisper_model: str = "mlx-community/whisper-large-v3-turbo"
    whisper_port: int = 47321
    max_seconds: float = 300.0
    input_device: str = ""
    trailing_space: bool = True
    use_live: bool = True
    use_flash_fallback: bool = True
    start_sound: str = "Tink"
    stop_sound: str = "Pop"
    success_sound: str = "Glass"
    error_sound: str = "Basso"
    sounds: bool = True
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def has_gemini(self) -> bool:
        return bool(self.gemini_api_key)


def load_config(path: Path = CONFIG_FILE) -> Config:
    raw = _read_env_file(path)
    raw.update({k: v for k, v in os.environ.items() if k.startswith("DIKTOVANI_") or k == "GEMINI_API_KEY"})
    cfg = Config(
        gemini_api_key=raw.get("GEMINI_API_KEY", ""),
        live_model=raw.get("DIKTOVANI_LIVE_MODEL") or Config.live_model,
        flash_model=raw.get("DIKTOVANI_FLASH_MODEL") or raw.get("GEMINI_MODEL") or Config.flash_model,
        whisper_model=raw.get("DIKTOVANI_WHISPER_MODEL") or Config.whisper_model,
        whisper_port=int(_float(raw.get("DIKTOVANI_WHISPER_PORT"), Config.whisper_port)),
        max_seconds=_float(raw.get("DIKTOVANI_MAX_SECONDS"), Config.max_seconds),
        input_device=raw.get("DIKTOVANI_INPUT_DEVICE", ""),
        trailing_space=_bool(raw.get("DIKTOVANI_TRAILING_SPACE"), True),
        use_live=_bool(raw.get("DIKTOVANI_LIVE"), True),
        use_flash_fallback=_bool(raw.get("DIKTOVANI_FLASH_FALLBACK"), True),
        sounds=_bool(raw.get("DIKTOVANI_SOUNDS"), True),
    )
    return cfg


def setup_logging(name: str = "diktovani") -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / f"{name}.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    # Knihovny by jinak logovaly URL a detaily požadavků.
    for noisy in ("httpx", "httpcore", "websockets", "google_genai", "urllib3", "huggingface_hub"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logging.getLogger(name)
