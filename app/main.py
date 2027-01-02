"""HTTP-API des Garmin Gateways.

Alle Endpunkte unter /v1 außer /healthz verlangen ein Bearer-Token (GATEWAY_TOKEN).
Lesen läuft über die offizielle Garmin Connect Personal API (wenn ein Key hinterlegt ist),
Schreiben und Ausrüstung/Ausrüstungszuordnung über python-garminconnect.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse

from . import __version__, config, normalize
from .personal import PersonalBackend, PersonalError, PersonalNotConfigured
from .python_backend import NotLoggedIn, PythonBackend
from .store import READ_BACKENDS, Store

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("gateway")

store = Store()
personal = PersonalBackend(store)
pythonlib = PythonBackend(store)

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _init_accounts() -> None:
    for name in config.default_accounts():
        if store.valid_name(name):
            store.ensure(name)
    for name in store.names():
        try:
            pythonlib.try_tokens(name)
        except Exception:  # noqa: BLE001
            log.exception("Anmelden mit gespeicherten Tokens für %s fehlgeschlagen", name)
    if not config.gateway_tokens():
        log.warning("GATEWAY_TOKEN/GATEWAY_TOKENS ist nicht gesetzt - alle Anfragen werden abgelehnt.")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    threading.Thread(target=_init_accounts, daemon=True, name="gateway-init").start()
    yield


app = FastAPI(title="Garmin Gateway", version=__version__, lifespan=lifespan,
              description="Lokaler Gateway für Garmin Connect: Lesen über die Personal API, Schreiben über python-garminconnect.")


# ---------------------------------------------------------------- Middleware / Abhängigkeiten
def require_token(authorization: str = Header(default="")) -> None:
    tokens = config.gateway_tokens()
    supplied = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    if not supplied or not tokens or not any(secrets.compare_digest(supplied, t) for t in tokens):
        raise HTTPException(401, "Ungültiges oder fehlendes Gateway-Token.",
                            headers={"WWW-Authenticate": "Bearer"})


def account_dep(account: str) -> str:
    name = account.strip().lower()
    if not store.valid_name(name):
        raise HTTPException(400, "Ungültiger Kontoname (erlaubt: a-z, 0-9, -, _; höchstens 32 Zeichen).")
    store.ensure(name)
    return name


def _personal_exc(e: PersonalError) -> HTTPException:
    status = e.status if e.status in (401, 403, 429) else 502
    return HTTPException(status, str(e))


def _read_source(account: str) -> str:
    mode = store.read_backend(account)
    if mode == "python":
        return "python"
    if mode == "personal":
        return "personal"
    return "personal (Fallback python)" if store.has_personal_key(account) else "python"


def _read(account: str, response: Response, via_personal, via_python):
    """Lesen mit Backend-Wahl: Personal API bevorzugt, python als Fallback (Modus auto)."""
    mode = store.read_backend(account)
    use_personal = mode == "personal" or (mode == "auto" and store.has_personal_key(account))
    if use_personal:
        try:
            data = via_personal()
            response.headers["X-Garmin-Backend"] = "personal"
            return data
        except PersonalNotConfigured as e:
            if mode == "personal":
                raise HTTPException(503, str(e)) from e
        except PersonalError as e:
            if mode == "personal":
                raise _personal_exc(e) from e
            log.warning("Personal API für %s fehlgeschlagen, nutze python-garminconnect: %s", account, e)
            response.headers["X-Garmin-Fallback"] = "personal"
    data = _python_call(via_python)
    response.headers["X-Garmin-Backend"] = "python"
    return data


# ---------------------------------------------------------------- Status
@app.get("/healthz")
def healthz() -> dict[str, bool]:
    return {"ok": True}


@app.get("/", include_in_schema=False)
def root() -> FileResponse:
    """Kleine Statusseite (eigenständiges HTML, Token wird im Browser eingegeben)."""
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-store"})


@app.get("/v1/info", include_in_schema=False)
def info() -> dict[str, Any]:
    """Kurzinfo (wie früher unter "/")."""
    return {"name": "Garmin Gateway", "version": __version__, "docs": "/docs", "status": "/v1/status"}


def _account_status(account: str) -> dict[str, Any]:
    return {
        "account": account,
        "python": pythonlib.state(account),
        "personal": personal.status(account),
        "read_backend": store.read_backend(account),
        "sources": {
            "activities": _read_source(account),
            "weights": _read_source(account),
            "activity_types": _read_source(account),
            "gear": "python",
            "writes": "python",
        },
    }


@app.get("/v1/status", dependencies=[Depends(require_token)])
def all_status() -> dict[str, Any]:
    return {"version": __version__, "accounts": {n: _account_status(n) for n in store.names()}}


@app.get("/v1/accounts/{account}/status", dependencies=[Depends(require_token)])
def account_status(account: str = Depends(account_dep)) -> dict[str, Any]:
    return _account_status(account)


@app.put("/v1/accounts/{account}/settings", dependencies=[Depends(require_token)])
def put_settings(payload: dict = Body(...), account: str = Depends(account_dep)) -> dict[str, Any]:
    mode = str(payload.get("read_backend") or "").strip().lower()
    if mode not in READ_BACKENDS:
        raise HTTPException(400, "read_backend muss auto, personal oder python sein.")
    store.set_read_backend(account, mode)
    return _account_status(account)


# ---------------------------------------------------------------- Anmeldung (python-garminconnect)
@app.post("/v1/accounts/{account}/login", dependencies=[Depends(require_token)])
def login(payload: dict = Body(...), account: str = Depends(account_dep)) -> dict[str, Any]:
    return pythonlib.login(account, str(payload.get("email") or ""), str(payload.get("password") or ""))


@app.post("/v1/accounts/{account}/mfa", dependencies=[Depends(require_token)])
def mfa(payload: dict = Body(...), account: str = Depends(account_dep)) -> dict[str, Any]:
    return pythonlib.mfa(account, str(payload.get("code") or ""))


@app.post("/v1/accounts/{account}/logout", dependencies=[Depends(require_token)])
def logout(account: str = Depends(account_dep)) -> dict[str, Any]:
    return pythonlib.logout(account)


# ---------------------------------------------------------------- Personal-API-Key
@app.put("/v1/accounts/{account}/personal-api-key", dependencies=[Depends(require_token)])
def put_personal_key(payload: dict = Body(...), account: str = Depends(account_dep)) -> dict[str, Any]:
    key = str(payload.get("api_key") or payload.get("apiKey") or "").strip()
    if not key:
        raise HTTPException(400, "api_key fehlt.")
    try:
        personal.validate_key(account, key)
    except PersonalError as e:
        status = e.status if e.status in (401, 403, 429) else 400
        raise HTTPException(status, str(e)) from e
    store.set_personal_key(account, key)
    personal.invalidate(account)
    return personal.status(account)


@app.delete("/v1/accounts/{account}/personal-api-key", dependencies=[Depends(require_token)])
def delete_personal_key(account: str = Depends(account_dep)) -> dict[str, Any]:
    store.delete_personal_key(account)
    personal.invalidate(account)
    return personal.status(account)


# ---------------------------------------------------------------- Aktivitäten (lesen)
@app.get("/v1/accounts/{account}/activities", dependencies=[Depends(require_token)])
def list_activities(response: Response, account: str = Depends(account_dep),
                    start: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=1000),
                    startDate: str | None = None, endDate: str | None = None,
                    activityType: str | None = None, activitySubType: str | None = None,
                    sortOrder: str | None = None, excludeChildren: bool | None = None) -> list[dict]:
    """Aktivitäten lesen. Parameter wie bei Garmins Aktivitätssuche (start, limit, startDate, endDate, …).

    sortOrder und excludeChildren werden nur vom python-Fallback ausgewertet; die Personal API
    liefert die neuesten Aktivitäten zuerst und ignoriert beide.
    """
    def via_personal() -> list[dict]:
        return personal.activities(account, start=start, limit=limit, start_date=startDate, end_date=endDate,
                                   activity_type=activityType, activity_sub_type=activitySubType)

    def via_python() -> list[dict]:
        if startDate or endDate:
            acts = pythonlib.activities_by_date(account, startDate, endDate, activityType, sortOrder)
            return acts[start:start + limit]
        return pythonlib.recent_activities(account, start + limit)[start:start + limit]

    return _read(account, response, via_personal, via_python)


@app.get("/v1/accounts/{account}/activities/{activity_id}/gear", dependencies=[Depends(require_token)])
def activity_gear(activity_id: int, response: Response, account: str = Depends(account_dep)) -> list[str]:
    """Ausrüstung einer Aktivität als Namen (nur python-garminconnect)."""
    response.headers["X-Garmin-Backend"] = "python"
    try:
        return pythonlib.activity_gear(account, activity_id)
    except NotLoggedIn as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Garmin-Abfrage über python-garminconnect fehlgeschlagen: {e}") from e


@app.get("/v1/accounts/{account}/gear", dependencies=[Depends(require_token)])
def gear_list(response: Response, account: str = Depends(account_dep)) -> list[str]:
    """Alle Ausrüstungsgegenstände als Namen (nur python-garminconnect)."""
    response.headers["X-Garmin-Backend"] = "python"
    try:
        return pythonlib.gear_list(account)
    except NotLoggedIn as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Garmin-Abfrage über python-garminconnect fehlgeschlagen: {e}") from e


@app.get("/v1/accounts/{account}/activity-types", dependencies=[Depends(require_token)])
def activity_types(response: Response, account: str = Depends(account_dep)) -> list[dict]:
    """Alle Sportarten als Liste aus {"typeId", "typeKey", "parentTypeId"}."""
    raw = _read(account, response,
                lambda: personal.activity_types(account),
                lambda: pythonlib.activity_types(account))
    return normalize.normalize_activity_types(raw)


# ---------------------------------------------------------------- Gewicht
@app.get("/v1/accounts/{account}/weights", dependencies=[Depends(require_token)])
def get_weights(response: Response, account: str = Depends(account_dep),
                from_: str = Query(alias="from"), to: str = Query()) -> list[dict]:
    """Wiege-Einträge im Zeitraum (YYYY-MM-DD) als [{"date", "kg", "bodyFat", "bmi", "source"}]."""
    for v in (from_, to):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v or ""):
            raise HTTPException(400, "Datum als YYYY-MM-DD angeben (from, to).")
    if from_ > to:
        raise HTTPException(400, "from muss vor to liegen.")
    data = _read(account, response,
                 lambda: personal.weights(account, from_, to),
                 lambda: pythonlib.body_composition(account, from_, to))
    return normalize.normalize_weights(data)


@app.post("/v1/accounts/{account}/weights", dependencies=[Depends(require_token)])
def upload_weight(payload: dict = Body(...), account: str = Depends(account_dep)) -> dict[str, bool]:
    """Körperdaten zu Garmin hochladen (nur python-garminconnect).

    Body: timestamp (Pflicht), weight in kg (Pflicht) und optional percent_fat, percent_hydration,
    muscle_mass, bone_mass, visceral_fat_rating, bmi, … (wie add_body_composition).
    """
    timestamp = payload.get("timestamp")
    weight = payload.get("weight")
    if not timestamp or not isinstance(weight, (int, float)) or isinstance(weight, bool):
        raise HTTPException(400, "timestamp und weight (kg) angeben.")
    values = {k: v for k, v in payload.items() if k not in ("timestamp", "weight") and v is not None}
    try:
        resp = pythonlib.add_body_composition(account, str(timestamp), {"weight": float(weight), **values})
    except NotLoggedIn as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Garmin-Upload fehlgeschlagen: {e}") from e
    problems = import_problems(resp)
    if problems:
        raise HTTPException(502, "Garmin hat die Messung abgelehnt: " + "; ".join(problems))
    return {"ok": True}


def import_problems(resp: Any) -> list[str]:
    """Fehlermeldungen aus Garmins FIT-Import-Antwort holen (leere Liste = angenommen)."""
    imp = resp.get("detailedImportResult") if isinstance(resp, dict) else None
    msgs: list[str] = []
    for f in (imp or {}).get("failures") or []:
        found: list[str] = []
        for m in (f.get("messages") or []) if isinstance(f, dict) else []:
            if isinstance(m, dict) and m.get("content"):
                found.append(str(m["content"]))
        msgs.extend(found or [str(f)[:200]])
    return msgs


# ---------------------------------------------------------------- Aktivitäten (schreiben)
@app.patch("/v1/accounts/{account}/activities/{activity_id}", dependencies=[Depends(require_token)])
def patch_activity(activity_id: int, payload: dict = Body(...), account: str = Depends(account_dep)) -> dict[str, Any]:
    """Aktivität ändern (nur python-garminconnect). Erlaubte Felder: name, description, type_key."""
    unknown = set(payload) - {"name", "description", "type_key"}
    if unknown:
        raise HTTPException(400, f"Unbekannte Felder: {', '.join(sorted(unknown))}")
    changed: list[str] = []
    try:
        if payload.get("type_key"):
            pythonlib.set_type(account, activity_id, str(payload["type_key"]))
            changed.append("type_key")
        if payload.get("name") is not None:
            pythonlib.rename(account, activity_id, str(payload["name"]))
            changed.append("name")
        if payload.get("description") is not None:
            pythonlib.set_description(account, activity_id, str(payload["description"]))
            changed.append("description")
    except HTTPException:
        raise
    except NotLoggedIn as e:
        raise HTTPException(400, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Garmin-Änderung fehlgeschlagen: {e}") from e
    if not changed:
        raise HTTPException(400, "Nichts zu ändern (name, description oder type_key angeben).")
    return {"ok": True, "changed": changed}


# ---------------------------------------------------------------- Aktivität ersetzen (löschen + hochladen)
def _first_imported_activity_id(resp: Any) -> Any:
    """Neue Aktivitäts-ID aus Garmins Import-Antwort holen (oder None)."""
    imp = resp.get("detailedImportResult") if isinstance(resp, dict) else None
    succ = (imp or {}).get("successes") or []
    if isinstance(succ, list) and succ and isinstance(succ[0], dict):
        return succ[0].get("activityId")
    return None


@app.post("/v1/accounts/{account}/activities/{activity_id}/replace", dependencies=[Depends(require_token)])
async def replace_activity(activity_id: int, request: Request, account: str = Depends(account_dep),
                           mode: str = Query("import")) -> dict[str, Any]:
    """Aktivität in Garmin ersetzen: alte löschen, neue Datei (FIT/GPX/TCX) hochladen.

    Body: Dateiinhalt roh. mode=import (Standard): Import ohne Weitergabe an Dritte (Strava & Co.);
    mode=upload: wie der Import im Garmin-Connect-Web (wird an verbundene Dienste weitergegeben).
    Achtung: Die alte Aktivität ist gelöscht, auch wenn der Upload danach scheitert (Fehler 502 sagt es).
    """
    if mode not in ("import", "upload"):
        raise HTTPException(400, "mode muss 'import' oder 'upload' sein.")
    data = await request.body()
    if not data:
        raise HTTPException(400, "Kein Dateiinhalt im Body.")
    if len(data) > 60 * 1024 * 1024:
        raise HTTPException(413, "Datei ist zu groß.")
    tmp = tempfile.NamedTemporaryFile(prefix=f"replace-{activity_id}-", suffix=".fit", delete=False)
    try:
        tmp.write(data)
        tmp.close()
        try:
            pythonlib.delete_activity(account, activity_id)
        except NotLoggedIn as e:
            raise HTTPException(400, str(e)) from e
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Aktivität {activity_id} konnte nicht gelöscht werden (nichts hochgeladen): {e}") from e
        try:
            resp = pythonlib.import_activity(account, tmp.name, mode)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Alte Aktivität {activity_id} wurde gelöscht, aber der Upload ist fehlgeschlagen: {e}") from e
        problems = import_problems(resp) if isinstance(resp, dict) else []
        status = resp.get("status") if isinstance(resp, dict) else None
        if status == "failed" or problems:
            raise HTTPException(502, f"Alte Aktivität {activity_id} wurde gelöscht, aber Garmin hat den Import abgelehnt: "
                                     + ("; ".join(problems) or "status failed"))
        return {"ok": True, "deleted": activity_id, "mode": mode,
                "newActivityId": _first_imported_activity_id(resp), "status": status}
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


# ---------------------------------------------------------------- Workouts & Kalender (Plan-Sync)
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


# Typische Anzeichen dafür, dass Garmin die Verbindung nur kurz abgebrochen hat
# (z. B. "('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))")
_TRANSIENT_HINTS = (
    "RemoteDisconnected",
    "Connection aborted",
    "ConnectionError",
    "ConnectionResetError",
    "ProtocolError",
    "BadStatusLine",
    "IncompleteRead",
    "Timeout",
    "timed out",
)
_PYTHON_CALL_ATTEMPTS = 3
_PYTHON_CALL_DELAY = 1.0  # Sekunden, wächst je Versuch (1 s, 2 s)


def _is_transient(exc: BaseException) -> bool:
    text = f"{type(exc).__name__}: {exc}"
    return any(hint in text for hint in _TRANSIENT_HINTS)


def _python_call(fn):
    """Aufruf im python-Backend mit einheitlicher Fehlerabbildung.

    Kurz abgebrochene Garmin-Verbindungen (RemoteDisconnected & Co.) werden bis zu
    dreimal wiederholt, bevor ein 502 gemeldet wird.
    """
    for attempt in range(1, _PYTHON_CALL_ATTEMPTS + 1):
        try:
            return fn()
        except NotLoggedIn as e:
            raise HTTPException(400, str(e)) from e
        except HTTPException:
            raise
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except Exception as e:  # noqa: BLE001
            if attempt < _PYTHON_CALL_ATTEMPTS and _is_transient(e):
                log.warning("Garmin-Verbindung abgebrochen (Versuch %d/%d): %s – neuer Versuch",
                            attempt, _PYTHON_CALL_ATTEMPTS, e)
                time.sleep(_PYTHON_CALL_DELAY * attempt)
                continue
            raise HTTPException(502, f"Garmin-Abfrage über python-garminconnect fehlgeschlagen: {e}") from e


def _check_date(value: str | None, name: str) -> str:
    if not DATE_RE.fullmatch(value or ""):
        raise HTTPException(400, f"{name} als YYYY-MM-DD angeben.")
    return value  # type: ignore[return-value]


def _check_range(start: str | None, end: str | None) -> tuple[str, str]:
    s, e = _check_date(start, "startDate"), _check_date(end, "endDate")
    if s > e:
        raise HTTPException(400, "startDate muss vor endDate liegen.")
    return s, e


def _workout_body(payload: dict) -> dict:
    if not isinstance(payload, dict) or not payload.get("workoutName") or not payload.get("workoutSegments"):
        raise HTTPException(400, "workoutName und workoutSegments im Workout-JSON angeben.")
    return payload


@app.get("/v1/accounts/{account}/workouts", dependencies=[Depends(require_token)])
def list_workouts(account: str = Depends(account_dep), start: int = Query(0, ge=0),
                  limit: int = Query(100, ge=1, le=500), name_prefix: str | None = None) -> list[dict]:
    """Workout-Bibliothek lesen (nur python-garminconnect). Optional nach Namensanfang filtern."""
    items = _python_call(lambda: pythonlib.list_workouts(account, start, limit))
    if name_prefix:
        items = [w for w in items if str(w.get("workoutName") or "").startswith(name_prefix)]
    return items


@app.post("/v1/accounts/{account}/workouts", dependencies=[Depends(require_token)])
def create_workout(payload: dict = Body(...), account: str = Depends(account_dep)) -> dict[str, Any]:
    """Strukturiertes Workout anlegen. Body = Garmin-Workout-JSON (workoutName, sportType, workoutSegments …)."""
    body = _workout_body(payload)
    return _python_call(lambda: pythonlib.upload_workout(account, body))


@app.get("/v1/accounts/{account}/workouts/{workout_id}", dependencies=[Depends(require_token)])
def get_workout(workout_id: int, account: str = Depends(account_dep)) -> dict[str, Any]:
    return _python_call(lambda: pythonlib.get_workout(account, workout_id))


@app.put("/v1/accounts/{account}/workouts/{workout_id}", dependencies=[Depends(require_token)])
def update_workout(workout_id: int, payload: dict = Body(...), account: str = Depends(account_dep)) -> Any:
    """Workout in place ersetzen (ID bleibt, bestehende Termine bleiben gültig)."""
    body = _workout_body(payload)
    return _python_call(lambda: pythonlib.update_workout(account, workout_id, body))


@app.delete("/v1/accounts/{account}/workouts/{workout_id}", dependencies=[Depends(require_token)])
def delete_workout(workout_id: int, account: str = Depends(account_dep)) -> dict[str, Any]:
    _python_call(lambda: pythonlib.delete_workout(account, workout_id))
    return {"ok": True, "deleted": workout_id}


@app.post("/v1/accounts/{account}/workouts/{workout_id}/schedule", dependencies=[Depends(require_token)])
def schedule_workout(workout_id: int, payload: dict = Body(...), account: str = Depends(account_dep)) -> dict[str, Any]:
    """Workout auf einen Tag im Garmin-Kalender legen. Body: {"date": "YYYY-MM-DD"}."""
    date = _check_date(payload.get("date"), "date")
    return _python_call(lambda: pythonlib.schedule_workout(account, workout_id, date))


@app.get("/v1/accounts/{account}/scheduled-workouts", dependencies=[Depends(require_token)])
def list_scheduled_workouts(account: str = Depends(account_dep), startDate: str | None = None,
                            endDate: str | None = None) -> list[dict]:
    """Geplante Workouts zwischen zwei Tagen (inkl. adaptiver Pläne)."""
    start, end = _check_range(startDate, endDate)
    return _python_call(lambda: pythonlib.scheduled_workouts(account, start, end))


@app.delete("/v1/accounts/{account}/scheduled-workouts/{schedule_id}", dependencies=[Depends(require_token)])
def unschedule_workout(schedule_id: int, account: str = Depends(account_dep)) -> dict[str, Any]:
    """Termin aus dem Kalender nehmen (Workout-Vorlage bleibt)."""
    _python_call(lambda: pythonlib.unschedule_workout(account, schedule_id))
    return {"ok": True, "unscheduled": schedule_id}


@app.get("/v1/accounts/{account}/calendar-events", dependencies=[Depends(require_token)])
def list_calendar_events(account: str = Depends(account_dep), startDate: str | None = None,
                         endDate: str | None = None) -> list[dict]:
    """Renn-/Ziel-Events im Garmin-Kalender lesen."""
    start, end = _check_range(startDate, endDate)
    return _python_call(lambda: pythonlib.calendar_events(account, start, end))


@app.post("/v1/accounts/{account}/calendar-events", dependencies=[Depends(require_token)])
def create_calendar_event(payload: dict = Body(...), account: str = Depends(account_dep)) -> dict[str, Any]:
    """Renn-/Ziel-Event anlegen. Body = vollständiges Event-Objekt (eventName, date, eventType, race, eventPrivacy …).

    Garmin nimmt nur Daten bis ein Jahr in der Zukunft an (sonst 400) und akzeptiert als eventType
    z. B. running, cycling, swimming, multi_sport (nicht 'triathlon').
    """
    if not isinstance(payload, dict) or not payload.get("eventName") or not payload.get("eventType"):
        raise HTTPException(400, "eventName und eventType im Event-JSON angeben.")
    _check_date(payload.get("date"), "date")
    return _python_call(lambda: pythonlib.create_calendar_event(account, payload))


@app.put("/v1/accounts/{account}/calendar-events/{event_id}", dependencies=[Depends(require_token)])
def update_calendar_event(event_id: int, payload: dict = Body(...), account: str = Depends(account_dep)) -> Any:
    if not isinstance(payload, dict) or not payload:
        raise HTTPException(400, "Event-JSON angeben.")
    return _python_call(lambda: pythonlib.update_calendar_event(account, event_id, payload))


@app.delete("/v1/accounts/{account}/calendar-events/{event_id}", dependencies=[Depends(require_token)])
def delete_calendar_event(event_id: int, account: str = Depends(account_dep)) -> dict[str, Any]:
    _python_call(lambda: pythonlib.delete_calendar_event(account, event_id))
    return {"ok": True, "deleted": event_id}

