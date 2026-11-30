# Railway Ist-Zustand vor IaC-Migration (Stand 2026-11-30, nur nicht geheime Werte)

Quelle: `railway status --json` (serviceManifest des aktiven Deployments) und `railway volume list`.
Keine Variablen, keine Secrets. Alte `railway.json` in beiden Repos bleiben unverändert erhalten.

Gespeicherter Config-File-Pfad: in allen drei Diensten NICHT gesetzt
(`railway config migrate status`: "No services in production read Config as Code").
`propertyFileMapping` der Deployments zeigt: Builder, Dockerfile, Healthcheck, Restart, Replicas
(und Draining im Backend) werden aus der `railway.json` im Repo gelesen.

| | auto-ki-backend | auto-ki-web | auto-ki-app |
|---|---|---|---|
| Projekt | successful-prosperity | delightful-prosperity | delightful-prosperity |
| Umgebung | production | production | production |
| Repo / Branch | EsadUenal/auto-ki-backend / master | EsadUenal/auto-ki-web / master | EsadUenal/auto-ki-web / master |
| Builder | DOCKERFILE, /Dockerfile, buildEnvironment V3 | gleich | gleich |
| Start-/Buildbefehl, Root | nicht gesetzt | nicht gesetzt | nicht gesetzt |
| Healthcheck / Timeout | /health / 300 s | /healthz / 100 s | /healthz / 100 s |
| Restart | ON_FAILURE, max 10 | ON_FAILURE, max 10 | ON_FAILURE, max 10 |
| Draining | 90 s | nicht gesetzt | nicht gesetzt |
| Replicas / Region | 1 / europe-west4-drams3a | 1 / europe-west4-drams3a | 1 / europe-west4-drams3a |
| Domain | api.getenfal.de | getenfal.de | app.getenfal.de |
| Volume | auto-ki-backend-volume, Mount /data, READY, 376/500 MB | keins | keins |
| Aktives Deployment | 72984e1 | 2ae2df7 | 2ae2df7 |

## Rücknahme (korrigiert 2026-11-30)

Ausgangslage beider Projekte: kein gespeicherter Config-Pfad; Builder, Restart und Draining standen NICHT
in den gespeicherten Dienst-Einstellungen (Plan: `null`), sondern wurden zur Deploy-Zeit aus `railway.json`
gelesen. Die Volume-Region (europe-west4-drams3a) und der Mount `/data` waren gespeichert.

Grenzen:
- `migrate undo` stellt nur einen bei `cutover` gesicherten Pfad wieder her; hier gab es keinen. Cutover wird nicht gebraucht.
- Die alte `railway.json` ist nach Ende der Unterstuetzung (CLI: 2026-12-01, Doku: 2027-01-01, ungeklaert)
  KEIN belastbarer Rueckweg.
- `railway config partials release <name>` (erst `--dry-run`) gibt nur die IaC-Eigentuemerschaft frei; die Ressourcen
  laufen weiter, Werte bleiben wie zuletzt angewendet. Ein Wiederanwenden der alten Datei kann Eigentum zurueckholen.
- Eine dokumentierte Funktion "apply rueckgaengig" wurde nicht gefunden.

Belastbarer Rueckweg: Die Werte der Tabelle oben stehen in dieser Datei. Nach Release der Eigentuemerschaft
koennen sie im Dashboard bzw. mit einer korrigierten Datei per Plan/Apply wiederhergestellt werden.
Das Volume darf dabei nie aus der Datei entfernt oder abgehaengt werden (Plan zeigte sonst "mountPath /data -> null").
