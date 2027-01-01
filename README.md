# Garmin Gateway

Lokaler Gateway für Garmin Connect: **Lesen über die offizielle Garmin Connect Personal API, Schreiben über
[`python-garminconnect`](https://github.com/cyberjunky/python-garminconnect)**. Die Garmin-Zugangsdaten und Tokens liegen nur
noch an einer Stelle; eigene Projekte (Renamer, Tanita, OpenAthlete-Editor, n8n …) sprechen den Gateway per HTTP mit einem
Bearer-Token an.

> Inoffizielles Privatprojekt, nicht mit Garmin verbunden. Garmin Connect und Garmin sind Marken von Garmin Ltd.

## Aufbau

```
                    ┌── read  → Garmin Connect Personal API (offiziell, API-Key, nur GET)
garmin-gateway ─────┤
                    └── write → python-garminconnect (Login + MFA, Tokens im Gateway)
                        (außerdem: Ausrüstung, Ausrüstungszuordnung – kann die Personal API nicht)
```

- **Personal API** (`personal`): offizielle, nur lesende Schnittstelle mit selbst erzeugtem API-Key pro Garmin-Konto.
  Genutzt wird Garmins Referenzbibliothek [`garmin/connect-personal-api-python`](https://github.com/garmin/connect-personal-api-python).
  Abgedeckt: Aktivitäten suchen, Sportarten, Gewichtsmessungen u. a.
- **python-garminconnect** (`python`): Anmeldung mit E-Mail/Passwort und MFA, Tokens werden im Gateway gespeichert.
  Übernimmt alle Schreibzugriffe (umbenennen, Sportart, Beschreibung, Körperdaten hochladen) und alles, was die Personal
  API nicht anbietet (Ausrüstung).
- Pro Konto gilt `read_backend`:
  - `auto` (Standard): Personal API, wenn ein Key hinterlegt ist und funktioniert, sonst automatisch python.
  - `personal`: nur Personal API (Fehler statt Fallback).
  - `python`: alles über python-garminconnect.

## Schnellstart (Unraid / Docker Compose)

1. Gemeinsames Docker-Netz einmalig anlegen:
   ```shell
   docker network create garmin-net
   ```
2. `docker-compose.yml` nach `/mnt/user/appdata/garmin-gateway/` legen, dazu eine `.env` (siehe `.env.example`):
   ```dotenv
   GATEWAY_TOKEN=ein-langes-zufaelliges-token
   ACCOUNTS=default
   ```
3. Starten (`docker compose up -d` bzw. Docker Compose Manager). Daten liegen unter `/mnt/user/appdata/garmin-gateway` (`/data`).
4. Optional: Konten im Gateway anmelden – über die Oberfläche des Renamers/Editors oder direkt per API (siehe unten).

Die Clients (garmin-renamer, tanita, openathlete-side-tools) müssen im selben Docker-Netz `garmin-net` hängen und
bekommen `GARMIN_GATEWAY_URL=http://garmin-gateway:8080`, `GARMIN_GATEWAY_TOKEN=<GATEWAY_TOKEN>` und
`GARMIN_ACCOUNT=default`. Eine Schritt-für-Schritt-Anleitung für die Umstellung bestehender Installationen
(inkl. Übernahme der Garmin-Anmeldung und des Personal-API-Keys) steht in [docs/umstellung.md](docs/umstellung.md).

## Konten und Zugangsdaten

- Konten werden automatisch angelegt, sobald sie verwendet werden (`ACCOUNTS` legt Startkonten fest). Erlaubte Namen:
  `a-z`, `0-9`, `-`, `_`.
- **Anmeldung (python)**: E-Mail/Passwort und ggf. MFA-Code über `POST /v1/accounts/{konto}/login` und `/mfa`. Die Tokens
  liegen unter `/data/accounts/{konto}/garmin-tokens/`.
- **Personal-API-Key**: In Garmin Connect (Web) → Profile & Account → Account Settings → **Personal API Key** → Create Key.
  Der Key wird nur einmal angezeigt und läuft nach der gewählten Frist (30/90/180/365 Tage) ab. Im Gateway hinterlegen per
  `PUT /v1/accounts/{konto}/personal-api-key` (oder über die Einstellungen im Renamer/Editor).
  Wird der Key abgelehnt oder läuft er ab, fällt `auto` auf python zurück; der Status zeigt den Fehler.
- Alles unter `/data` enthält Geheimnisse (Tokens, Key) – nur der Container braucht Zugriff.

## API

Basis: `http://garmin-gateway:8080`. Außer `/healthz`, `/` und `/v1/info` braucht jeder Aufruf
`Authorization: Bearer <GATEWAY_TOKEN>`. Interaktive Doku unter `/docs`.

Die Startseite `/` ist eine kleine Statusseite im Browser: Sie fragt einmal nach dem Gateway-Token (wird nur lokal im
Browser gespeichert), zeigt pro Konto den Zustand von Personal API und python-Login, das gewählte Lese-Backend und die
Quellen je Aufgabentyp – und verlinkt Doku, Tanita und Renamer. Ein Klick auf „WebUI“ in Unraid öffnet diese Seite.

Antworten, die von Garmin stammen, tragen den Header `X-Garmin-Backend: personal|python`; bei automatischem Fallback
zusätzlich `X-Garmin-Fallback: personal`.

| Methode | Pfad | Zweck |
|---|---|---|
| GET | `/healthz` | Lebenszeichen (ohne Token) |
| GET | `/v1/status` | Zustand aller Konten |
| GET | `/v1/accounts/{konto}/status` | Zustand eines Kontos: python-Login, Personal-Key, Backend-Quellen |
| PUT | `/v1/accounts/{konto}/settings` | `{"read_backend": "auto"\|"personal"\|"python"}` |
| POST | `/v1/accounts/{konto}/login` | `{"email", "password"}` → Status (evtl. `mfa_required`) |
| POST | `/v1/accounts/{konto}/mfa` | `{"code"}` |
| POST | `/v1/accounts/{konto}/logout` | Abmelden (python) |
| PUT | `/v1/accounts/{konto}/personal-api-key` | `{"api_key"}` – wird geprüft und gespeichert |
| DELETE | `/v1/accounts/{konto}/personal-api-key` | Key löschen |
| GET | `/v1/accounts/{konto}/activities` | Aktivitäten; Parameter `start`, `limit`, `startDate`, `endDate`, `activityType`, `activitySubType`, `sortOrder`, `excludeChildren` |
| GET | `/v1/accounts/{konto}/activities/{id}/gear` | Ausrüstung einer Aktivität (Namen; python) |
| GET | `/v1/accounts/{konto}/gear` | Ausrüstungsliste (Namen; python) |
| GET | `/v1/accounts/{konto}/activity-types` | Sportarten `[{typeId, typeKey, parentTypeId}]` |
| GET | `/v1/accounts/{konto}/weights?from=YYYY-MM-DD&to=YYYY-MM-DD` | Wiege-Einträge `[{date, kg, bodyFat, bmi, source}]` |
| POST | `/v1/accounts/{konto}/weights` | Körperdaten hochladen: `{"timestamp", "weight", "muscle_mass", …}` (python) |
| PATCH | `/v1/accounts/{konto}/activities/{id}` | Aktivität ändern: `{"name", "description", "type_key"}` (python) |
| POST | `/v1/accounts/{konto}/activities/{id}/replace` | Aktivität ersetzen: alte löschen + Datei aus dem Body hochladen (`?mode=import` Standard ohne Weitergabe an Dritte, `?mode=upload` wie Garmin-Web-Import) → `{ok, deleted, mode, newActivityId, status}` |
| GET | `/v1/accounts/{konto}/workouts` | Workout-Bibliothek lesen; `start`, `limit`, `name_prefix` (Filter auf Namensanfang) |
| POST | `/v1/accounts/{konto}/workouts` | Strukturiertes Workout anlegen (Body = Garmin-Workout-JSON mit `workoutName`, `workoutSegments` …) |
| GET | `/v1/accounts/{konto}/workouts/{id}` | Ein Workout lesen |
| PUT | `/v1/accounts/{konto}/workouts/{id}` | Workout in place ersetzen (ID und Termine bleiben gültig) |
| DELETE | `/v1/accounts/{konto}/workouts/{id}` | Workout löschen |
| POST | `/v1/accounts/{konto}/workouts/{id}/schedule` | Auf einen Tag legen: `{"date": "YYYY-MM-DD"}` |
| GET | `/v1/accounts/{konto}/scheduled-workouts?startDate=…&endDate=…` | Geplante Workouts im Zeitraum |
| DELETE | `/v1/accounts/{konto}/scheduled-workouts/{scheduleId}` | Termin aus dem Kalender nehmen (Vorlage bleibt) |
| GET | `/v1/accounts/{konto}/calendar-events?startDate=…&endDate=…` | Renn-/Ziel-Events lesen |
| POST | `/v1/accounts/{konto}/calendar-events` | Event anlegen (Body = vollständiges Event-JSON mit `eventName`, `eventType`, `date`, `race`, `eventPrivacy` …) |
| PUT | `/v1/accounts/{konto}/calendar-events/{id}` | Event ändern |
| DELETE | `/v1/accounts/{konto}/calendar-events/{id}` | Event löschen |

Hinweise:

- `GET .../activities` liefert die Garmin-Aktivitätsobjekte (wie die Garmin-Weboberfläche). `sortOrder` und
  `excludeChildren` wertet nur der python-Fallback aus; die Personal API liefert die neuesten zuerst.
- `PATCH .../activities/{id}` setzt nur die angegebenen Felder; die Antwort nennt sie unter `"changed"`.
- `POST .../activities/{id}/replace` nimmt die Datei roh im Body (`curl -X POST -H "Authorization: Bearer …" --data-binary @repariert.fit "…/replace?mode=import"`). `import` = Import ohne Weitergabe an Dritte (wie der Import der Garmin-Connect-App), `upload` = wie der Web-Import. Ist die alte Aktivität gelöscht und der Upload scheitert, sagt die Fehlermeldung (502) das ausdrücklich.
- Workouts und Kalender-Events laufen immer über python-garminconnect (kein Personal-API-Weg). Verschachtelte Wiederholungen, Pace-/Watt-/Trittfrequenz-Ziele als Bereich und sekundäre Ziele nimmt Garmin direkt im Workout-JSON an; `childStepId` vergibt Garmin selbst. Für Workouts gelten Garmins Grenzen (z. B. rund 50 Schritte, Distanz-/Zeitbedingungen); abgelehnte Workouts kommen als 502 mit Garmins Meldung zurück.
- Kalender-Events: Garmin akzeptiert nur Daten **bis ein Jahr in der Zukunft** (sonst 400 „Event date must be less than a year in the future"). Als `eventType` funktionieren z. B. `running`, `cycling`, `swimming`, `multi_sport` – `triathlon` lehnt Garmin mit 500 ab. Ein Event braucht ein vollständiges Objekt (z. B. mit `eventPrivacy`), ein Minimal-JSON reicht nicht.
- Fehler kommen als `{"detail": "…"}` mit passendem HTTP-Status (400 Eingabe/Login, 401 Key abgelehnt, 429 Garmin bremst,
  502 Garmin-Fehler, 503 Backend nicht konfiguriert).

Beispiel:

```shell
curl -H "Authorization: Bearer $GATEWAY_TOKEN" \
  "http://garmin-gateway:8080/v1/accounts/default/weights?from=2026-12-01&to=2026-12-25"
```

## Umgebungsvariablen

| Variable | Standard | Bedeutung |
|---|---|---|
| `GATEWAY_TOKEN` | – (Pflicht) | Bearer-Token für alle Clients; `GATEWAY_TOKENS` erlaubt mehrere, kommagetrennt |
| `ACCOUNTS` | `default` | Startkonten, kommagetrennt |
| `DATA_DIR` | `/data` | Ablage für Konten, Keys und Tokens |
| `GARMIN_HTTP_TIMEOUT` | `30` | Zeitlimit für Garmin-Anfragen (Sekunden) |
| `GARMIN_PERSONAL_API_BASE_URL` | `https://personal.connectapi.garmin.com` | Basis-URL der Personal API |
| `GATEWAY_PORT` | `8097` | Host-Port aus `docker-compose.yml` |
| `LOG_LEVEL` | `INFO` | Log-Stufe |

## Entwicklung

```shell
python -m venv .venv
.venv/bin/pip install -r requirements.txt pytest httpx
.venv/bin/python -m pytest -q tests
.venv/bin/uvicorn app.main:app --port 8080
```

Das Image wird bei jedem Push auf `main` über GitHub Actions gebaut und nach `ghcr.io/schwaxi/garmin-gateway:latest`
veröffentlicht.

## Credits und Quellen

- [Garmin Connect Personal API – FAQ](https://support.garmin.com/en-GB/?faq=2JHM59ehOx0XPEWcoAByBA) und
  [Dokumentation](https://developer.garmin.com/gc-developer-program/personal/personal-api)
- [`garmin/connect-personal-api-python`](https://github.com/garmin/connect-personal-api-python) – offizielle
  Referenzbibliothek für die Personal API (Apache-2.0)
- [`cyberjunky/python-garminconnect`](https://github.com/cyberjunky/python-garminconnect) – inoffizielle Bibliothek für
  Login und Schreibzugriffe
- Mitnutzer aus eigenen Projekten:
  [`garmin-renamer`](https://github.com/schwaxi/garmin-renamer),
  [`tanita`](https://github.com/schwaxi/tanita),
  [`openathlete-side-tools`](https://github.com/schwaxi/openathlete-side-tools) (Masseneditor, Garmin-Import und
  Plan-Sync für [OpenAthlete](https://github.com/openathleteorg/openathlete))
- Garmin, Garmin Connect und weitere genannte Marken sind Marken von Garmin Ltd. oder ihren Tochtergesellschaften.

## Lizenz

MIT – siehe [LICENSE](LICENSE).
