# Umstellung auf den Garmin Gateway

Stand: 25.12.2026. Sicherungen liegen unter `\\NAS\backup\garmin-gateway-migration-2026-12-25`,
Git-Tags `pre-garmin-gateway` in `garmin-renamer`, `tanita` und `openathlete-bulk-editor`.

## Ablauf auf Unraid

Alle Befehle im Unraid-Terminal (oder per SSH). Der gemeinsame Token steht in
`/mnt/user/appdata/garmin-gateway/.env` (`GATEWAY_TOKEN`) und muss in allen Stacks derselbe sein.

### 1. Gemeinsames Docker-Netz anlegen

```bash
docker network create garmin-net
```

### 2. Gateway starten

Compose und `.env` liegen bereits vorbereitet unter `/mnt/user/appdata/garmin-gateway/`
(im Docker Compose Manager als Stack `garmin-gateway` anlegen oder dort starten):

```bash
cd /mnt/user/appdata/garmin-gateway
docker compose up -d
docker logs -f garmin-gateway   # bis "Uvicorn running on http://0.0.0.0:8080"
```

Prüfen (Token aus der `.env`):

```bash
TOKEN=$(grep '^GATEWAY_TOKEN=' /mnt/user/appdata/garmin-gateway/.env | cut -d= -f2-)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8097/v1/status
```

### 3. Vorhandene Garmin-Anmeldung übernehmen (optional)

Die Tokens des Renamers wurden vom Container als `root` mit Rechten `600` angelegt und sind per
SMB nicht lesbar. Sie lassen sich vor dem Entfernen des alten Containers ins Gateway kopieren –
dann ist keine neue Garmin-Anmeldung nötig:

```bash
mkdir -p /mnt/user/appdata/garmin-gateway/accounts/default/garmin-tokens
docker cp garmin-renamer:/config/garmin-tokens/. /mnt/user/appdata/garmin-gateway/accounts/default/garmin-tokens/
docker restart garmin-gateway
```

Klappt das nicht, nach der Umstellung einfach im Renamer (Übersicht → Garmin Connect) neu
mit E-Mail/Passwort/MFA anmelden; die Tokens landen dann im Gateway.

### 4. Personal-API-Key im Gateway hinterlegen

Der Key aus `openathlete-editor` (`data/garmin-key.json`) ist per SMB ebenfalls gesperrt. Am
einfachsten nach Schritt 7 im Editor unter *Garmin-Import → Namen aus Garmin übernehmen* eintragen
(dort wird er direkt ins Gateway gespeichert). Alternativ vorab per Terminal aus dem laufenden
Container holen und ins Gateway schreiben:

```bash
curl -s -X PUT http://127.0.0.1:8097/v1/accounts/default/personal-api-key \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d "{\"api_key\":\"$(docker exec openathlete-editor cat /data/garmin-key.json | sed -E 's/.*\"apiKey\":\"([^\"]+)\".*/\1/')\"}"
```

Antwort: `"configured": true, "ok": true` (sonst steht die Ursache in `message`). Der Key läuft
laut Garmin nach der beim Erzeugen gewählten Frist ab (30/90/180/365 Tage) und muss dann erneuert
werden. Im Modus `auto` liest der Gateway so lange über `python-garminconnect` weiter.

### 5. garmin-renamer umstellen

Der bisherige Container stammt aus einer Unraid-Vorlage. Zuerst den alten Container stoppen und
entfernen (Daten bleiben unter `/mnt/user/appdata/garmin-renamer`), dann als Compose-Stack starten.
`docker-compose.yml` und `.env` liegen vorbereitet unter
`\\NAS\backup\garmin-gateway-migration-2026-12-25\fertig\` bzw. im Repo.

```bash
# alten Container entfernen (Name muss frei werden)
docker rm -f garmin-renamer
# Stack anlegen/starten – Compose + .env mit GARMIN_GATEWAY_TOKEN in den Projektordner legen
```

Im Docker Compose Manager einen Stack `garmin-renamer` mit dem Repo-Compose anlegen und in dessen
`.env` `GARMIN_GATEWAY_TOKEN` (aus `fertig\garmin-renamer.env`) eintragen. Danach
`http://<unraid-ip>:8085` öffnen: Unter *Übersicht → Garmin Connect* muss der Gateway-Status
erscheinen (angemeldet oder Anmeldeformular). Regeln, Zonen und Zähler bleiben erhalten.

### 6. tanita umstellen

Im bestehenden Tanita-Stack das Compose aus `fertig\tanita-docker-compose.yml` übernehmen, in der
`.env` `GARMIN_GATEWAY_TOKEN` ergänzen und neu bauen:

```bash
docker compose up -d --build
```

Tanita baut das Image direkt aus `github.com/schwaxi/tanita#main`. Das alte Token-Verzeichnis
(`/mnt/user/appdata/garmin-renamer/garmin-tokens`) ist nicht mehr eingebunden.

### 7. OpenAthlete-Stack umstellen

Das Compose aus `fertig\openathlete-docker-compose.yml` übernehmen (Editor hat jetzt
`GARMIN_GATEWAY_*`, hängt zusätzlich im Netz `garmin-net`; oben kommt `garmin-net: external: true`
dazu). In der bestehenden `.env` des Stacks die Zeilen aus `fertig\openathlete.env-ergaenzen.txt`
ergänzen (dasselbe `GARMIN_GATEWAY_TOKEN`). Dann:

```bash
docker compose up -d
docker compose pull editor && docker compose up -d editor
```

Der Editor läuft mit `ghcr.io/schwaxi/openathlete-side-tools:latest` (früher `openathlete-bulk-editor`, ab 1.7.0 umbenannt; die UI heißt „OpenAthlete Side Tools“). Unter
`http://<unraid-ip>:8096` → *Garmin-Import → Namen aus Garmin übernehmen* muss der Key als
„im Gateway gespeichert (…)“ erscheinen; falls nicht, dort eintragen. OpenAthletes eigene
Garmin-Integration (`GARMIN_PERSONAL_API_ENABLED`, `GARMIN_CLIENT_ID` …) bleibt unverändert.

### 8. Prüfen

```bash
TOKEN=$(grep '^GATEWAY_TOKEN=' /mnt/user/appdata/garmin-gateway/.env | cut -d= -f2-)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8097/v1/status
```

- `accounts.default.python.status` = `ok` (sonst im Renamer anmelden)
- `accounts.default.personal.ok` = `true` (sonst Key prüfen/erneuern)
- Renamer: *Vorschau laden* → Aktivitäten erscheinen.
- Editor: *Unterschiede suchen* → Liste erscheint.
- Tanita: Statuszeile *Garmin Connect* zeigt den angemeldeten Nutzer; Upload einer Test-Messung.

### Rollback

1. Neue Compose-Stacks stoppen (`garmin-gateway`, `garmin-renamer`, `tanita`, `editor`).
2. In den drei Repos den Tag `pre-garmin-gateway` auschecken bzw. Images davon bauen/starten.
3. Sicherungen aus `\\NAS\backup\garmin-gateway-migration-2026-12-25\appdata-*` zurückkopieren
   (nur nötig, wenn Daten verändert wurden). `garmin-key.json` und `garmin-tokens` waren per SMB
   nicht lesbar und sind im Backup nicht enthalten – die Originale liegen weiter in den Containern
   bzw. können über `docker cp` gesichert werden, solange die alten Container existieren.
