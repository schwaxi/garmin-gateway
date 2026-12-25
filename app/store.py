"""Konten, Zugangsdaten und Einstellungen unter DATA_DIR.

Ablage:
  /data/accounts.json                 Konten inkl. Personal-API-Key (Datei mit Rechten 600)
  /data/accounts/<konto>/garmin-tokens/   Tokens des python-garminconnect-Logins
  /data/accounts/<konto>/personal-token.json  zwischengespeicherter Bearer-Token der Personal API
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config

READ_BACKENDS = ("auto", "personal", "python")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, base: Path | None = None) -> None:
        self.base = Path(base) if base else config.data_dir()
        self._lock = threading.RLock()
        self._accounts: dict[str, dict[str, Any]] = {}
        self._load()

    @property
    def file(self) -> Path:
        return self.base / "accounts.json"

    def _load(self) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        try:
            raw = json.loads(self.file.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            raw = {}
        accounts = raw.get("accounts") if isinstance(raw, dict) else None
        self._accounts = accounts if isinstance(accounts, dict) else {}

    def _save(self) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"accounts": self._accounts}, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.file)

    # ------------------------------------------------------------ Konten
    def valid_name(self, name: str) -> bool:
        return bool(config.ACCOUNT_RE.match(name or ""))

    def ensure(self, name: str) -> dict[str, Any]:
        with self._lock:
            if name not in self._accounts:
                self._accounts[name] = {"created": _now()}
                self._save()
            return self._accounts[name]

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._accounts)

    def get(self, name: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._accounts.get(name) or {})

    def account_dir(self, name: str) -> Path:
        d = self.base / "accounts" / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    def token_dir(self, name: str) -> Path:
        d = self.account_dir(name) / "garmin-tokens"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def personal_token_file(self, name: str) -> Path:
        return self.account_dir(name) / "personal-token.json"

    # ------------------------------------------------------------ Personal-API-Key
    def has_personal_key(self, name: str) -> bool:
        return bool(self.get(name).get("personal_api_key"))

    def personal_key(self, name: str) -> str | None:
        key = self.get(name).get("personal_api_key")
        return str(key) if key else None

    def personal_key_info(self, name: str) -> dict[str, Any]:
        acc = self.get(name)
        key = str(acc.get("personal_api_key") or "")
        return {"configured": bool(key), "hint": key[-4:] if key else None,
                "set_at": acc.get("personal_api_key_set_at")}

    def set_personal_key(self, name: str, key: str) -> None:
        with self._lock:
            acc = self.ensure(name)
            acc["personal_api_key"] = key
            acc["personal_api_key_set_at"] = _now()
            self._save()

    def delete_personal_key(self, name: str) -> None:
        with self._lock:
            acc = self.ensure(name)
            acc.pop("personal_api_key", None)
            acc.pop("personal_api_key_set_at", None)
            self._save()
        try:
            self.personal_token_file(name).unlink()
        except FileNotFoundError:
            pass

    # ------------------------------------------------------------ Einstellungen
    def read_backend(self, name: str) -> str:
        mode = self.get(name).get("read_backend") or "auto"
        return mode if mode in READ_BACKENDS else "auto"

    def set_read_backend(self, name: str, mode: str) -> None:
        if mode not in READ_BACKENDS:
            raise ValueError("read_backend muss auto, personal oder python sein.")
        with self._lock:
            acc = self.ensure(name)
            acc["read_backend"] = mode
            self._save()
