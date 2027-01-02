import os
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="garmin-gateway-test-")
os.environ["GATEWAY_TOKEN"] = "test-token"
os.environ["ACCOUNTS"] = "default"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402
from app.personal import PersonalError  # noqa: E402

AUTH = {"Authorization": "Bearer test-token"}


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        yield c


def wait_init():
    """Der Start-Thread legt die Konten an - kurz warten, bis 'default' da ist."""
    import time

    for _ in range(50):
        if "default" in main.store.names():
            return
        time.sleep(0.02)


# ---------------------------------------------------------------- Auth & Status
def test_healthz_ohne_token(client):
    assert client.get("/healthz").json() == {"ok": True}


def test_statusseite_ohne_token(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "Garmin Gateway" in r.text and "v1/status" in r.text
    assert "test-token" not in r.text  # Token wird nie in die Seite geschrieben


def test_info_ohne_token(client):
    r = client.get("/v1/info")
    assert r.status_code == 200 and r.json()["docs"] == "/docs"


def test_status_ohne_token_401(client):
    assert client.get("/v1/status").status_code == 401


def test_status_mit_token(client):
    wait_init()
    r = client.get("/v1/status", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["version"] == main.__version__
    assert "default" in body["accounts"]
    acc = body["accounts"]["default"]
    assert acc["personal"]["configured"] is False
    assert acc["read_backend"] == "auto"
    assert acc["sources"]["activities"] == "python"
    assert acc["sources"]["writes"] == "python"


def test_ungueltiger_kontoname(client):
    assert client.get("/v1/accounts/Bad%20Name/status", headers=AUTH).status_code == 400


def test_konto_wird_automatisch_angelegt(client):
    r = client.get("/v1/accounts/neu1/status", headers=AUTH)
    assert r.status_code == 200
    assert "neu1" in main.store.names()


def test_settings_read_backend(client):
    main.store.ensure("einst1")
    r = client.put("/v1/accounts/einst1/settings", headers=AUTH, json={"read_backend": "python"})
    assert r.status_code == 200
    assert r.json()["read_backend"] == "python"
    assert r.json()["sources"]["activities"] == "python"
    assert client.put("/v1/accounts/einst1/settings", headers=AUTH, json={"read_backend": "quatsch"}).status_code == 400


# ---------------------------------------------------------------- Personal-API-Key
def test_personal_key_hinterlegen_und_loeschen(client, monkeypatch):
    main.store.ensure("key1")
    seen = {}

    def fake_validate(account, key):
        seen["account"], seen["key"] = account, key
        return {"token_expires_at": "2026-12-25T17:00:00"}

    monkeypatch.setattr(main.personal, "validate_key", fake_validate)
    monkeypatch.setattr(main.personal, "status", lambda account: {
        "configured": True, "hint": "9999", "set_at": "2026-12-25T16:00:00", "ok": True, "message": "",
        "token_expires_at": "2026-12-25T17:00:00"})

    r = client.put("/v1/accounts/key1/personal-api-key", headers=AUTH, json={"api_key": "geheim-1234-9999"})
    assert r.status_code == 200 and r.json()["configured"] is True
    assert seen == {"account": "key1", "key": "geheim-1234-9999"}
    assert main.store.personal_key("key1") == "geheim-1234-9999"

    r = client.delete("/v1/accounts/key1/personal-api-key", headers=AUTH)
    assert r.status_code == 200
    assert main.store.personal_key("key1") is None
    assert main.store.personal_key_info("key1")["configured"] is False


def test_personal_key_wird_geprueft(client, monkeypatch):
    main.store.ensure("key2")

    def bad(account, key):
        raise PersonalError("Garmin lehnt den Personal-API-Key ab.", 401)

    monkeypatch.setattr(main.personal, "validate_key", bad)
    r = client.put("/v1/accounts/key2/personal-api-key", headers=AUTH, json={"apiKey": "kaputt"})
    assert r.status_code == 401
    assert main.store.personal_key("key2") is None


def test_personal_key_status_zeigt_nur_hinweis(client, monkeypatch):
    main.store.ensure("key3")
    main.store.set_personal_key("key3", "abcdef-1234-5678-WXYZ")
    info = main.personal.status("key3")  # echtes status() mit gemockter Token-Ausgabe
    # Kein Netz in Tests: configure status über monkeypatch
    monkeypatch.setattr(main.personal, "status", lambda account: {
        **main.store.personal_key_info(account), "ok": True, "message": "", "token_expires_at": None})
    body = client.get("/v1/accounts/key3/status", headers=AUTH).json()
    assert "personal" in body and body["personal"]["configured"] is True
    assert body["personal"]["hint"] == "WXYZ"
    assert "WXYZ" in str(body) and "abcdef-1234-5678" not in str(body)
    assert info["configured"] is True and info["hint"] == "WXYZ"


# ---------------------------------------------------------------- Aktivitäten lesen
def _with_key(account, monkeypatch, activities):
    main.store.ensure(account)
    main.store.set_personal_key(account, "key-1234")
    calls = {}

    def fake(account_, **kwargs):
        calls.update(kwargs)
        return activities

    monkeypatch.setattr(main.personal, "activities", fake)
    return calls


def test_activities_ueber_personal_api(client, monkeypatch):
    calls = _with_key("akt1", monkeypatch, [{"activityId": 1, "activityName": "Test"}])
    r = client.get("/v1/accounts/akt1/activities?start=0&limit=5&startDate=2026-01-01&endDate=2026-01-31",
                   headers=AUTH)
    assert r.status_code == 200
    assert r.headers["x-garmin-backend"] == "personal"
    assert r.json() == [{"activityId": 1, "activityName": "Test"}]
    assert calls == {"start": 0, "limit": 5, "start_date": "2026-01-01", "end_date": "2026-01-31",
                     "activity_type": None, "activity_sub_type": None}


def test_activities_fallback_auf_python(client, monkeypatch):
    main.store.ensure("akt2")
    main.store.set_personal_key("akt2", "key-1234")
    monkeypatch.setattr(main.personal, "activities", lambda *a, **k: (_ for _ in ()).throw(PersonalError("kaputt")))
    monkeypatch.setattr(main.pythonlib, "recent_activities", lambda account, limit: [{"activityId": 2}])
    r = client.get("/v1/accounts/akt2/activities?limit=10", headers=AUTH)
    assert r.status_code == 200
    assert r.headers["x-garmin-backend"] == "python"
    assert r.headers["x-garmin-fallback"] == "personal"
    assert r.json() == [{"activityId": 2}]


def test_activities_modus_personal_ohne_key_503(client):
    main.store.ensure("akt3")
    main.store.set_read_backend("akt3", "personal")
    r = client.get("/v1/accounts/akt3/activities", headers=AUTH)
    assert r.status_code == 503


def test_activities_python_mit_datum(client, monkeypatch):
    main.store.ensure("akt4")
    monkeypatch.setattr(main.pythonlib, "activities_by_date",
                        lambda account, s, e, t, o: [{"activityId": i} for i in range(1, 6)])
    r = client.get("/v1/accounts/akt4/activities?startDate=2026-01-01&endDate=2026-01-31&start=1&limit=2",
                   headers=AUTH)
    assert r.status_code == 200
    assert r.headers["x-garmin-backend"] == "python"
    assert r.json() == [{"activityId": 2}, {"activityId": 3}]


def test_activities_python_nicht_angemeldet(client, monkeypatch):
    main.store.ensure("akt5")

    def not_logged(account, limit):
        raise main.NotLoggedIn("Nicht bei Garmin angemeldet.")

    monkeypatch.setattr(main.pythonlib, "recent_activities", not_logged)
    r = client.get("/v1/accounts/akt5/activities", headers=AUTH)
    assert r.status_code == 400


# ---------------------------------------------------------------- Sportarten, Ausrüstung, Login
def test_activity_types_personal_normalisiert(client, monkeypatch):
    main.store.ensure("typ1")
    main.store.set_personal_key("typ1", "key-1234")
    monkeypatch.setattr(main.personal, "activity_types",
                        lambda account: {"activityTypes": [{"typeId": 10, "typeKey": "road_biking",
                                                            "parentTypeId": 2, "extra": 1}]})
    r = client.get("/v1/accounts/typ1/activity-types", headers=AUTH)
    assert r.status_code == 200
    assert r.headers["x-garmin-backend"] == "personal"
    assert r.json() == [{"typeId": 10, "typeKey": "road_biking", "parentTypeId": 2}]


def test_gear_immer_ueber_python(client, monkeypatch):
    main.store.ensure("gear1")
    main.store.set_personal_key("gear1", "key-1234")
    monkeypatch.setattr(main.pythonlib, "gear_list", lambda account: ["Stadtrad"])
    monkeypatch.setattr(main.pythonlib, "activity_gear", lambda account, aid: ["Liegerad M9"])
    r = client.get("/v1/accounts/gear1/gear", headers=AUTH)
    assert r.status_code == 200 and r.json() == ["Stadtrad"] and r.headers["x-garmin-backend"] == "python"
    r = client.get("/v1/accounts/gear1/activities/123/gear", headers=AUTH)
    assert r.status_code == 200 and r.json() == ["Liegerad M9"]


def test_login_und_mfa_werden_durchgereicht(client, monkeypatch):
    main.store.ensure("login1")
    monkeypatch.setattr(main.pythonlib, "login", lambda account, email, password: {
        "status": "mfa_required", "message": "Code eingeben", "user": "", "mfa_pending": True})
    monkeypatch.setattr(main.pythonlib, "mfa", lambda account, code: {
        "status": "ok", "message": "", "user": "Stefan", "mfa_pending": False})
    r = client.post("/v1/accounts/login1/login", headers=AUTH, json={"email": "a@b.c", "password": "x"})
    assert r.status_code == 200 and r.json()["status"] == "mfa_required"
    r = client.post("/v1/accounts/login1/mfa", headers=AUTH, json={"code": "123456"})
    assert r.status_code == 200 and r.json()["status"] == "ok"


# ---------------------------------------------------------------- Aktivität ändern
def test_patch_activity(client, monkeypatch):
    main.store.ensure("patch1")
    seen = []
    monkeypatch.setattr(main.pythonlib, "set_type", lambda account, aid, key: seen.append(("type", aid, key)))
    monkeypatch.setattr(main.pythonlib, "rename", lambda account, aid, name: seen.append(("name", aid, name)))
    monkeypatch.setattr(main.pythonlib, "set_description", lambda account, aid, text: seen.append(("desc", aid, text)))
    r = client.patch("/v1/accounts/patch1/activities/42", headers=AUTH,
                     json={"name": "Neu", "type_key": "gravel_cycling", "description": "Notiz"})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "changed": ["type_key", "name", "description"]}
    assert seen == [("type", 42, "gravel_cycling"), ("name", 42, "Neu"), ("desc", 42, "Notiz")]
    assert client.patch("/v1/accounts/patch1/activities/42", headers=AUTH, json={"foo": 1}).status_code == 400
    assert client.patch("/v1/accounts/patch1/activities/42", headers=AUTH, json={}).status_code == 400


def test_patch_activity_fehler(client, monkeypatch):
    main.store.ensure("patch2")

    def not_logged(*a):
        raise main.NotLoggedIn("Nicht bei Garmin angemeldet.")

    monkeypatch.setattr(main.pythonlib, "rename", not_logged)
    r = client.patch("/v1/accounts/patch2/activities/1", headers=AUTH, json={"name": "x"})
    assert r.status_code == 400


# ---------------------------------------------------------------- Gewicht
def test_weights_lesen_personal(client, monkeypatch):
    main.store.ensure("w1")
    main.store.set_personal_key("w1", "key-1234")
    monkeypatch.setattr(main.personal, "weights", lambda account, s, e: {
        "dateWeightList": [
            {"calendarDate": "2026-12-02", "weight": 80500.0, "bodyFat": 20.5, "bmi": 24.1, "sourceType": "INDEX_SCALE"},
            {"calendarDate": "2026-12-01", "weight": 81000.0},
        ]})
    r = client.get("/v1/accounts/w1/weights?from=2026-12-01&to=2026-12-03", headers=AUTH)
    assert r.status_code == 200
    assert r.headers["x-garmin-backend"] == "personal"
    rows = r.json()
    assert [x["date"] for x in rows] == ["2026-12-01", "2026-12-02"]
    assert rows[1] == {"date": "2026-12-02", "kg": 80.5, "bodyFat": 20.5, "bmi": 24.1, "source": "INDEX_SCALE"}


def test_weights_lesen_python_und_datum_pruefung(client, monkeypatch):
    main.store.ensure("w2")
    monkeypatch.setattr(main.pythonlib, "body_composition", lambda account, s, e: {
        "dateWeightList": [{"calendarDate": "2026-12-02", "weight": 80500}]})
    r = client.get("/v1/accounts/w2/weights?from=2026-12-01&to=2026-12-03", headers=AUTH)
    assert r.status_code == 200 and r.headers["x-garmin-backend"] == "python"
    assert r.json()[0]["kg"] == 80.5
    assert client.get("/v1/accounts/w2/weights?from=2026-12-03&to=2026-12-01", headers=AUTH).status_code == 400
    assert client.get("/v1/accounts/w2/weights?from=gestern&to=2026-12-01", headers=AUTH).status_code == 400


def test_weights_hochladen(client, monkeypatch):
    main.store.ensure("w3")
    seen = {}

    def fake_add(account, timestamp, values):
        seen.update({"account": account, "timestamp": timestamp, "values": values})
        return {"detailedImportResult": {"failures": []}}

    monkeypatch.setattr(main.pythonlib, "add_body_composition", fake_add)
    r = client.post("/v1/accounts/w3/weights", headers=AUTH,
                    json={"timestamp": "2026-12-25 08:00:00", "weight": 80.5, "muscle_mass": 31.1, "bmi": None})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert seen == {"account": "w3", "timestamp": "2026-12-25 08:00:00",
                    "values": {"weight": 80.5, "muscle_mass": 31.1}}
    assert client.post("/v1/accounts/w3/weights", headers=AUTH, json={"weight": 80}).status_code == 400


def test_weights_hochladen_abgelehnt(client, monkeypatch):
    main.store.ensure("w4")
    monkeypatch.setattr(main.pythonlib, "add_body_composition", lambda a, t, v: {
        "detailedImportResult": {"failures": [{"messages": [{"content": "Invalid timestamp"}]}]}})
    r = client.post("/v1/accounts/w4/weights", headers=AUTH, json={"timestamp": "2026-12-25 08:00:00", "weight": 80.5})
    assert r.status_code == 502
    assert "Invalid timestamp" in r.json()["detail"]


# ---------------------------------------------------------------- Aktivität ersetzen
def test_replace_activity(client, monkeypatch):
    main.store.ensure("rep1")
    seen = []

    def fake_delete(account, aid):
        seen.append(("delete", account, aid))
        return {"deleted": True}

    def fake_import(account, path, mode="import"):
        seen.append(("import", account, mode, os.path.getsize(path), os.path.exists(path)))
        return {"status": "uploaded", "detailedImportResult": {"successes": [{"activityId": 99}], "failures": []}}

    monkeypatch.setattr(main.pythonlib, "delete_activity", fake_delete)
    monkeypatch.setattr(main.pythonlib, "import_activity", fake_import)
    r = client.post("/v1/accounts/rep1/activities/42/replace", headers=AUTH, content=b"\x0e\x10FITDATA")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "deleted": 42, "mode": "import", "newActivityId": 99, "status": "uploaded"}
    assert seen == [("delete", "rep1", 42), ("import", "rep1", "import", 9, True)]


def test_replace_activity_mode_und_pruefungen(client, monkeypatch):
    main.store.ensure("rep2")
    seen = []
    monkeypatch.setattr(main.pythonlib, "delete_activity", lambda a, i: seen.append(("del", i)))
    monkeypatch.setattr(main.pythonlib, "import_activity",
                        lambda a, p, mode="import": (seen.append(("imp", mode)), {"status": "uploaded"})[1])
    r = client.post("/v1/accounts/rep2/activities/7/replace?mode=upload", headers=AUTH, content=b"abc")
    assert r.status_code == 200 and r.json()["mode"] == "upload"
    assert seen == [("del", 7), ("imp", "upload")]
    assert client.post("/v1/accounts/rep2/activities/7/replace?mode=quatsch", headers=AUTH, content=b"abc").status_code == 400
    assert client.post("/v1/accounts/rep2/activities/7/replace", headers=AUTH, content=b"").status_code == 400
    assert client.post("/v1/accounts/rep2/activities/7/replace", content=b"abc").status_code == 401


def test_replace_activity_fehler(client, monkeypatch):
    main.store.ensure("rep3")

    def not_logged(*a):
        raise main.NotLoggedIn("Nicht bei Garmin angemeldet.")

    monkeypatch.setattr(main.pythonlib, "delete_activity", not_logged)
    r = client.post("/v1/accounts/rep3/activities/5/replace", headers=AUTH, content=b"abc")
    assert r.status_code == 400

    main.store.ensure("rep4")
    monkeypatch.setattr(main.pythonlib, "delete_activity", lambda a, i: True)
    monkeypatch.setattr(main.pythonlib, "import_activity", lambda a, p, mode="import": {
        "status": "failed",
        "detailedImportResult": {"failures": [{"messages": [{"content": "bad fit"}]}]}})
    r = client.post("/v1/accounts/rep4/activities/5/replace", headers=AUTH, content=b"abc")
    assert r.status_code == 502 and "bad fit" in r.json()["detail"] and "gelöscht" in r.json()["detail"]

# ---------------------------------------------------------------- Workouts & Kalender (Plan-Sync)
def test_workouts_lesen_und_namensfilter(client, monkeypatch):
    main.store.ensure("wo1")
    monkeypatch.setattr(main.pythonlib, "list_workouts", lambda account, start, limit: [
        {"workoutId": 1, "workoutName": "OpenAthlete Lauf"},
        {"workoutId": 2, "workoutName": "Garmin eigenes"},
    ])
    r = client.get("/v1/accounts/wo1/workouts?name_prefix=OpenAthlete", headers=AUTH)
    assert r.status_code == 200
    assert r.json() == [{"workoutId": 1, "workoutName": "OpenAthlete Lauf"}]


def test_workout_anlegen_braucht_name_und_segmente(client, monkeypatch):
    main.store.ensure("wo2")
    seen = {}
    monkeypatch.setattr(main.pythonlib, "upload_workout", lambda account, body: seen.setdefault("body", body))
    body = {"workoutName": "Test", "workoutSegments": [{"segmentOrder": 1}]}
    r = client.post("/v1/accounts/wo2/workouts", headers=AUTH, json=body)
    assert r.status_code == 200 and seen["body"] == body
    assert client.post("/v1/accounts/wo2/workouts", headers=AUTH, json={"workoutName": "x"}).status_code == 400


def test_workout_aendern_loeschen_und_planen(client, monkeypatch):
    main.store.ensure("wo3")
    seen = []
    monkeypatch.setattr(main.pythonlib, "update_workout", lambda account, wid, body: seen.append(("put", wid, body.get("workoutName")) ))
    monkeypatch.setattr(main.pythonlib, "delete_workout", lambda account, wid: seen.append(("del", wid)))
    monkeypatch.setattr(main.pythonlib, "schedule_workout", lambda account, wid, date: (seen.append(("sched", wid, date)), {"workoutScheduleId": 9001})[1])
    monkeypatch.setattr(main.pythonlib, "unschedule_workout", lambda account, sid: seen.append(("unsched", sid)))
    body = {"workoutName": "Neu", "workoutSegments": [{"segmentOrder": 1}]}
    assert client.put("/v1/accounts/wo3/workouts/55", headers=AUTH, json=body).status_code == 200
    assert client.delete("/v1/accounts/wo3/workouts/55", headers=AUTH).json() == {"ok": True, "deleted": 55}
    assert client.post("/v1/accounts/wo3/workouts/55/schedule", headers=AUTH, json={"date": "2027-01-05"}).status_code == 200
    assert client.post("/v1/accounts/wo3/workouts/55/schedule", headers=AUTH, json={"date": "05.01.2027"}).status_code == 400
    assert client.delete("/v1/accounts/wo3/scheduled-workouts/9001", headers=AUTH).json() == {"ok": True, "unscheduled": 9001}
    assert seen == [("put", 55, "Neu"), ("del", 55), ("sched", 55, "2027-01-05"), ("unsched", 9001)]


def test_geplante_workouts_und_events_datumspruefung(client, monkeypatch):
    main.store.ensure("wo4")
    monkeypatch.setattr(main.pythonlib, "scheduled_workouts", lambda account, s, e: [{"calendarDate": s, "workoutScheduleId": 1}])
    monkeypatch.setattr(main.pythonlib, "calendar_events", lambda account, s, e: [{"id": 7, "eventName": "Rennen"}])
    r = client.get("/v1/accounts/wo4/scheduled-workouts?startDate=2027-01-01&endDate=2027-01-14", headers=AUTH)
    assert r.status_code == 200 and r.json()[0]["workoutScheduleId"] == 1
    r = client.get("/v1/accounts/wo4/calendar-events?startDate=2027-07-01&endDate=2027-07-31", headers=AUTH)
    assert r.status_code == 200 and r.json()[0]["eventName"] == "Rennen"
    assert client.get("/v1/accounts/wo4/calendar-events?startDate=2027-07-31&endDate=2027-07-01", headers=AUTH).status_code == 400


def test_event_anlegen_aendern_loeschen(client, monkeypatch):
    main.store.ensure("wo5")
    seen = []
    monkeypatch.setattr(main.pythonlib, "create_calendar_event", lambda account, ev: (seen.append(("post", ev.get("eventName"))), {"id": 12})[1])
    monkeypatch.setattr(main.pythonlib, "update_calendar_event", lambda account, eid, ev: seen.append(("put", eid)))
    monkeypatch.setattr(main.pythonlib, "delete_calendar_event", lambda account, eid: seen.append(("del", eid)))
    ev = {"eventName": "Mostiman", "eventType": "multi_sport", "date": "2027-07-10"}
    r = client.post("/v1/accounts/wo5/calendar-events", headers=AUTH, json=ev)
    assert r.status_code == 200 and r.json()["id"] == 12
    assert client.post("/v1/accounts/wo5/calendar-events", headers=AUTH, json={"eventName": "x"}).status_code == 400
    assert client.put("/v1/accounts/wo5/calendar-events/12", headers=AUTH, json=ev).status_code == 200
    assert client.delete("/v1/accounts/wo5/calendar-events/12", headers=AUTH).json() == {"ok": True, "deleted": 12}
    assert seen == [("post", "Mostiman"), ("put", 12), ("del", 12)]


def test_workouts_nicht_angemeldet(client, monkeypatch):
    main.store.ensure("wo6")

    def not_logged(account, start, limit):
        raise main.NotLoggedIn("Nicht bei Garmin angemeldet.")

    monkeypatch.setattr(main.pythonlib, "list_workouts", not_logged)
    assert client.get("/v1/accounts/wo6/workouts", headers=AUTH).status_code == 400


def test_abgebrochene_garmin_verbindung_wird_wiederholt(client, monkeypatch):
    main.store.ensure("wo7")
    calls = []

    def flaky(account, body):
        calls.append(body)
        if len(calls) == 1:
            raise ConnectionError("('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))")
        return {"workoutId": 77, "workoutName": body["workoutName"]}

    monkeypatch.setattr(main.pythonlib, "upload_workout", flaky)
    monkeypatch.setattr(main.time, "sleep", lambda _s: None)
    body = {"workoutName": "Test", "workoutSegments": [{"segmentOrder": 1}]}
    r = client.post("/v1/accounts/wo7/workouts", headers=AUTH, json=body)
    assert r.status_code == 200 and r.json()["workoutId"] == 77
    assert len(calls) == 2


def test_dauerhafter_garmin_fehler_ergibt_502(client, monkeypatch):
    main.store.ensure("wo8")

    def broken(account, body):
        raise ConnectionError("('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))")

    monkeypatch.setattr(main.pythonlib, "upload_workout", broken)
    monkeypatch.setattr(main.time, "sleep", lambda _s: None)
    body = {"workoutName": "Test", "workoutSegments": [{"segmentOrder": 1}]}
    r = client.post("/v1/accounts/wo8/workouts", headers=AUTH, json=body)
    assert r.status_code == 502 and "python-garminconnect" in r.json()["detail"]


def test_nicht_transienter_fehler_ohne_wiederholung(client, monkeypatch):
    main.store.ensure("wo9")
    calls = []

    def denied(account, start, limit):
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(main.pythonlib, "list_workouts", denied)
    assert client.get("/v1/accounts/wo9/workouts", headers=AUTH).status_code == 502
    assert len(calls) == 1
