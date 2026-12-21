# Railway-Konfiguration (Infrastructure as Code)

`railway.ts` beschreibt nur die hier genannten Ressourcen dieses Repos (benannter `partial`).
Variablen sind `unmanaged` (IaC liest und schreibt sie nie). Die alte `railway.json` wurde am 2026-11-30 entfernt
(alle ihre Werte stehen als Dienst-Einstellungen bzw. Plattform-Standard; siehe unten).

## Plan / Apply reproduzieren (angewandt am 2026-11-30)

Voraussetzungen: Railway-CLI >= 5.42.1 (getestet 5.71.0), angemeldet und mit dem Projekt verknuepft;
SDK `railway@3.20.1` NICHT im Repo installieren, sondern in einem eigenen Arbeitsordner:

1. Arbeitsordner anlegen, `npm init -y`, `"type": "module"` in dessen `package.json` setzen,
   `npm install railway@3.20.1 --ignore-scripts`.
2. Kopie dieser `railway.ts` nach `<Arbeitsordner>/<name>/.railway/railway.ts` legen (Hash mit der Repo-Datei vergleichen).
3. PowerShell: Umgebungsvariable `_` auf den vollstaendigen Pfad der `railway.exe` setzen (das SDK liest die
   CLI-Version darueber; in Git Bash zeigt `_` auf ein Shell-Skript und der Check scheitert).
4. Im verknuepften Repo-Ordner:
   `railway config plan --file <Kopie> --environment production --verbose --out <plan>`
   Plan pruefen. Jede Loeschung oder Aenderung an Volume, Mount, Domains, Quelle oder Variablen ist ein Stopp-Punkt.
5. `railway config apply --plan <plan> --environment production --yes`

## Ressourcen und Ownership

- Backend (`partial = "auto-ki-backend"`): Dienst `auto-ki-backend` UND Volume `auto-ki-backend-volume`
  (Mount `/data`, 5000 MB, Region europe-west4-drams3a; am 2026-12-21 von 500 auf 5000 MB erweitert, Hobby-Plan-Maximum laut Plan-Limit `maxSizeMB`). Das Volume muss dauerhaft in der Datei stehen und mit
  unveraenderter Identitaet, Groesse, Region und Mount gefuehrt werden. Ohne den Eintrag plante IaC das Abhaengen
  des Mounts. Entfernen aus der Datei kann zum Abhaengen/Loeschen fuehren.
- Frontend (`partial = "auto-ki-web"`): Dienste `auto-ki-app` und `auto-ki-web` (gleiches Repo, zwei Domains).

## Volume-Groesse (Stand 2026-12-21)

- `sizeMB: 5000` entspricht dem Maximum des aktiven Hobby-Plans (Plan-Limit `volumes.maxSizeMB = 5000`,
  gelesen ueber die Railway-API). 5120 waere ueber dem Limit.
- Erweitert am 2026-12-21 per `config plan`/`config apply` mit genau einer Aenderung
  (`Resize volume auto-ki-backend-volume from 500MB to 5000MB`, 0 add, 0 destroy). Volume-ID, Mount `/data`,
  Region und Dienstzuordnung blieben gleich. Das Apply loeste ein Deployment desselben Quellstands aus
  (Neustart, wenige Sekunden nicht erreichbar).
- Verkleinern unterstuetzt Railway nicht. Eine Datei mit kleinerem `sizeMB` plant IaC als destruktiv: Stopp-Punkt,
  niemals mit `--confirm-destructive` anwenden.
- Abrechnung laut Railway-Doku nach tatsaechlich belegtem Speicher (0,15 USD/GB/Monat), nicht nach der
  bereitgestellten Groesse.

## Bekannte Grenzen

- Restart-Policy (On Failure, max. 10) steht NICHT in der IaC-Datei. Die Railway-Dokumentation fuehrt dafuer kein IaC-Feld;
  das SDK-Typfeld wurde zwar uebertragen, aber nicht gespeichert. Sie wird ueber die Dienst-Einstellungen bzw. den
  Plattform-Standard ("On Failure, max. 10 restarts") verwaltet; das Dashboard zeigt bei allen drei Diensten On Failure / 10.
  Ein ausdrueckliches Speichern des unveraenderten Wertes ist im Dashboard nicht moeglich (keine Aenderung wird vorgemerkt).
  Eine IaC-Eigenschaft wird hier nicht als funktionierend behauptet.
- `railway.json` ist entfernt. Builder, Dockerfile-Pfad, Healthcheck, Timeout, Draining (90 s) und Replicas sind als
  Dienst-Einstellungen gespeichert (per IaC angewendet); die Restart-Policy folgt dem Plattform-Standard (On Failure, max. 10).
  Rueckfall im Unterstuetzungszeitraum (bis 2027-01-01 laut Doku/Dashboard): `git show 2b7c9b1:railway.json > railway.json`,
  neuer Commit. Kein Force-Push.
- Rollback und Ist-Werte vor der Migration: `IST_ZUSTAND_VOR_MIGRATION.md`.
