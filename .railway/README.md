# Railway-Konfiguration (Infrastructure as Code)

`railway.ts` beschreibt nur die hier genannten Ressourcen dieses Repos (benannter `partial`).
Variablen sind `unmanaged` (IaC liest und schreibt sie nie). Die alte `railway.json` im Repo-Root
bleibt vorerst erhalten; sie wird von Railway ohne gespeicherten Pfad weiter gelesen.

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
  (Mount `/data`, 500 MB, Region europe-west4-drams3a). Das Volume muss dauerhaft in der Datei stehen und mit
  unveraenderter Identitaet, Groesse, Region und Mount gefuehrt werden. Ohne den Eintrag plante IaC das Abhaengen
  des Mounts. Entfernen aus der Datei kann zum Abhaengen/Loeschen fuehren.
- Frontend (`partial = "auto-ki-web"`): Dienste `auto-ki-app` und `auto-ki-web` (gleiches Repo, zwei Domains).

## Bekannte Grenzen

- Nach dem Apply zeigt `config plan` fuer die Restart-Policy weiter `null -> ON_FAILURE / 10`. Wirksam ist der Wert
  laut Deployment-Manifest (kommt aus `railway.json`). Die alte `railway.json` deshalb NICHT loeschen, bis geklaert ist,
  ob IaC die Policy dauerhaft speichert.
- CLI-Warnung "Config as Code deprecated / until 2026-12-01" bleibt, solange die `railway.json` existiert.
  Dokumentation nennt 2027-01-01; der tatsaechliche Stichtag ist ungeklaert.
- Rollback und Ist-Werte vor der Migration: `IST_ZUSTAND_VOR_MIGRATION.md`.
