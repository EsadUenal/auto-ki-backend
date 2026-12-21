"""SEC-06: scripts/offsite_backup.ps1 gegen ein kuenstliches Railway-CLI.

Kein Netz, keine Produktionsdaten: Das "CLI" ist eine zur Laufzeit erzeugte
.cmd-Datei, die Dateien aus einem Temp-Ordner auflistet und kopiert. Alle
Datenbanken sind kuenstlich. Geprueft werden Exitcode, Log und Zielordner.
Aufruf: python test_sec06_offsite_skript.py   (nur Windows, PowerShell 5.1)
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

if os.name != "nt":
    print("SKIP: nur unter Windows ausfuehrbar")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent
SKRIPT = ROOT / "scripts" / "offsite_backup.ps1"
BASIS = Path(tempfile.mkdtemp(prefix="sec06_skript_"))
FEHLER: list[str] = []
OK = 0

FAKE_PY = r'''
import json, os, shutil, sys
from datetime import datetime, timezone
args = sys.argv[1:]
srv = os.environ["FAKE_SERVER"]; modus = os.environ.get("FAKE_MODUS", "normal")
if args == ["--version"]:
    print("railway 0.0.0-test"); sys.exit(0)
if "list" in args:
    dateien = []
    for n in sorted(os.listdir(srv)):
        p = os.path.join(srv, n)
        st = os.stat(p)
        dateien.append({"name": n, "type": "file", "size": st.st_size, "path": "/backups/" + n,
                        "modifiedAt": datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
    print("> Select a volume test", file=sys.stderr)
    print(json.dumps({"files": dateien})); sys.exit(0)
if "download" in args:
    i = args.index("download"); quelle = os.path.join(srv, os.path.basename(args[i + 1])); ziel = args[i + 2]
    daten = open(quelle, "rb").read()
    if modus in ("abbruch", "kurz"):
        open(ziel, "wb").write(daten[: len(daten) // 2])
        sys.exit(1 if modus == "abbruch" else 0)
    open(ziel, "wb").write(daten); sys.exit(0)
sys.exit(2)
'''


def pruefe(bedingung: bool, name: str, detail: str = "") -> None:
    global OK
    if bedingung:
        OK += 1
        print(f"[OK]   {name}")
    else:
        FEHLER.append(name)
        print(f"[FAIL] {name} {detail}")


def sqlite_datei(pfad: Path, mit_users: bool = True, zeilen: int = 200, wal: bool = False) -> None:
    c = sqlite3.connect(pfad)
    if wal:  # wie die Produktionssicherungen: WAL-Modus steht im Dateikopf
        c.execute("PRAGMA journal_mode=WAL")
    if mit_users:
        c.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, x TEXT)")
        c.executemany("INSERT INTO users(x) VALUES (?)", [("u" * 100,)] * zeilen)
    else:
        c.execute("CREATE TABLE anderes(x)")
        c.execute("INSERT INTO anderes VALUES (1)")
    c.commit()
    c.close()


def setze_zeit(pfad: Path, tag: int) -> None:
    t = 1_766_000_000 + tag * 86_400
    os.utime(pfad, (t, t))


def fall(name: str, modus: str = "normal", kandidaten: list[str] | None = None, behalten: int = 30):
    d = BASIS / name
    srv, ziel = d / "server", d / "ziel"
    srv.mkdir(parents=True)
    ziel.mkdir()
    fake_py = d / "fake_railway.py"
    fake_py.write_text(FAKE_PY, encoding="utf-8")
    fake_cmd = d / "railway.cmd"
    fake_cmd.write_text(f'@echo off\r\n"{sys.executable}" -I "{fake_py}" %*\r\n', encoding="ascii")

    def lauf():
        env = dict(os.environ, FAKE_SERVER=str(srv), FAKE_MODUS=modus)
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SKRIPT),
               "-Ziel", str(ziel), "-Behalten", str(behalten),
               "-RailwayKandidaten", ",".join(kandidaten if kandidaten is not None else [str(fake_cmd)]),
               "-Python", sys.executable]
        r = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        log = (ziel / "offsite_backup.log").read_text(encoding="utf-8-sig") if (ziel / "offsite_backup.log").exists() else ""
        return r.returncode, log
    return srv, ziel, lauf


def reste(ziel: Path) -> list[str]:
    return sorted(p.name for p in ziel.iterdir() if p.name.startswith("_laden_") or p.name.endswith(("-wal", "-shm")))


# S1 Erfolg
srv, ziel, lauf = fall("s1_erfolg")
sqlite_datei(srv / "auto_ki_backup_2026-12-20_1000.db"); setze_zeit(srv / "auto_ki_backup_2026-12-20_1000.db", 1)
sqlite_datei(srv / "auto_ki_backup_2026-12-21_1000.db", zeilen=300, wal=True); setze_zeit(srv / "auto_ki_backup_2026-12-21_1000.db", 2)
code, log = lauf()
pruefe(code == 0, "S1 Erfolg: Exitcode 0", f"code={code} log={log[-300:]}")
pruefe((ziel / "auto_ki_backup_2026-12-21_1000.db").exists(), "S1 Erfolg: neueste Sicherung geladen")
pruefe("OK geladen: auto_ki_backup_2026-12-21_1000.db" in log and "integrity=ok, Konten=300" in log, "S1 Erfolg: Log mit integrity=ok")
pruefe(reste(ziel) == [], "S1 Erfolg: keine _laden_/-wal/-shm-Reste", str(reste(ziel)))

# S8 Erneuter Lauf: bereits vorhanden
code, log = lauf()
pruefe(code == 0 and log.strip().endswith("OK bereits vorhanden: auto_ki_backup_2026-12-21_1000.db"), "S8 Wiederholung: bereits vorhanden, Exitcode 0", f"code={code}")

# S2 Neueste Serverdatei leer (0 Byte) -> gueltige aeltere, WARNUNG
srv, ziel, lauf = fall("s2_leer")
sqlite_datei(srv / "auto_ki_backup_2026-12-19_0158.db"); setze_zeit(srv / "auto_ki_backup_2026-12-19_0158.db", 1)
for i in range(3):
    p = srv / f"auto_ki_backup_2026-12-2{i}_0504.db"; p.write_bytes(b""); setze_zeit(p, 2 + i)
code, log = lauf()
pruefe(code == 0 and (ziel / "auto_ki_backup_2026-12-19_0158.db").exists(), "S2 Leer: neueste gueltige statt leerer geladen", f"code={code}")
pruefe("WARNUNG: 3 Sicherungsdatei(en) auf dem Server sind leer" in log, "S2 Leer: WARNUNG protokolliert")
pruefe(not any(ziel.glob("auto_ki_backup_2026-12-2*")), "S2 Leer: keine leere Datei lokal uebernommen")

# S10 Nur leere Serverdateien -> Fehler
srv, ziel, lauf = fall("s10_nur_leer")
(srv / "auto_ki_backup_2026-12-21_0504.db").write_bytes(b"")
code, log = lauf()
pruefe(code == 1 and "Keine nicht-leeren Backups" in log, "S10 Nur leer: Exitcode 1 mit Meldung", f"code={code}")

# S3 Beschaedigte Datei (Zufallsbytes) -> Fehler, kein Rest
srv, ziel, lauf = fall("s3_korrupt")
(srv / "auto_ki_backup_2026-12-21_1000.db").write_bytes(os.urandom(64 * 1024))
code, log = lauf()
pruefe(code == 1 and "FEHLER: Pruefung der geladenen Datei fehlgeschlagen" in log, "S3 Korrupt: Exitcode 1, Pruefung meldet Fehler", f"code={code} {log[-200:]}")
pruefe(not (ziel / "auto_ki_backup_2026-12-21_1000.db").exists() and reste(ziel) == [], "S3 Korrupt: weder Kopie noch Rest", str(reste(ziel)))

# S4 Gueltige SQLite-Datei ohne Tabelle users -> nicht als Sicherung akzeptiert
srv, ziel, lauf = fall("s4_fremd")
sqlite_datei(srv / "auto_ki_backup_2026-12-21_1000.db", mit_users=False)
code, log = lauf()
pruefe(code == 1 and not (ziel / "auto_ki_backup_2026-12-21_1000.db").exists(), "S4 Fremde DB: abgelehnt (Exitcode 1)", f"code={code}")

# S5 Download bricht ab (CLI-Exitcode 1 nach Teilschreiben, z. B. Platte voll) -> kein Rest
srv, ziel, lauf = fall("s5_abbruch", modus="abbruch")
sqlite_datei(srv / "auto_ki_backup_2026-12-21_1000.db")
code, log = lauf()
pruefe(code == 1 and "download" in log and "Exitcode 1" in log, "S5 Abbruch: Exitcode 1 mit Meldung", f"code={code} {log[-200:]}")
pruefe(reste(ziel) == [] and not (ziel / "auto_ki_backup_2026-12-21_1000.db").exists(), "S5 Abbruch: keine _laden_-Teildatei", str(reste(ziel)))

# S6 Download unvollstaendig, CLI meldet aber Erfolg -> Groessenpruefung greift
srv, ziel, lauf = fall("s6_kurz", modus="kurz")
sqlite_datei(srv / "auto_ki_backup_2026-12-21_1000.db")
code, log = lauf()
pruefe(code == 1 and "Groesse weicht ab" in log, "S6 Unvollstaendig: Exitcode 1, Groesse weicht ab", f"code={code}")
pruefe(reste(ziel) == [], "S6 Unvollstaendig: keine Teildatei", str(reste(ziel)))

# S7 Kein startbares CLI -> Exitcode 1, klare Meldung
srv, ziel, lauf = fall("s7_kein_cli", kandidaten=[str(BASIS / "gibt_es_nicht" / "railway.exe")])
sqlite_datei(srv / "auto_ki_backup_2026-12-21_1000.db")
code, log = lauf()
pruefe(code == 1 and "Kein startbares Railway-CLI gefunden" in log and "nicht vorhanden" in log, "S7 Kein CLI: Exitcode 1 mit Meldung", f"code={code}")

# S9 Lokale Rotation (Behalten=3): nur Muster auto_ki_backup_*.db, aelteste zuerst
srv, ziel, lauf = fall("s9_rotation", behalten=3)
for tag in ("2026-12-10", "2026-12-11", "2026-12-12"):
    sqlite_datei(ziel / f"auto_ki_backup_{tag}_1000.db")
sqlite_datei(ziel / "live_kopie_2026-12-21_1811.db")
(ziel / "vor_rotation").mkdir()
sqlite_datei(ziel / "vor_rotation" / "auto_ki_backup_2026-12-01_1000.db")
sqlite_datei(srv / "auto_ki_backup_2026-12-21_1000.db")
code, log = lauf()
lokal = sorted(p.name for p in ziel.glob("auto_ki_backup_*.db"))
pruefe(code == 0 and lokal == ["auto_ki_backup_2026-12-11_1000.db", "auto_ki_backup_2026-12-12_1000.db", "auto_ki_backup_2026-12-21_1000.db"],
       "S9 Rotation: drei neueste behalten, aelteste entfernt", str(lokal))
pruefe((ziel / "live_kopie_2026-12-21_1811.db").exists() and (ziel / "vor_rotation" / "auto_ki_backup_2026-12-01_1000.db").exists(),
       "S9 Rotation: Dateien ausserhalb des Musters und Unterordner unangetastet")
pruefe("Rotation: auto_ki_backup_2026-12-10_1000.db entfernt" in log, "S9 Rotation: im Log protokolliert")

shutil.rmtree(BASIS, ignore_errors=True)
print(f"\nERGEBNIS: {OK} OK, {len(FEHLER)} FEHLER")
if FEHLER:
    print("FEHLER:", ", ".join(FEHLER))
    sys.exit(1)
