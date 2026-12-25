"""Konfiguration des Gateways - alles über Umgebungsvariablen."""
from __future__ import annotations

import os
import re
from pathlib import Path

ACCOUNT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def data_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "/data"))


def gateway_tokens() -> list[str]:
    """Erlaubte Client-Tokens. Entweder einzeln in GATEWAY_TOKEN oder kommagetrennt in GATEWAY_TOKENS."""
    raw = ",".join((os.getenv("GATEWAY_TOKEN", ""), os.getenv("GATEWAY_TOKENS", "")))
    return [t.strip() for t in raw.split(",") if t.strip()]


def default_accounts() -> list[str]:
    return [a.strip().lower() for a in os.getenv("ACCOUNTS", "default").split(",") if a.strip()]


def http_timeout() -> float:
    """Zeitlimit für Garmin-Anfragen in Sekunden (Standard 30)."""
    raw = os.getenv("GARMIN_HTTP_TIMEOUT", "30")
    try:
        value = float(raw)
        return value if value > 0 else 30.0
    except ValueError:
        return 30.0
