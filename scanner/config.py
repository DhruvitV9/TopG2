"""Settings. Secrets come only from environment variables (or a local .env file)."""

from __future__ import annotations

import os
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parent.parent

SESSION_OPEN = time(9, 15)
ORB_END = time(10, 0)
SIGNAL_START = time(10, 0)
SIGNAL_END = time(11, 40)
SESSION_CLOSE = time(15, 30)


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Tiny .env loader for local runs; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def token() -> str:
    load_dotenv()
    return os.environ.get("UPSTOX_ANALYTICS_TOKEN", "").strip()


def ten_minute_window_start() -> time:
    """Start of the 10-minute window that defines 10M High / 10M Low.

    Default 09:15 (the 09:15-09:25 window). Override with TEN_M_START=HH:MM.
    """
    load_dotenv()
    raw = os.environ.get("TEN_M_START", "").strip() or "09:15"
    try:
        hour, minute = (int(part) for part in raw.split(":"))
        value = time(hour, minute)
    except ValueError as exc:
        raise ValueError("TEN_M_START must look like HH:MM, e.g. 09:15") from exc
    if value.minute % 5 or not (SESSION_OPEN <= value <= time(11, 25)):
        raise ValueError("TEN_M_START must be a 5-minute boundary from 09:15 to 11:25")
    return value
