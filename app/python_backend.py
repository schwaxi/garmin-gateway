"""Backend über python-garminconnect: sämtliche Schreibzugriffe und alles, was die Personal API nicht kann.

Die Anmeldung (inkl. MFA) wird pro Konto im Gateway gehalten; die Tokens liegen in
DATA_DIR/accounts/<konto>/garmin-tokens/.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any

from . import normalize
from .store import Store

log = logging.getLogger("gateway.python")


class NotLoggedIn(RuntimeError):
    """Das Konto ist im python-Backend nicht (mehr) angemeldet."""


class AccountState:
    def __init__(self) -> None:
        self.client: Any = None
        self.status = "logged_out"   # logged_out | mfa_required | ok | error
        self.message = "Noch nicht mit Garmin angemeldet."
        self.user = ""
        self.pending: tuple[Any, Any] | None = None
        self.lock = threading.RLock()

    def snapshot(self) -> dict[str, Any]:
        return {"status": self.status, "message": self.message, "user": self.user,
                "mfa_pending": self.pending is not None}


class PythonBackend:
    def __init__(self, store: Store) -> None:
        self.store = store
        self._states: dict[str, AccountState] = {}
        self._lock = threading.Lock()

    def _state(self, account: str) -> AccountState:
        with self._lock:
            return self._states.setdefault(account, AccountState())

    def state(self, account: str) -> dict[str, Any]:
        return self._state(account).snapshot()

    def token_dir(self, account: str) -> str:
        return str(self.store.token_dir(account))

    # ------------------------------------------------------------ Login
    def try_tokens(self, account: str) -> bool:
        st = self._state(account)
        with st.lock:
            if st.client is not None:
                return True
            from garminconnect import Garmin  # erst hier importieren, damit Tests ohne Netz/Login laufen

            token_file = os.path.join(self.token_dir(account), "garmin_tokens.json")
            if not os.path.exists(token_file):
                st.status, st.message = "logged_out", "Noch nicht mit Garmin angemeldet."
                return False
            try:
                g = Garmin()
                g.login(self.token_dir(account))
                self._set_ok(st, g)
                return True
            except Exception as e:  # noqa: BLE001
                log.warning("Login mit gespeicherten Tokens fehlgeschlagen (%s): %s", account, e)
                st.client, st.status = None, "logged_out"
                st.message = f"Gespeicherte Anmeldung ungültig: {e}"
                return False

    def login(self, account: str, email: str, password: str) -> dict[str, Any]:
        st = self._state(account)
        with st.lock:
            if not email or not password:
                st.status, st.message = "error", "E-Mail und Passwort angeben."
                return st.snapshot()
            from garminconnect import Garmin

            g = Garmin(email=email, password=password, return_on_mfa=True)
            try:
                result = g.login(self.token_dir(account))
            except Exception as e:  # noqa: BLE001
                st.status, st.message = "error", f"Anmeldung fehlgeschlagen: {e}"
                return st.snapshot()
            if isinstance(result, tuple) and result and result[0] == "needs_mfa":
                st.pending = (g, result[1])
                st.status, st.message = "mfa_required", "Bitte den Code aus der Garmin-Mail/App eingeben."
                return st.snapshot()
            self._persist(account, g)
            self._set_ok(st, g)
            return st.snapshot()

    def mfa(self, account: str, code: str) -> dict[str, Any]:
        st = self._state(account)
        with st.lock:
            if not st.pending:
                st.status, st.message = "error", "Kein Login wartet auf einen Code."
                return st.snapshot()
            g, client_state = st.pending
            try:
                g.resume_login(client_state, code.strip())
            except Exception as e:  # noqa: BLE001
                st.message = f"Code abgelehnt: {e}"
                return st.snapshot()
            st.pending = None
            self._persist(account, g)
            self._set_ok(st, g)
            return st.snapshot()

    def logout(self, account: str) -> dict[str, Any]:
        st = self._state(account)
        with st.lock:
            if st.client is not None:
                try:
                    st.client.logout(self.token_dir(account))
                except Exception:  # noqa: BLE001
                    pass
            st.client, st.status, st.pending = None, "logged_out", None
            st.message, st.user = "Abgemeldet.", ""
            return st.snapshot()

    def _set_ok(self, st: AccountState, g: Any) -> None:
        st.client, st.status, st.message = g, "ok", ""
        for attr in ("full_name", "display_name"):
            v = getattr(g, attr, None)
            if v:
                st.user = str(v)
                break

    def _persist(self, account: str, g: Any) -> None:
        """Tokens sichern, falls die Bibliothek das nach dem MFA-Login nicht selbst getan hat."""
        if os.path.exists(os.path.join(self.token_dir(account), "garmin_tokens.json")):
            return
        for obj in (g, getattr(g, "client", None), getattr(g, "garth", None)):
            for meth in ("dump", "save_tokens", "dump_tokens"):
                fn = getattr(obj, meth, None) if obj is not None else None
                if callable(fn):
                    try:
                        fn(self.token_dir(account))
                        log.info("Tokens für %s über %s.%s gespeichert", account, type(obj).__name__, meth)
                        return
                    except Exception:  # noqa: BLE001
                        continue
        log.warning("Tokens für %s konnten nicht gespeichert werden - nach einem Neustart ist ein neuer Login nötig.",
                    account)

    def _client(self, account: str) -> Any:
        st = self._state(account)
        if st.client is None and not self.try_tokens(account):
            raise NotLoggedIn(st.message or "Nicht bei Garmin angemeldet.")
        return st.client

    # ------------------------------------------------------------ Lesen
    def recent_activities(self, account: str, limit: int) -> list[dict]:
        c, out, page = self._client(account), [], 50
        while len(out) < limit:
            want = min(page, limit - len(out))
            batch = c.get_activities(len(out), want) or []
            if isinstance(batch, dict):
                batch = batch.get("activityList") or []
            out.extend(batch)
            if len(batch) < want:
                break  # keine weiteren Aktivitäten
        return out[:limit]

    def activities_by_date(self, account: str, start_date: str | None, end_date: str | None,
                           activity_type: str | None = None, sort_order: str | None = None) -> list[dict]:
        c = self._client(account)
        fn = getattr(c, "get_activities_by_date", None)
        if not callable(fn):
            raise RuntimeError("Diese garminconnect-Version kann keine Aktivitäten nach Datum laden.")
        try:
            acts = fn(start_date, end_date, activity_type, sort_order) or []
        except TypeError:
            acts = fn(start_date, end_date, activity_type) or []
        if not isinstance(acts, list):
            acts = []

        def key(a: dict) -> str:
            return str(a.get("startTimeGMT") or a.get("startTimeLocal") or "")

        return sorted((a for a in acts if isinstance(a, dict)), key=key, reverse=(sort_order or "desc").lower() != "asc")

    def activity_gear(self, account: str, activity_id: int) -> list[str]:
        c = self._client(account)
        for meth in ("get_activity_gear", "get_activity_gear_v2"):
            fn = getattr(c, meth, None)
            if not callable(fn):
                continue
            try:
                raw = fn(activity_id)
            except Exception as e:  # noqa: BLE001
                log.info("%s(%s) für %s fehlgeschlagen: %s", meth, activity_id, account, e)
                continue
            names = normalize.gear_names(raw)
            if names:
                return names
        return []

    def gear_list(self, account: str) -> list[str]:
        c = self._client(account)
        fn = getattr(c, "get_gear_list", None)
        if callable(fn):
            try:
                return normalize.gear_names(fn(0, 100))
            except Exception as e:  # noqa: BLE001
                log.info("get_gear_list für %s fehlgeschlagen: %s", account, e)
        return []

    def activity_types(self, account: str) -> list[dict[str, Any]]:
        return normalize.normalize_activity_types(self._client(account).get_activity_types())

    def body_composition(self, account: str, start_date: str, end_date: str) -> Any:
        return self._client(account).get_body_composition(start_date, end_date)

    # ------------------------------------------------------------ Schreiben
    def set_type(self, account: str, activity_id: int, type_key: str) -> None:
        t = next((t for t in self.activity_types(account) if t["typeKey"] == type_key), None)
        if t is None:
            raise ValueError(f"Sportart '{type_key}' gibt es bei Garmin nicht.")
        self._client(account).set_activity_type(str(activity_id), t["typeId"], t["typeKey"], t.get("parentTypeId"))

    def rename(self, account: str, activity_id: int, name: str) -> None:
        self._client(account).set_activity_name(activity_id, name)

    def set_description(self, account: str, activity_id: int, text: str) -> None:
        c = self._client(account)
        fn = getattr(c, "set_activity_description", None)
        if not callable(fn):
            raise RuntimeError("Diese garminconnect-Version kann keine Beschreibung setzen.")
        fn(activity_id, text)

    def add_body_composition(self, account: str, timestamp: str, values: dict[str, Any]) -> Any:
        return self._client(account).add_body_composition(timestamp=timestamp, **values)

    def delete_activity(self, account: str, activity_id: int) -> Any:
        c = self._client(account)
        fn = getattr(c, "delete_activity", None)
        if not callable(fn):
            raise RuntimeError("Diese garminconnect-Version kann keine Aktivitäten löschen.")
        return fn(str(activity_id))

    def import_activity(self, account: str, path: str, mode: str = "import") -> Any:
        """Datei hochladen: mode 'import' (ohne Weitergabe an Dritte) oder 'upload' (wie Garmin-Web-Import)."""
        c = self._client(account)
        name = "import_activity" if mode == "import" else "upload_activity"
        fn = getattr(c, name, None)
        if not callable(fn):
            raise RuntimeError(f"Diese garminconnect-Version kennt {name} nicht.")
        return fn(path)

    # ------------------------------------------------------------ Workouts & Kalender (Plan-Sync)
    def _method(self, account: str, name: str) -> Any:
        """Methode der garminconnect-Client-Instanz holen (klare Meldung, wenn sie fehlt)."""
        fn = getattr(self._client(account), name, None)
        if not callable(fn):
            raise RuntimeError(f"Diese garminconnect-Version kennt {name} nicht.")
        return fn

    def list_workouts(self, account: str, start: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        out = self._method(account, "get_workouts")(start, limit) or []
        return [w for w in out if isinstance(w, dict)]

    def get_workout(self, account: str, workout_id: int) -> dict[str, Any]:
        return self._method(account, "get_workout_by_id")(workout_id)

    def upload_workout(self, account: str, workout: dict[str, Any]) -> dict[str, Any]:
        return self._method(account, "upload_workout")(workout)

    def update_workout(self, account: str, workout_id: int, workout: dict[str, Any]) -> Any:
        """Workout in place ersetzen (ID bleibt, Termine bleiben gueltig)."""
        return self._method(account, "update_workout")(workout_id, workout)

    def delete_workout(self, account: str, workout_id: int) -> Any:
        return self._method(account, "delete_workout")(workout_id)

    def schedule_workout(self, account: str, workout_id: int, date: str) -> dict[str, Any]:
        return self._method(account, "schedule_workout")(workout_id, date)

    def unschedule_workout(self, account: str, schedule_id: int) -> Any:
        return self._method(account, "unschedule_workout")(schedule_id)

    def scheduled_workouts(self, account: str, start: str, end: str) -> list[dict[str, Any]]:
        out = self._method(account, "get_scheduled_workouts_by_period")(start, end) or []
        return [s for s in out if isinstance(s, dict)]

    def calendar_events(self, account: str, start: str, end: str) -> list[dict[str, Any]]:
        out = self._method(account, "get_calendar_events")(start, end) or []
        return [e for e in out if isinstance(e, dict)]

    def create_calendar_event(self, account: str, event: dict[str, Any]) -> dict[str, Any]:
        return self._method(account, "create_calendar_event")(event)

    def update_calendar_event(self, account: str, event_id: int, event: dict[str, Any]) -> Any:
        return self._method(account, "update_calendar_event")(event_id, event)

    def delete_calendar_event(self, account: str, event_id: int) -> Any:
        return self._method(account, "delete_calendar_event")(event_id)
