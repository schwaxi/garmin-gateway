"""Offizielle Garmin Connect Personal API - nur lesen, Authentifizierung mit API-Key.

Nutzt die offizielle Referenzbibliothek von Garmin:
https://github.com/garmin/connect-personal-api-python (Apache-2.0)
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import Any

import requests
from garmin_personal_api import GarminPersonalApiClient, HttpError, PersonalApiAuthenticator
from garmin_personal_api.errors import GarminPersonalApiError

from . import config
from .store import Store

log = logging.getLogger("gateway.personal")

_KEY_REJECTED = (401, 403)
_STATUS_TTL = 60.0


class PersonalNotConfigured(RuntimeError):
    """Für dieses Konto ist kein Personal-API-Key hinterlegt."""


class PersonalError(RuntimeError):
    """Fehler der Personal API (bereits in eine verständliche Meldung übersetzt)."""

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


class PersonalBackend:
    def __init__(self, store: Store) -> None:
        self.store = store
        self._status_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ Token / Fehler
    def _obtain(self, account: str, key: str, force_refresh: bool):
        session = requests.Session()
        try:
            auth = PersonalApiAuthenticator(
                timeout=config.http_timeout(),
                session=session,
                bearer_token_cache_file=self.store.personal_token_file(account),
            )
            return auth.obtain_token(key, force_refresh=force_refresh), session
        except HttpError as e:
            session.close()
            if e.status_code in _KEY_REJECTED:
                raise PersonalError(
                    "Garmin lehnt den Personal-API-Key ab. Bitte in Garmin Connect einen neuen Key erzeugen "
                    "und im Gateway hinterlegen.", 401) from e
            if e.status_code == 429:
                raise PersonalError("Garmin Personal API meldet zu viele Anfragen (429).", 429) from e
            raise PersonalError(f"Garmin Personal API antwortet mit Fehler {e.status_code}.", 502) from e
        except GarminPersonalApiError as e:
            session.close()
            raise PersonalError(f"Unerwartete Antwort der Garmin Personal API: {e}", 502) from e
        except requests.RequestException as e:
            session.close()
            raise PersonalError(f"Garmin Personal API nicht erreichbar: {e}", 502) from e

    def _client(self, account: str, force_refresh: bool = False) -> GarminPersonalApiClient:
        key = self.store.personal_key(account)
        if not key:
            raise PersonalNotConfigured("Kein Personal-API-Key hinterlegt.")
        token, session = self._obtain(account, key, force_refresh)
        try:
            return GarminPersonalApiClient(token.access_token, timeout=config.http_timeout(), session=session)
        except Exception:
            session.close()
            raise

    def _call(self, account: str, fn):
        """GET über die Personal API; bei abgelehntem Token einmal mit frischem Token erneut."""
        force = False
        for attempt in range(2):
            client = self._client(account, force_refresh=force)
            try:
                return fn(client)
            except HttpError as e:
                if e.status_code in _KEY_REJECTED and attempt == 0:
                    force = True
                    continue
                if e.status_code == 429:
                    raise PersonalError("Garmin Personal API meldet zu viele Anfragen (429).", 429) from e
                raise PersonalError(f"Garmin Personal API antwortet mit Fehler {e.status_code}.", 502) from e
            except requests.RequestException as e:
                raise PersonalError(f"Garmin Personal API nicht erreichbar: {e}", 502) from e
            finally:
                client.close()

    # ------------------------------------------------------------ Status
    def invalidate(self, account: str) -> None:
        with self._lock:
            self._status_cache.pop(account, None)

    def status(self, account: str) -> dict[str, Any]:
        """Zustand des Personal-API-Keys. Wirft nie; Fehler stehen in "message"."""
        info = self.store.personal_key_info(account)
        if not info["configured"]:
            return {**info, "ok": False, "message": "Kein Personal-API-Key hinterlegt.", "token_expires_at": None}
        now = time.time()
        with self._lock:
            cached = self._status_cache.get(account)
            if cached and now - cached[0] < _STATUS_TTL and cached[1].get("hint") == info["hint"]:
                return cached[1]
        try:
            key = self.store.personal_key(account) or ""
            token, session = self._obtain(account, key, force_refresh=False)
            session.close()
            result = {**info, "ok": True, "message": "", "token_expires_at": _iso(token.expires_at)}
        except PersonalError as e:
            result = {**info, "ok": False, "message": str(e), "token_expires_at": None}
        except Exception as e:  # noqa: BLE001
            log.exception("Status der Personal API fehlgeschlagen")
            result = {**info, "ok": False, "message": f"Status nicht abrufbar: {e}", "token_expires_at": None}
        with self._lock:
            self._status_cache[account] = (now, result)
        return result

    def validate_key(self, account: str, key: str) -> dict[str, Any]:
        """Key durch Tauschen eines Tokens prüfen (ohne ihn zu speichern)."""
        token, session = self._obtain(account, key, force_refresh=True)
        session.close()
        return {"token_expires_at": _iso(token.expires_at)}

    # ------------------------------------------------------------ Lesen
    def activities(self, account: str, *, start: int = 0, limit: int = 50,
                   start_date: str | None = None, end_date: str | None = None,
                   activity_type: str | None = None, activity_sub_type: str | None = None) -> list[dict]:
        data = self._call(account, lambda c: c.search_activities(
            start=start, limit=limit, start_date=start_date, end_date=end_date,
            activity_type=activity_type, activity_sub_type=activity_sub_type))
        return data if isinstance(data, list) else []

    def activity_types(self, account: str) -> Any:
        return self._call(account, lambda c: c.get_activity_types())

    def weights(self, account: str, start_date: str, end_date: str) -> Any:
        return self._call(account, lambda c: c.get_weight_measurements(start_date, end_date))
