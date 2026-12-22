"""SEC-06: Robustheit der serverseitigen SQLite-Sicherung (app.db_writer._backup_sqlite).

Belegte Ausgangsfehler (Produktion 19.-21.12.2026, "database or disk is full"):
  - ein Fehlschlag hinterliess eine leere oder unvollstaendige auto_ki_backup_*.db
  - Verbindungen blieben im Fehlerfall offen
  - die Rotation zaehlte diese Reste (und manuelle Dateien) mit und loeschte
    dadurch gueltige Sicherungen

Nur kuenstliche Datenbanken in einem Temp-Ordner. Umgebung und Netzsperre
werden vor jedem App-Import gesetzt. Aufruf: python test_sec06_backup_robustheit.py
"""
from __future__ import annotations

import gc
import logging
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import types
from pathlib import Path

# --- Isolation vor jedem App-Import -------------------------------------------
_TMP = Path(tempfile.mkdtemp(prefix="sec06_backup_"))
os.environ.update(
    AUTO_KI_DB_PATH=str(_TMP / "live.db"),
    AUTO_KI_CHROMA_PATH=str(_TMP / "chroma"),
    AUTO_KI_DB_BACKUP_DIR=str(_TMP / "backups"),
    PYTHON_DOTENV_DISABLED="1",
    GEMINI_API_KEY="",
    TAVILY_API_KEY="",
    STRIPE_SECRET_KEY="",
    AUTO_KI_BREVO_API_KEY="",
)
_echt_connect = socket.socket.connect


def _nur_loopback(self, addr, *a, **k):
    host = addr[0] if isinstance(addr, tuple) else str(addr)
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise RuntimeError(f"NETZSPERRE: {addr!r}")
    return _echt_connect(self, addr, *a, **k)


socket.socket.connect = _nur_loopback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app import db_writer  # noqa: E402  (bewusst nach der Isolation)

assert str(db_writer.DB_PATH) == os.environ["AUTO_KI_DB_PATH"], "Temp-DB nicht aktiv"
assert str(db_writer.DB_BACKUP_DIR) == os.environ["AUTO_KI_DB_BACKUP_DIR"], "Temp-Backupordner nicht aktiv"

LIVE = Path(os.environ["AUTO_KI_DB_PATH"])
BDIR = Path(os.environ["AUTO_KI_DB_BACKUP_DIR"])
FEHLER: list[str] = []
OK = 0


def pruefe(bedingung: bool, name: str, detail: str = "") -> None:
    global OK
    if bedingung:
        OK += 1
        print(f"[OK]   {name}")
    else:
        FEHLER.append(name)
        print(f"[FAIL] {name} {detail}")


def live_db_anlegen(zeilen: int = 3000) -> None:
    LIVE.unlink(missing_ok=True)
    c = sqlite3.connect(LIVE)
    c.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, x TEXT)")
    c.executemany("INSERT INTO users(x) VALUES (?)", [("a" * 200,)] * zeilen)
    c.commit()
    c.close()


def ordner_leeren() -> None:
    gc.collect()
    if BDIR.exists():
        shutil.rmtree(BDIR)
    BDIR.mkdir(parents=True)


def gueltige_kopie(pfad: Path) -> bool:
    try:
        c = sqlite3.connect(f"file:{pfad.as_posix()}?mode=ro", uri=True)
        try:
            return (c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                    and c.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0)
        finally:
            c.close()
    except sqlite3.DatabaseError:
        return False


class _LogFang(logging.Handler):
    def __init__(self):
        super().__init__()
        self.eintraege: list[logging.LogRecord] = []

    def emit(self, record):
        self.eintraege.append(record)


def mit_log(fn):
    fang = _LogFang()
    alt_level = db_writer.log.level
    db_writer.log.setLevel(logging.INFO)
    db_writer.log.addHandler(fang)
    try:
        fn()
    finally:
        db_writer.log.removeHandler(fang)
        db_writer.log.setLevel(alt_level)
    return fang.eintraege


def sqlite_shim(connect):
    """Ersetzt nur sqlite3.connect im Modul db_writer (C-Typen sind nicht patchbar)."""
    shim = types.SimpleNamespace(**{k: getattr(sqlite3, k) for k in dir(sqlite3) if not k.startswith("__")})
    shim.connect = connect
    return shim


class _Wrapper:
    def __init__(self, conn):
        self._c = conn

    def __getattr__(self, name):
        return getattr(self._c, name)


# --- T1 Erfolgsfall -------------------------------------------------------------
live_db_anlegen()
ordner_leeren()
logs = mit_log(db_writer._backup_sqlite)
dateien = sorted(BDIR.iterdir())
pruefe(len(dateien) == 1 and dateien[0].name.startswith("auto_ki_backup_") and dateien[0].suffix == ".db",
       "T1 Erfolg: genau eine Sicherung", str([p.name for p in dateien]))
pruefe(bool(dateien) and gueltige_kopie(dateien[0]), "T1 Erfolg: Kopie integer und lesbar")
pruefe(not list(BDIR.glob("*.part*")), "T1 Erfolg: keine Teildatei uebrig")
pruefe(any("SQLite-Backup erstellt" in r.getMessage() for r in logs), "T1 Erfolg: Erfolg im Log")

# --- T2 Abbruch mitten in backup() ("database or disk is full") -------------------
ordner_leeren()
from datetime import datetime  # noqa: E402

ts = datetime.now().strftime("%Y-%m-%d_%H%M")
vorhanden = BDIR / f"auto_ki_backup_{ts}.db"
shutil.copy(LIVE, vorhanden)  # gueltige Sicherung derselben Minute
vorher_bytes = vorhanden.read_bytes()


class _QuelleVoll(_Wrapper):
    def backup(self, target, *a, **k):
        target.execute("CREATE TABLE teil(x)")
        target.commit()
        raise sqlite3.OperationalError("database or disk is full")


echt = db_writer.sqlite3
db_writer.sqlite3 = sqlite_shim(
    lambda p, *a, **k: _QuelleVoll(sqlite3.connect(p, *a, **k)) if Path(p) == LIVE else sqlite3.connect(p, *a, **k))
try:
    logs = mit_log(db_writer._backup_sqlite)
finally:
    db_writer.sqlite3 = echt
gc.collect()
rest = sorted(p.name for p in BDIR.iterdir())
pruefe(rest == [vorhanden.name], "T2 Abbruch: kein Rest neben der vorhandenen Sicherung", str(rest))
pruefe(vorhanden.read_bytes() == vorher_bytes, "T2 Abbruch: vorhandene gueltige Sicherung unveraendert")
pruefe(any(r.levelno >= logging.ERROR and "disk is full" in r.getMessage() for r in logs),
       "T2 Abbruch: Fehler als ERROR protokolliert")
try:
    os.rename(vorhanden, vorhanden.with_suffix(".probe"))
    os.rename(vorhanden.with_suffix(".probe"), vorhanden)
    frei = True
except OSError:
    frei = False
pruefe(frei, "T2 Abbruch: keine Datei bleibt durch offene Verbindungen gesperrt")

# --- T3 Fehlender Speicherplatz -> gar keine Datei ---------------------------------
ordner_leeren()
echt_du = db_writer.shutil.disk_usage
db_writer.shutil.disk_usage = lambda pfad: types.SimpleNamespace(total=10**9, used=10**9 - 1000, free=1000)
try:
    logs = mit_log(db_writer._backup_sqlite)
finally:
    db_writer.shutil.disk_usage = echt_du
pruefe(not list(BDIR.iterdir()), "T3 Platz: keine (leere) Datei angelegt", str(list(BDIR.iterdir())))
pruefe(any(r.levelno >= logging.ERROR and "zu wenig Speicher" in r.getMessage() for r in logs),
       "T3 Platz: klarer ERROR im Log")

# --- T4 Beschaedigte Sicherung -> verworfen ----------------------------------------
ordner_leeren()


class _CheckKaputt(_Wrapper):
    def execute(self, sql, *a, **k):
        if "integrity_check" in sql:
            return types.SimpleNamespace(fetchone=lambda: ("*** in database main *** Page 2 is never used",))
        return self._c.execute(sql, *a, **k)


db_writer.sqlite3 = sqlite_shim(
    lambda p, *a, **k: _CheckKaputt(sqlite3.connect(p, *a, **k)) if str(p).endswith(".part")
    and Path(p).exists() and Path(p).stat().st_size > 0 else sqlite3.connect(p, *a, **k))
try:
    logs = mit_log(db_writer._backup_sqlite)
finally:
    db_writer.sqlite3 = echt
gc.collect()
pruefe(not list(BDIR.iterdir()), "T4 Korrupt: nichts in die Rotation aufgenommen", str(list(BDIR.iterdir())))
pruefe(any(r.levelno >= logging.ERROR and "korrupt" in r.getMessage() for r in logs), "T4 Korrupt: ERROR im Log")

# --- T5 Rotation: Reste und manuelle Dateien verdraengen keine gueltigen Kopien -----
ordner_leeren()
for i in range(1, 13):  # 12 gueltige, aeltere regulaere Sicherungen
    shutil.copy(LIVE, BDIR / f"auto_ki_backup_2026-11-{i:02d}_1200.db")
for i in range(8):  # 8 leere Reste, juenger als alle gueltigen
    (BDIR / f"auto_ki_backup_2026-12-1{i}_1200.db").write_bytes(b"")
manuell = BDIR / "auto_ki_backup_pre_rc1_autofinder_2026-09-19_132412_utc.db"
shutil.copy(LIVE, manuell)
anderer = BDIR / "pre_hist2a_20261201T192919Z.db"
shutil.copy(LIVE, anderer)
db_writer._backup_sqlite()
regulaer_gueltig = sorted(p.name for p in BDIR.glob("auto_ki_backup_20*.db") if p.stat().st_size > 0)
leer = [p for p in BDIR.iterdir() if p.stat().st_size == 0]
pruefe(len(regulaer_gueltig) == 10, "T5 Rotation: genau 10 gueltige regulaere Sicherungen", str(len(regulaer_gueltig)))
pruefe("auto_ki_backup_2026-11-04_1200.db" in regulaer_gueltig and "auto_ki_backup_2026-11-03_1200.db" not in regulaer_gueltig,
       "T5 Rotation: die aeltesten gueltigen gehen zuerst")
pruefe(len(leer) == 8, "T5 Rotation: leere Reste weder gezaehlt noch geloescht", str(len(leer)))
pruefe(manuell.exists() and anderer.exists(), "T5 Rotation: manuelle Sicherungen unangetastet")

# --- T6 Vorher-Verhalten dokumentiert: alte Logik haette 9 gueltige geloescht -------
# (Rechnung der alten Regel sorted(glob)[:-10] auf denselben Bestand vor dem Lauf)
alt_bestand = sorted([f"auto_ki_backup_2026-11-{i:02d}_1200.db" for i in range(1, 13)]
                     + [f"auto_ki_backup_2026-12-1{i}_1200.db" for i in range(8)]
                     + [manuell.name, "auto_ki_backup_2026-12-21_9999.db"])
alt_geloescht_gueltig = [n for n in alt_bestand[:-10] if n.startswith("auto_ki_backup_2026-11-")]
pruefe(len(alt_geloescht_gueltig) == 12, "T6 Referenz: alte Regel haette alle 12 gueltigen geloescht",
       str(len(alt_geloescht_gueltig)))

# --- T7 Atomare Erstellung: endgueltiger Name erst nach bestandener Pruefung -------
ordner_leeren()
gesehen: dict[str, object] = {}


class _CheckBeobachter(_Wrapper):
    def execute(self, sql, *a, **k):
        if "integrity_check" in sql:
            gesehen["regulaere_vorher"] = sorted(p.name for p in BDIR.glob("auto_ki_backup_*.db"))
            gesehen["teil_vorher"] = sorted(p.name for p in BDIR.glob("*.part"))
        return self._c.execute(sql, *a, **k)


db_writer.sqlite3 = sqlite_shim(
    lambda p, *a, **k: _CheckBeobachter(sqlite3.connect(p, *a, **k)) if str(p).endswith(".part")
    and Path(p).exists() and Path(p).stat().st_size > 0 else sqlite3.connect(p, *a, **k))
try:
    db_writer._backup_sqlite()
finally:
    db_writer.sqlite3 = echt
gc.collect()
pruefe(gesehen.get("regulaere_vorher") == [] and len(gesehen.get("teil_vorher", [])) == 1,
       "T7 Atomar: waehrend der Pruefung existiert nur die Teildatei, kein endgueltiger Name", str(gesehen))
fertig = sorted(BDIR.glob("auto_ki_backup_*.db"))
pruefe(len(fertig) == 1 and gueltige_kopie(fertig[0]) and not list(BDIR.glob("*.part*")),
       "T7 Atomar: danach genau eine gueltige Sicherung, keine Teildatei")

# --- T8 Namenskollision im Erfolgsfall: vollstaendiger Ersatz derselben Minute ----
ordner_leeren()
ts8 = datetime.now().strftime("%Y-%m-%d_%H%M")
gleich = BDIR / f"auto_ki_backup_{ts8}.db"
alt = sqlite3.connect(gleich)
alt.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, x TEXT)")
alt.execute("INSERT INTO users(x) VALUES ('alt')")
alt.commit()
alt.close()
db_writer._backup_sqlite()
gc.collect()
if datetime.now().strftime("%Y-%m-%d_%H%M") == ts8:
    c8 = sqlite3.connect(f"file:{gleich.as_posix()}?mode=ro", uri=True)
    anzahl = c8.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    c8.close()
    pruefe(anzahl == 3000 and gueltige_kopie(gleich), "T8 Kollision: gleichnamige Datei vollstaendig durch neue Sicherung ersetzt", str(anzahl))
else:
    print("[OK]   T8 Kollision: Minutenwechsel waehrend des Tests, Fall nicht auswertbar (kein Fehler)")
pruefe(not list(BDIR.glob("*.part*")), "T8 Kollision: keine Teildatei uebrig")

# --- T9 Knapper Speicher: Grenze genau an der Schwelle ---------------------------
ordner_leeren()
_, benoetigt, _ = db_writer._platz_fuer_backup(LIVE, BDIR)
for frei_wert, erwartet, name in ((benoetigt, 1, "genau ausreichend -> Sicherung"), (benoetigt - 1, 0, "1 Byte zu wenig -> keine Datei")):
    ordner_leeren()
    db_writer.shutil.disk_usage = lambda pfad, f=frei_wert: types.SimpleNamespace(total=10**12, used=0, free=f)
    try:
        db_writer._backup_sqlite()
    finally:
        db_writer.shutil.disk_usage = echt_du
    gc.collect()
    pruefe(len(list(BDIR.glob("auto_ki_backup_*.db"))) == erwartet and not list(BDIR.glob("*.part*")), f"T9 Speichergrenze: {name}")

# --- Abschluss -------------------------------------------------------------------
socket.socket.connect = _echt_connect
gc.collect()
shutil.rmtree(_TMP, ignore_errors=True)
print(f"\nERGEBNIS: {OK} OK, {len(FEHLER)} FEHLER")
if FEHLER:
    print("FEHLER:", ", ".join(FEHLER))
    sys.exit(1)
