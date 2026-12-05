# Medienzeit

Zeigt zwei Erwachsenen auf einen Blick, wann das Kind am Fernseher bzw. am Laptop war:
Fernseher über die FritzBox (Zeiten im WLAN), Windows-Laptops über ein kleines Hintergrundprogramm
(welches Programm wann aktiv genutzt wurde). Geräte werden im Web unter **Verwaltung** eingerichtet.

## Einrichtung (einmalig)

### 1. FritzBox
- *Heimnetz → Netzwerk → Netzwerkeinstellungen*: „Zugriff für Anwendungen zulassen“ (TR-064) aktivieren.
- *System → FRITZ!Box-Benutzer*: eigenen Benutzer anlegen, nur mit dem Recht „FRITZ!Box Einstellungen“,
  ohne Internetzugriff. Das Recht ist weitreichend: starkes, einmaliges Passwort verwenden.

### 2. Authentik
- OAuth2/OpenID-Provider anlegen: *confidential*, Signaturschlüssel gesetzt,
  Redirect-URI `https://<BASE_URL>/auth/callback` (strict), Scopes `openid profile email`
  (der Scope `profile` liefert den `groups`-Claim).
- Anwendung mit Slug `medienzeit` anlegen; Gruppe `medienzeit` mit beiden Erwachsenen an die Anwendung binden.
- Issuer-URL: `https://<authentik>/application/o/medienzeit/`.
- **Gruppen-Claim:** Die App liest die Gruppen aus dem Claim `OIDC_GROUPS_CLAIM` (Standard `groups`,
  Liste von Gruppennamen). Zugang hat, wer mindestens eine Gruppe aus `OIDC_ALLOWED_GROUP` hat (mehrere
  mit Komma trennen). Eigenes Property-Mapping in Authentik, z. B. Scope `groups`:
  `return {"groups": [g.name for g in request.user.ak_groups.all()]}` – dann `OIDC_SCOPES=openid profile email groups`.
  Steht der Claim nicht im ID-Token, fragt die App den UserInfo-Endpunkt ab.

### 3. Server (im Heimnetz, TR-064 ist nur lokal erreichbar)
Das fertige Image `ghcr.io/aarondolenec/medienzeit:latest` (amd64 und arm64) baut GitHub Actions bei
jedem Push auf `main`.

**Portainer:** *Stacks → Add stack → Repository*, URL `https://github.com/AaronDolenec/medienzeit`,
Compose path `compose.yaml`. Unter *Environment variables* die Werte aus `.env.example` eintragen
(`SESSION_SECRET`: `openssl rand -hex 32`). Optional „Automatic updates“ aktivieren und für neue Images
„Re-pull image“ wählen.

**Ohne Portainer:**
```sh
cp .env.example .env      # Werte eintragen
docker compose up -d
docker compose logs -f    # bei Fehlern in den Variablen steht hier, was fehlt
```
Die Daten liegen im Docker-Volume `medienzeit-data` (SQLite). Für Laptops mit ARM-Prozessor das Image
selbst bauen: `docker build --build-arg CLIENT_ARCH=arm64 -t ghcr.io/aarondolenec/medienzeit:latest .`

Diagnose der FritzBox-Verbindung (zeigt alle bekannten Geräte):
```sh
docker compose exec medienzeit python -m app.collector list
```

### 4. Pangolin
- HTTP-Resource auf `http://<Docker-Host>:8000` über den Newt zu Hause.
- Pangolin-eigene Authentifizierung für diese Resource **deaktivieren** (die App prüft OIDC bzw. den
  Client-Schlüssel selbst; der Laptop muss `/api/ingest` ohne Browser-Login erreichen).

### 5. Geräte im Web einrichten
- **Fernseher/Konsole:** *Verwaltung → Gerät hinzufügen → „Gerät im WLAN“*, dann in der FritzBox-Liste das
  passende Gerät anhaken. Vorher einschalten, dann steht es oben als „● an“.
  Vorab prüfen: Gerät ausschalten, 15 min warten – es sollte in der Liste dann „aus“ sein. Bleibt es
  dauerhaft „an“ (Standby mit WLAN), sind die Zeiten für dieses Gerät nicht aussagekräftig.
- **Laptop:** *Verwaltung → Gerät hinzufügen → „Windows-Laptop mit Programm“*, auf der Geräteseite
  „Installationspaket herunterladen“ und der Anleitung dort folgen (ZIP entpacken, `Installieren.cmd`).
  Das Kind sollte ein Standardkonto ohne Administratorrechte nutzen. Für die optionale Warnung
  „im WLAN, aber Programm meldet sich nicht“ den Laptop zusätzlich in der FritzBox-Liste anhaken und im
  Laptop für das Heim-WLAN „Zufällige Hardwareadressen“ ausschalten.

## Entwicklung
```sh
# Server-Tests
docker run --rm -v "$PWD/server:/src" -w /src python:3.13-slim \
  sh -c 'pip install -q -r requirements.txt -r requirements-dev.txt && python -m pytest -q'
# Client-Tests und Windows-Build
docker run --rm -v "$PWD/client:/src" -w /src golang:1.27.4 \
  sh -c 'go test ./... && GOOS=windows GOARCH=amd64 go build -trimpath -ldflags "-H=windowsgui -s -w" -o medienzeit.exe .'
# Demo-Daten in eine leere Datenbank (DB_PATH setzen)
python seed_demo.py
```

## Was erfasst wird – und was nicht
- Fernseher: nur, wann er laut FritzBox im WLAN ist.
- Laptop: Dateiname und Beschreibung des Programms im Vordergrund, Beginn und Ende aktiver Nutzung
  (Eingabe in den letzten 5 min oder Video mit eingeschaltetem Bildschirm). **Keine** Fenstertitel,
  Webseiten, Eingaben oder Screenshots.
- Daten älter als `RETENTION_DAYS` werden täglich gelöscht.
