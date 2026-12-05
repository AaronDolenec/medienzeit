# Implementationsplan: Medienzeit

## 0. Arbeitsregeln für Claude Code
- Arbeite die Phasen in Abschnitt 11 nacheinander ab. Stoppe nach jeder Phase, zeige Testergebnisse und warte auf Freigabe.
- Bei Unklarheiten fragen, nichts raten. Bibliotheks-APIs im installierten Paket nachprüfen.
- Minimalistisch: keine ORM, kein JS-Framework, kein Node-Build, keine zusätzlichen Dienste, keine ungefragten Features.
- Secrets nur in `.env` (in `.gitignore`), nie loggen.
- UI-Texte deutsch, Code und Kommentare englisch.

## 1. Ziel und Abgrenzung
Reine Anzeige der Mediennutzung eines Kindes für zwei Erwachsene.

| Gerät | Quelle | Anzeige |
|---|---|---|
| Fernseher | FritzBox 6690 Cable, TR-064 | Zeitspannen "im WLAN" |
| Laptop(s) (Windows 11) | eigener Client | Nutzungszeiträume ("am Laptop") und aktive Zeit je Programm |

- Beliebig viele Laptops möglich (jeder mit eigenem Client-Token).
- Vom Laptop wird **nur** erfasst: welches Programm im Vordergrund aktiv genutzt wird, von wann bis wann. Keine WLAN-Zeiten als Anzeige.
- Ziel der UI: auf einen Blick ablesbar, z. B. "gestern 21:00 bis nachts 2:00 am Laptop, heute ab 9:00 wieder".
- Nicht verhandelbar: keine spürbare Last auf Laptop und FritzBox, hohe Verlässlichkeit (keine verlorenen Daten, Ausfälle sichtbar statt stillschweigend).

**Nicht enthalten:** iPad, Sperren/Limits, Änderungen an DNS oder Routing, Fenstertitel, URLs, Tastatureingaben, Screenshots, Push-Nachrichten, Benutzerverwaltung (Zugriff regelt allein die Authentik-Gruppe).

## 2. Architektur
```
FritzBox --TR-064 (Poll 60 s)--> [Container: FastAPI + Collector + SQLite]
Laptop-Client --HTTPS + Token--> Pangolin --> Newt (zu Hause) --> Container
Browser ------HTTPS + OIDC-----> Pangolin --> Newt (zu Hause) --> Container
```
- Der Container läuft im Heimnetz (TR-064 ist nur lokal erreichbar). Normales Bridge-Netz genügt.
- Eine öffentliche URL für UI und Client, damit der Client auch unterwegs senden kann.

## 3. Stack und Struktur
- Server: Python 3.13, FastAPI, uvicorn (**genau 1 Worker**), stdlib `sqlite3` (WAL), `fritzconnection`, `authlib`, `httpx`, `itsdangerous`, `jinja2`, `tzdata`. Versionen pinnen.
- Client: Go, einzige externe Abhängigkeit `golang.org/x/sys/windows`.

```
medienzeit/
  server/app/  main.py config.py db.py collector.py ingest.py auth.py views.py timeline.py
  server/app/templates/  base.html day.html week.html denied.html
  server/app/static/style.css
  server/tests/
  server/requirements.txt  server/seed_demo.py
  client/  main.go win_windows.go segment.go segment_test.go sender.go
  client/  install.ps1 uninstall.ps1
  Dockerfile  compose.yaml  .env.example  config.example.toml  README.md  .gitignore
```

## 4. Konfiguration
`.env`:
```
BASE_URL=https://medienzeit.example.org
FRITZ_ADDRESS=192.168.178.1
FRITZ_USER=
FRITZ_PASSWORD=
OIDC_ISSUER=https://auth.example.org/application/o/medienzeit/
OIDC_CLIENT_ID=
OIDC_CLIENT_SECRET=
OIDC_ALLOWED_GROUP=medienzeit
SESSION_SECRET=
TZ=Europe/Berlin
RETENTION_DAYS=90
BIND_IP=0.0.0.0
#DB_PATH=/data/medienzeit.db       # optional, default shown
#CLIENT_DIR=/app/client            # optional, built Windows client for the install package
```
- `SESSION_SECRET` mindestens 32 Zeichen.
- Fehlende oder ungültige Werte: Start mit verständlicher Fehlermeldung abbrechen (alle Fehler gesammelt).
- Geräte, MAC-Zuordnung und Laptop-Schlüssel werden **im Web** verwaltet (Abschnitt 9a) und liegen in der Datenbank. Die CLI `list` benötigt nur die `FRITZ_*`-Werte.

## 5. Datenmodell
```sql
CREATE TABLE IF NOT EXISTS intervals (
  device TEXT NOT NULL,
  kind   TEXT NOT NULL CHECK (kind IN ('net','app','poll')),
  app    TEXT NOT NULL DEFAULT '',
  start  INTEGER NOT NULL,   -- unix seconds UTC
  end    INTEGER NOT NULL,
  PRIMARY KEY (device, kind, start)
);
CREATE INDEX IF NOT EXISTS idx_intervals_end ON intervals(end);
CREATE TABLE IF NOT EXISTS apps  (exe TEXT PRIMARY KEY, label TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS devices (
  id         TEXT PRIMARY KEY,          -- random, never shown
  name       TEXT NOT NULL,
  type       TEXT NOT NULL CHECK (type IN ('tv','laptop')),  -- tv = any WLAN-only device
  macs       TEXT NOT NULL DEFAULT '',  -- comma separated, upper case
  token_hash TEXT UNIQUE,               -- sha256 hex of the client key (laptops only)
  created    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
```
- `kind`: `net` = Fernseher im WLAN (bzw. Laptop im WLAN, nur für die Warnung), `app` = Laptop-Segment, `poll` = Abdeckung (`_fritz` für die FritzBox, Laptop-ID für Client-Heartbeats).
- `apps` wird beim Ingest befüllt (`exe` → zuletzt gemeldetes `label`).
- Einmal täglich (im Collector-Zyklus) Intervalle mit `end` älter als `RETENTION_DAYS` löschen.

## 6. Collector (FritzBox)
- Hintergrund-Task im FastAPI-Lifespan, alle 60 s, blockierende Aufrufe via `asyncio.to_thread`.
- `FritzHosts(...).get_hosts_attributes()`; relevante Felder `MACAddress`, `Active`. MACs case-insensitiv vergleichen. Ein Gerät ist online, wenn eine seiner MACs aktiv ist.
- Nur konfigurierte Geräte mit MACs speichern, alle anderen verwerfen.
- Last: genau ein TR-064-Aufruf plus ein Abruf der Hostliste pro Minute, eine wiederverwendete Verbindung (nach Fehler neu aufbauen), Timeout 15 s.
- Session-Logik: Gibt es ein `net`-Intervall mit `end >= now - 180`, dann `end = now`, sonst neues Intervall `start = end = now`.
- Jeder erfolgreiche Poll verlängert nach derselben Logik `device='_fritz', kind='poll'`. Nicht abgedeckte Zeit ist eine **Datenlücke**, nicht "offline".
- Fehler: loggen, nächster Zyklus. Der Server darf nie abstürzen.
- CLI `python -m app.collector list`: zeigt Name, IP, MAC, aktiv aller Hosts (Diagnose; im Web gibt es dieselbe Liste).
- Die letzte Hostliste bleibt im Speicher und dient der Verwaltung als Auswahlliste (kein zusätzlicher FritzBox-Abruf). Geräte werden je Zyklus aus der Datenbank gelesen.

## 7. Ingest-API
`POST /api/ingest`, Header `Authorization: Bearer <Client-Schlüssel>`
```json
{"segments":[{"start":1796464800,"end":1796464860,"exe":"chrome.exe","label":"Google Chrome"}]}
```
- Der Schlüssel bestimmt den Laptop: SHA-256 des Schlüssels in `devices.token_hash` nachschlagen, sonst 401.
- Limits: Body 256 KB, 500 Segmente, `0 <= end-start <= 86400`, `end <= now+300`, `end` nicht älter als die Aufbewahrung, `exe`/`label` 1–128 Zeichen.
- Idempotent: Upsert auf `(device,'app',start)`, `end = max(alt, neu)`, `app` = neu.
- Eine leere Liste ist gültig (Heartbeat). Jeder gültige Request setzt `state.agent_last_seen:<id>` und verlängert `(<id>,'poll')` mit derselben 180-s-Logik wie beim Collector.
- Antwort `{"accepted": n}`.

## 8. Authentifizierung
- OIDC Authorization Code Flow mit PKCE über Authlib, Discovery aus `OIDC_ISSUER`.
- Redirect-URI fest aus `BASE_URL` + `/auth/callback`.
- Zugriff nur, wenn der Gruppen-Claim (`OIDC_GROUPS_CLAIM`, Standard `groups`) mindestens eine Gruppe aus `OIDC_ALLOWED_GROUP` (kommagetrennt) enthält, sonst 403 (`denied.html`). Claim als Liste oder einzelner String; fehlt er im ID-Token, wird der UserInfo-Endpunkt gefragt (gleicher `sub` Pflicht). Scopes über `OIDC_SCOPES` (Standard `openid profile email`).
- Signiertes Session-Cookie: HttpOnly, Secure, SameSite=Lax, 7 Tage. Logout unter `/auth/logout`.
- Ohne Session erreichbar sind nur `/auth/*`, `/healthz`, `/static/*`, `/api/ingest` (Token). Keine Debug- oder Bypass-Schalter, OpenAPI/Docs deaktivieren.
- Umsetzung: Starlette `SessionMiddleware` (itsdangerous) + Login-Middleware nach dem Prinzip "standardmäßig gesperrt". Scope `openid profile email` (bei Authentik liefert `profile` den `groups`-Claim). Die 7 Tage gelten ab Login (absolut, `login_at` in der Session).
- Die Gruppe wird beim Login geprüft. Entzug in Authentik wirkt spätestens nach 7 Tagen bzw. beim nächsten Login.
- Logout beendet nur die Medienzeit-Session; die Authentik-Session bleibt, "Wieder anmelden" geht dann ohne Passwort.
- `next` nach dem Login nur als lokaler Pfad (Schutz vor offener Weiterleitung).

## 9. Web-UI
Serverseitig gerendert, ohne JavaScript, ohne externe Assets. Mobile first (iPhone), max. 720 px, System-Schrift, CSS-Variablen, Hell/Dunkel über `prefers-color-scheme`, Ziffern mit `tabular-nums`. Heutige Ansicht lädt per Meta-Refresh alle 60 s neu.

**Begriffe**
- **Sitzung** (Laptop): aktive Segmente, zwischen denen höchstens 10 min Pause liegen, zusammengefasst. Für Grafik und Liste ("am Laptop von – bis").
- **Aktive Zeit**: Summe der tatsächlichen Segmente (ohne Pausen). Für Summen und Programme.
- Sitzungen und Spannen, die über Mitternacht gehen, werden **nicht** zerschnitten angezeigt, nur für Tagessummen anteilig gezählt.

**Tagesansicht `/?d=YYYY-MM-DD`** (Startseite = heute)
- Kopf: "Medienzeit", Navigation `‹ Datum ›`, "Heute", Umschalter Tag/Woche, Abmelden.
- Eine Karte je Gerät:
  - Name, Status ("am Laptop seit 09:02" / "zuletzt 02:13" bzw. TV "im WLAN seit 14:02" / "offline seit 15:37"), große Tagessumme ("4 h 12 min aktiv" bzw. "2 h 05 min im WLAN").
  - **Zeitleiste "Vorabend + Tag"**: von 18:00 des Vortags bis 24:00 (30 h), Mitternacht als deutliche Linie, Vorabend abgeblendet und beschriftet ("gestern"). Marken 18/0/6/12/18/24 Uhr. So ist "gestern 21:00 bis nachts 2:00" ein zusammenhängender Balken.
  - **Liste der Sitzungen** als ganze Spannen mit Tagesbezug, je Sitzung die Top-3-Programme:
    `gestern 21:04 – 02:13 · 5 h 09 min · Minecraft, Google Chrome`
    `09:02 – jetzt · 1 h 20 min · Google Chrome`
  - Laptop: Programme des Tages absteigend mit Dauer und Balken (Top 8, Rest in `<details>`).
  - Fernseher: Beschriftung "im WLAN" (nicht "genutzt").
- Datenlücken (FritzBox nicht erreicht) schraffiert, beschriftet in der Legende.
- Laptop mit konfigurierten MACs: Zeiten "im WLAN, aber Client meldet sich nicht" (FritzBox `net` ohne Client-`poll`, mind. 10 min) als auffällige Warnmarkierung in der Zeitleiste und als Hinweis auf der Karte.
- Hinweis oben, wenn der letzte erfolgreiche FritzBox-Poll älter als 5 min ist.

**Wochenansicht `/week?d=...`** ("Verlauf", Montag bis Sonntag)
- Zeilen = Tage chronologisch von oben nach unten, Spalten = 0–24 Uhr. Ein Abend, der über Mitternacht geht, endet rechts in einer Zeile und läuft direkt darunter links weiter (Lesefluss).
- Eine Karte je Gerät (auf dem iPhone lesbarer als mehrere Spuren pro Zeile), je Tag eine Zeile mit Tagessumme rechts. Klick auf eine Zeile öffnet den Tag.
- Aktueller Status ("aktiv seit …") nur in der Ansicht für heute.
- Darunter Wochensummen und Top-8-Programme.

```
Laptop                             heute 4 h 12 min aktiv
 18   21    0    3    6    9   12   15   18   21   24
 ░░░░░▓▓▓▓▓|▓▓▓▓░░░░░░░░░░░▓▓▓▓▓▓░░░░░░░░░░░░░░░░░░░
 gestern   |heute
 gestern 21:04 – 02:13 · 5 h 09 min · Minecraft, Chrome
 09:02 – jetzt         · 1 h 20 min · Chrome
```

**Berechnung (`timeline.py`, reine Funktionen)**
- Intervalle an lokalen Tagesgrenzen (`zoneinfo`) und an "jetzt" abschneiden (für Summen).
- Tageslänge aus den Zeitstempeln berechnen (Sommerzeit: 23 oder 25 h); Achsenpositionen ebenfalls aus Zeitstempeln.
- Überlappungen vor dem Summieren zusammenführen.
- Sitzungen bilden (Pause ≤ 10 min), Tagesbezug relativ zum angezeigten Tag ("gestern", "morgen" bei Bedarf).
- Barrierearm: Kontrast ausreichend, Information nie nur über Farbe; Zeitleisten haben eine Textalternative (die Sitzungsliste).

## 9a. Verwaltung (`/admin`)
Für Laien bedienbar (auch ohne Technikkenntnisse), serverseitig gerendert, ohne JavaScript. Jede angemeldete Person darf verwalten.
- **Übersicht:** alle Geräte mit Art, zugeordneten FritzBox-Geräten bzw. "Client zuletzt gemeldet". Formular "Gerät hinzufügen" (Name, Art: "Gerät im WLAN (z. B. Fernseher, Konsole)" oder "Windows-Laptop mit Programm").
- **Gerät bearbeiten:** Name ändern; FritzBox-Geräte per Häkchen zuordnen (Liste aus dem letzten Abruf: Name, IP, MAC, "jetzt aktiv"; Tipp: Gerät einschalten, dann steht es oben); MAC zusätzlich von Hand eintragbar; Löschen mit Bestätigungs-Häkchen (löscht auch die erfassten Zeiten).
- **Laptop:** Knopf "Installationspaket herunterladen" erzeugt einen neuen Schlüssel (der alte wird ungültig) und liefert ein ZIP: `medienzeit.exe`, `config.json` (Server-URL, Schlüssel), `install.ps1`, `uninstall.ps1`, `Installieren.cmd`, `Deinstallieren.cmd`, `Anleitung.txt`. Nur der Hash wird gespeichert.
- Schutz: POST nur mit `Origin`/`Referer` = `BASE_URL` (zusätzlich zu SameSite=Lax), alle Eingaben serverseitig geprüft.

## 10. Windows-Client
Ein Go-Programm ohne Fenster: `GOOS=windows GOARCH=amd64 go build -ldflags "-H=windowsgui -s -w"`. Build in einem `golang`-Container, Befehl ins README.

**Erfassung (alle 5 s)**
- Vordergrundprozess: `GetForegroundWindow` → `GetWindowThreadProcessId` → `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` → `QueryFullProcessImageNameW`. Nur Dateiname, kleingeschrieben.
- Bei `applicationframehost.exe` über `EnumChildWindows` den eigentlichen App-Prozess ermitteln.
- `label` aus der `FileDescription` der Versionsinfo, Fallback Dateiname. Kein Zugriff: `unbekannt`. Label je Pfad im Speicher cachen (nur bei Programmwechsel nachschlagen).
- **Niemals** `GetWindowText` aufrufen. Keine weiteren Daten erfassen (kein Netzwerk-, Prozesslisten- oder Hardware-Scan).
- Aktiv, wenn nicht gesperrt (kein Vordergrundfenster, `lockapp.exe`, `logonui.exe` = inaktiv) und
  - letzte Eingabe < 300 s, **oder**
  - `CallNtPowerInformation(SystemExecutionState)` meldet `ES_DISPLAY_REQUIRED` (Video) und letzte Eingabe < 120 min.
  - "Letzte Eingabe" = jüngster Zeitpunkt aus `GetLastInputInfo` (Maus/Tastatur/Touch) und XInput-Controllern (`XInputGetState`, Änderung von `dwPacketNumber`, über `xinput1_4.dll` per `windows.NewLazySystemDLL`, keine weitere Abhängigkeit; fehlt die DLL, wird XInput ignoriert).
- Segment verlängern bei gleichem Programm und höchstens 15 s Abstand, sonst neues Segment (deckt Standby ab).
- Performance-Budget: ein Tick = eine Handvoll Win32-Aufrufe, keine Schleifen über Prozesse, kein Polling schneller als 5 s, Ziel < 10 MB RAM und ~0 % CPU im Mittel. Timer pausieren nicht künstlich, Standby wird über die Lücke erkannt.

**Senden (alle 60 s)**
- Abgeschlossene Segmente plus das laufende, max. 500 je Request, Timeout 10 s, nur HTTPS. Auch ohne Segmente senden (Heartbeat), solange der Benutzer angemeldet ist.
- Bei Fehlern exponentielles Backoff bis max. 10 min, dann normal weiter.
- Abgeschlossene erst nach 2xx löschen. Puffer atomar in `%LOCALAPPDATA%\Medienzeit\buffer.json`, max. 5000 Segmente.
- Single-Instance-Mutex, kleines rotierendes Logfile.
- `segment.go` ist plattformunabhängig und getestet.

**Konfiguration** `C:\ProgramData\Medienzeit\config.json`: `server_url`, `token` (kommt fertig aus dem Installationspaket).

**`Installieren.cmd`** (Doppelklick, fordert Administratorrechte an) → `install.ps1`
- Exe nach `C:\Program Files\Medienzeit\` (Zone-Markierung entfernen), `config.json` nach `C:\ProgramData\Medienzeit\`; ACL: Administratoren/SYSTEM Vollzugriff, Benutzer nur lesen.
- Geplante Aufgabe für **alle Benutzer** (Gruppe `Benutzer` per SID, Interactive, RunLevel Limited): bei Anmeldung, Wiederholung alle 5 min, `MultipleInstances Parallel` (bei Gruppen-Aufgaben würde `IgnoreNew` die Sitzung eines zweiten Benutzers blockieren; Doppelstarts verhindert der Mutex `Local\MedienzeitClient` je Sitzung), kein Zeitlimit, auch im Akkubetrieb, `StartWhenAvailable`. Kein Benutzername nötig. Hinweis: Auch Erwachsene, die den Laptop nutzen, werden erfasst.
- Listet die lokalen Administratorkonten mit dem Hinweis, dass diese den Client entfernen können (das Kind sollte ein Standardkonto nutzen).
- Meldungen auf Deutsch, am Ende "Fertig – Fenster mit Enter schließen".
- `uninstall.ps1` entfernt alles.

Akzeptiertes Restrisiko: Der Benutzer kann den Prozess beenden oder Token und Puffer lesen. Die Aufgabe startet den Client neu, die UI zeigt Ausfälle.

## 11. Phasen und Abnahme
1. **Gerüst:** Config, DB, Collector, `list`-CLI. Test: Session-Logik mit gemockter FritzBox, inkl. Ausfall.
2. **UI:** `main.py` (App-Factory: `uvicorn app.main:create_app --factory --workers 1`; Lifespan mit Collector, `/healthz`), `timeline.py`, Tag/Woche, `seed_demo.py` (TV + 2 Laptops, inkl. Abend über Mitternacht). Tests: Mitternacht, Sitzung über Mitternacht in Liste und 30-h-Leiste, 29.03.2026, 25.10.2026, Überlappungen, Sitzungsbildung (Pause 10 min).
3. **OIDC:** Tests: ohne Session Redirect, falsche Gruppe 403.
4. **Verwaltung + Ingest:** Geräte in der DB, `/admin`, Installationspaket, `/api/ingest`. Tests: Geräte anlegen/ändern/löschen, MAC-Prüfung, Origin-Prüfung, Paket enthält Schlüssel und alter Schlüssel ist ungültig, Ingest 401, Schlüssel ordnet richtigem Laptop zu, Limits, doppeltes Senden ändert Summen nicht.
5. **Client:** Go-Tests, Cross-Build, Installationsskripte.
6. **Deployment:** Dockerfile (Build-Stufe `golang` baut den Client ins Image, `python:3.13-slim`, non-root, `read_only`, Volume `/data`, tmpfs `/tmp`, Healthcheck), `compose.yaml` (`restart: unless-stopped`, Port `${BIND_IP}:8000:8000`), README.

**Manuelle Abnahme auf dem Laptop**
- [ ] 10 min YouTube ohne Eingabe zählt als aktiv
- [ ] Spiel nur mit Xbox-kompatiblem Controller (falls genutzt) zählt als aktiv
- [ ] Task-Manager: Client im Mittel ~0 % CPU, < 10 MB RAM
- [ ] Sperren und Standby zählen nicht
- [ ] WLAN 10 min aus: Daten werden nachgesendet
- [ ] Store-App erscheint mit richtigem Namen
- [ ] Standardbenutzer kann Aufgabe, Exe und Config nicht ändern
- [ ] Nach Neustart läuft der Client automatisch

## 12. README: manuelle Einrichtung
**FritzBox**
- Zugriff für Anwendungen (TR-064) in den Netzwerkeinstellungen zulassen.
- Eigenen Benutzer ohne Internetzugriff anlegen, mit Recht "FRITZ!Box Einstellungen". Das Recht ist weitreichend: starkes, einmaliges Passwort.

**Fernseher (vor Phase 1 testen)**
- Ausschalten, 15 min warten, in der FritzBox prüfen. Bleibt er online, ist die Anzeige für den TV nicht aussagekräftig: dann Rücksprache.

**Laptop**
- Kind nutzt ein Standardkonto ohne Adminrechte.
- Nur wenn `macs` für die Client-Warnung genutzt werden: für das Heim-WLAN "Zufällige Hardwareadressen" deaktivieren.
- In Medienzeit unter Verwaltung den Laptop anlegen, Installationspaket herunterladen, auf dem Laptop mit einem Administratorkonto entpacken und `Installieren.cmd` doppelklicken.
- Prozessorarchitektur prüfen (bei ARM `GOARCH=arm64`).

**Authentik**
- OAuth2/OpenID-Provider (confidential, Signaturschlüssel gesetzt), Redirect-URI `<BASE_URL>/auth/callback` (strict).
- Anwendung mit Slug `medienzeit`, Gruppe `medienzeit` mit beiden Erwachsenen an die Anwendung binden.

**Pangolin**
- HTTP-Resource auf `http://<Docker-Host>:8000` über den Newt zu Hause.
- Pangolin-eigene Authentifizierung für diese Resource deaktivieren (die App prüft OIDC bzw. Token selbst).
