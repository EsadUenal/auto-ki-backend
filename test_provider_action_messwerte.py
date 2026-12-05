"""
Provider-Kapazitaet: Messwerte in der provider_action-Zeile fuer KaufCheck/VerkaufsCheck.

Echte Router (Scope via @provider_action), echte call_gemini_json + with_retry,
gemockter Gemini-Client. Temp-DB und Netzsperre VOR jedem App-Import, kein Provider.
Ausfuehren:  python test_provider_action_messwerte.py

  M1  erfolgreicher KaufCheck: Modell, Versuche, Token-Summen, token_meta=vollstaendig
  M2  VerkaufsCheck mit 503-Retry: gemini_calls=2, gemini_retries=1, 1 Antwort
  M3  fehlende usage_metadata: token_meta=fehlt, alle Token-Felder `unbekannt`, nie 0
  M4  teilweise Metadaten: token_meta=unvollstaendig, nur gemeldete Werte als Zahl
  M5  zwei Antworten, eine ohne Metadaten: Summe nicht als Zahl ausgewiesen
  M6  Gemini-Totalausfall: gemini_calls=3, keine_antwort, Erstattung bleibt
  M7  Chat-/AutoFinder-Zeile bleibt im alten Format
  M8  kein Prompt, keine Antwort, keine Fahrzeug-/Kontodaten im Log
  M9  Zeile ist bei Produktions-Default (AUTO_KI_LOG_LEVEL ungesetzt = INFO) sichtbar
  M10 kaputte Metadaten stoeren den Check nicht
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
import sys
import tempfile

_HIER = os.path.dirname(os.path.abspath(__file__))
_TMP = tempfile.mkdtemp(prefix="vira_messwerte_")
os.environ["AUTO_KI_DB_PATH"] = os.path.join(_TMP, "test.db")
os.environ["AUTO_KI_CHROMA_PATH"] = os.path.join(_TMP, "chroma")
os.environ["AUTO_KI_DB_BACKUP_DIR"] = os.path.join(_TMP, "bk")
os.environ["AUTO_KI_ENV"] = "development"
os.environ["AUTO_KI_RATE_LIMIT"] = "1000/minute"
os.environ["AUTO_KI_GEMINI_RETRY_BASE_SECONDS"] = "0.01"
os.environ["AUTO_KI_GEMINI_RETRY_CAP_SECONDS"] = "0.02"
os.environ.pop("AUTO_KI_LOG_LEVEL", None)  # Produktion setzt ihn nicht -> Default
sys.path.insert(0, _HIER)

_ORIG_CONNECT = socket.socket.connect


def _nur_lokal(self, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if host in ("127.0.0.1", "localhost", "::1"):
        return _ORIG_CONNECT(self, addr)
    raise OSError(f"NETZSPERRE: {host}")


socket.socket.connect = _nur_lokal

FEHLER: list[str] = []


def check(name, cond, detail=""):
    print(f"[{'OK' if cond else 'FEHLER'}] {name}" + (f" -- {detail}" if detail and not cond else ""))
    if not cond:
        FEHLER.append(name)


try:
    socket.create_connection(("93.184.216.34", 443), timeout=2)
    check("ISO externe Verbindung gesperrt", False)
except OSError:
    check("ISO externe Verbindung gesperrt", True)

import app.database as db  # noqa: E402
db.ensure_tables()
check("ISO Temp-DB vor App-Import", str(db.DB_PATH).startswith(_TMP))

from fastapi.testclient import TestClient  # noqa: E402
from google.genai.errors import ServerError  # noqa: E402

import app.main as main  # noqa: E402
import app.car_lookup as car_lookup  # noqa: E402
import app.routers.kaufcheck as r_kauf  # noqa: E402
import app.routers.verkaufscheck as r_verk  # noqa: E402
from app import provider_control as pc  # noqa: E402
from app.config import API_KEY, LLM_MODEL  # noqa: E402

# ── Log-Mitschnitt: ALLE Records (fuer M8), provider_action separat ──────────
ALLE: list[str] = []


class _Mit(logging.Handler):
    def emit(self, record):
        ALLE.append(record.getMessage())


_mit = _Mit(level=logging.DEBUG)
logging.getLogger().addHandler(_mit)


def zeilen(feature):
    return [z for z in ALLE if z.startswith(f"provider_action feature={feature} ")]


def feld(zeile, name):
    m = re.search(rf"(?:^| ){re.escape(name)}=(\S+)", zeile)
    return m.group(1) if m else None


# ── M9: Sichtbarkeit bei Produktions-Logstufe ───────────────────────────────
pc_log = logging.getLogger("app.provider_control")
check("M9 Logstufe Default INFO: provider_action-Logger aktiv",
      pc_log.getEffectiveLevel() <= logging.INFO and pc_log.isEnabledFor(logging.INFO),
      f"level={pc_log.getEffectiveLevel()}")
check("M9 Root-Handler vorhanden (basicConfig aus app.main)",
      any(not isinstance(h, _Mit) for h in logging.getLogger().handlers))


# ── Gemini-Mock ─────────────────────────────────────────────────────────────
GEHEIM_PROMPT = "PROMPT-GEHEIM-7f3a"
GEHEIM_ANTWORT = "ANTWORT-GEHEIM-9c1d"


class _Usage:
    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)


class _KaputteUsage:
    def __getattr__(self, name):
        raise RuntimeError("kaputt")


class _Resp:
    def __init__(self, usage, model_version="gemini-3.7-flash-001"):
        self.usage_metadata = usage
        self.model_version = model_version
        self.candidates = []
        self.text = '{"bericht": "' + GEHEIM_ANTWORT + '"}'


PLAN: list = []   # je Aufruf: Exception oder _Resp


class _Models:
    async def generate_content(self, model, contents, config):
        assert GEHEIM_PROMPT in contents[0]["parts"][0]["text"]
        schritt = PLAN.pop(0)
        if isinstance(schritt, Exception):
            raise schritt
        return schritt


class _Aio:
    models = _Models()


class _Client:
    aio = _Aio()


car_lookup.get_gemini_client = lambda: _Client()


def s503():
    return ServerError(503, {"error": {"code": 503, "message": "x", "status": "UNAVAILABLE"}})


VOLL = dict(prompt_token_count=1200, candidates_token_count=800, total_token_count=2000,
            thoughts_token_count=None)


async def lauf_kauf(body, retry=False):
    n = lauf_kauf.anzahl
    for _ in range(n):
        await car_lookup.call_gemini_json("system", f"{GEHEIM_PROMPT} {body.marke} {body.modell}")
    return {"bericht": "B", "empfehlung": "kaufen", "preis_bewertung": "marktgerecht",
            "quelle": "web", "vertrauen": "hoch", "belege": []}


lauf_kauf.anzahl = 1


async def lauf_verk(body, retry=False):
    await car_lookup.call_gemini_json("system", f"{GEHEIM_PROMPT} {body.marke} {body.modell}")
    return {"bericht": "B", "quelle": "web", "vertrauen": "hoch", "belege": []}


r_kauf.run_kaufcheck = lauf_kauf
r_verk.run_verkaufscheck = lauf_verk
for _m in (r_kauf, r_verk):
    _m.limiter.enabled = False
r_kauf.verbrauche_check_versuch = lambda request: None
r_verk.verbrauche_check_versuch = lambda request: None

H = {"Authorization": f"Bearer {API_KEY}"}
EMAIL = "messwerte-konto@kap.test"
BODY_K = {"marke": "Fahrzeugmarke-XQ", "modell": "Modell-ZR", "baujahr": 2018,
          "kilometerstand": 90000, "preis_eur": 15000}
BODY_V = {"marke": "Fahrzeugmarke-XQ", "modell": "Modell-ZR", "baujahr": 2017,
          "kilometerstand": 80000, "preis_vorstellung": 9000}

C = TestClient(main.app, raise_server_exceptions=False)
r = C.post("/api/v1/auth/register", json={"email": EMAIL, "password": "passwort123", "agb_akzeptiert": True})
assert r.status_code == 201, r.text
UID = r.json()["id"]
with db.get_conn() as conn:
    conn.execute("UPDATE users SET checks_verbleibend=0, email_verified=1, "
                 "kaufchecks_verbleibend=20, verkaufschecks_verbleibend=20 WHERE id=?", (UID,))
    conn.commit()


def guthaben():
    with db.get_conn() as conn:
        return conn.execute("SELECT kaufchecks_verbleibend, verkaufschecks_verbleibend FROM users WHERE id=?",
                            (UID,)).fetchone()


def kauf():
    vorher = len(zeilen("kaufcheck"))
    resp = C.post("/api/v1/kaufcheck", json=BODY_K, headers=H)
    neu = zeilen("kaufcheck")[vorher:]
    return resp, (neu[0] if len(neu) == 1 else None)


def verk():
    vorher = len(zeilen("verkaufscheck"))
    resp = C.post("/api/v1/verkaufscheck", json=BODY_V, headers=H)
    neu = zeilen("verkaufscheck")[vorher:]
    return resp, (neu[0] if len(neu) == 1 else None)


BEISPIELE: dict[str, str] = {}

# ── M1 ───────────────────────────────────────────────────────────────────────
PLAN[:] = [_Resp(_Usage(**VOLL))]
resp, z = kauf()
check("M1 KaufCheck 200 und genau eine provider_action-Zeile", resp.status_code == 200 and z, f"{resp.status_code}")
z = z or ""
BEISPIELE["kaufcheck"] = z
check("M1 Modell = konfiguriertes LLM_MODEL", feld(z, "gemini_model") == LLM_MODEL, feld(z, "gemini_model"))
check("M1 vom Anbieter gemeldetes Modell", feld(z, "gemini_model_gemeldet") == "gemini-3.7-flash-001")
check("M1 gemini_calls=1 retries=0", feld(z, "gemini_calls") == "1" and feld(z, "gemini_retries") == "0")
check("M1 Token-Summen", (feld(z, "tokens_prompt"), feld(z, "tokens_antwort"), feld(z, "tokens_gesamt"))
      == ("1200", "800", "2000"), z)
check("M1 thoughts nicht gemeldet -> unbekannt (nicht 0)", feld(z, "tokens_thoughts") == "unbekannt")
check("M1 token_meta=vollstaendig 1/1", feld(z, "token_meta") == "vollstaendig"
      and feld(z, "token_meta_vollstaendig") == "1/1")
check("M1 duration_ms vorhanden", (feld(z, "duration_ms") or "").isdigit())

# ── M2 ───────────────────────────────────────────────────────────────────────
PLAN[:] = [s503(), _Resp(_Usage(**VOLL))]
resp, z = verk()
z = z or ""
BEISPIELE["verkaufscheck"] = z
check("M2 VerkaufsCheck 200 nach Retry", resp.status_code == 200, f"{resp.status_code}")
check("M2 gemini_calls=2 inkl. Retry, gemini_retries=1",
      feld(z, "gemini_calls") == "2" and feld(z, "gemini_retries") == "1", z)
check("M2 eine Antwort, Tokens nur der erfolgreichen Antwort",
      feld(z, "gemini_antworten") == "1" and feld(z, "tokens_gesamt") == "2000")

# ── M3 ───────────────────────────────────────────────────────────────────────
PLAN[:] = [_Resp(None, model_version=None)]
resp, z = kauf()
z = z or ""
check("M3 ohne usage_metadata: 200", resp.status_code == 200)
check("M3 token_meta=fehlt", feld(z, "token_meta") == "fehlt" and feld(z, "token_meta_vollstaendig") == "0/1", z)
check("M3 alle Token-Felder unbekannt, keines =0",
      all(feld(z, f"tokens_{n}") == "unbekannt" for n in ("prompt", "antwort", "thoughts", "gesamt"))
      and not re.search(r"tokens_\w+=0\b", z), z)
check("M3 gemeldetes Modell fehlt -> unbekannt", feld(z, "gemini_model_gemeldet") == "unbekannt")

# ── M4 ───────────────────────────────────────────────────────────────────────
PLAN[:] = [_Resp(_Usage(prompt_token_count=500, candidates_token_count=None, total_token_count=None))]
resp, z = kauf()
z = z or ""
check("M4 token_meta=unvollstaendig", feld(z, "token_meta") == "unvollstaendig", z)
check("M4 prompt gemeldet, antwort/gesamt unbekannt",
      feld(z, "tokens_prompt") == "500" and feld(z, "tokens_antwort") == "unbekannt"
      and feld(z, "tokens_gesamt") == "unbekannt", z)

# ── M5 ───────────────────────────────────────────────────────────────────────
lauf_kauf.anzahl = 2
PLAN[:] = [_Resp(_Usage(**VOLL)), _Resp(None)]
resp, z = kauf()
z = z or ""
lauf_kauf.anzahl = 1
check("M5 zwei Antworten, eine ohne Metadaten -> unvollstaendig 1/2",
      feld(z, "gemini_antworten") == "2" and feld(z, "token_meta") == "unvollstaendig"
      and feld(z, "token_meta_vollstaendig") == "1/2", z)
check("M5 Summe nicht als Teilwert ausgewiesen", feld(z, "tokens_gesamt") == "unbekannt", z)

# ── M6 ───────────────────────────────────────────────────────────────────────
vorher = guthaben()
PLAN[:] = [s503(), s503(), s503()]
resp, z = kauf()
z = z or ""
check("M6 Totalausfall -> 503 ki_ueberlastet, Guthaben erstattet",
      resp.status_code == 503 and tuple(guthaben()) == tuple(vorher), f"{resp.status_code}")
check("M6 gemini_calls=3 retries=2, keine_antwort, Tokens unbekannt",
      feld(z, "gemini_calls") == "3" and feld(z, "gemini_retries") == "2"
      and feld(z, "gemini_antworten") == "0" and feld(z, "token_meta") == "keine_antwort"
      and feld(z, "tokens_gesamt") == "unbekannt", z)

# ── M10 ──────────────────────────────────────────────────────────────────────
PLAN[:] = [_Resp(_KaputteUsage())]
resp, z = kauf()
z = z or ""
check("M10 kaputte Metadaten: Check trotzdem 200", resp.status_code == 200, f"{resp.status_code}")
check("M10 als fehlend ausgewiesen", feld(z, "token_meta") == "fehlt", z)

# ── M7 ───────────────────────────────────────────────────────────────────────


async def _fremd(feature):
    async with pc.provider_scope(feature, key=f"m7-{feature}"):
        pc.erfasse_gemini_antwort(_Resp(_Usage(**VOLL)), LLM_MODEL)


for f in ("chat", "autofinder"):
    asyncio.run(_fremd(f))
    zz = (zeilen(f) or [""])[-1]
    check(f"M7 {f}-Zeile ohne Zusatzfelder (altes Format)",
          zz.endswith(f"duration_ms={feld(zz, 'duration_ms')}") and "token_meta" not in zz and "gemini_model" not in zz, zz)

# ── M8 ───────────────────────────────────────────────────────────────────────
alles = "\n".join(ALLE)
verboten = {"Prompt": GEHEIM_PROMPT, "Antwort": GEHEIM_ANTWORT, "Marke": "Fahrzeugmarke-XQ",
            "Modell": "Modell-ZR", "E-Mail": EMAIL, "API-Key": API_KEY}
for name, wert in verboten.items():
    check(f"M8 kein {name} im Log", wert not in alles)
for f in ("kaufcheck", "verkaufscheck"):
    for zz in zeilen(f):
        rest = re.sub(r"\b\w+=\S+", "", zz.replace(f"provider_action feature={f}", "")).strip()
        if rest:
            check(f"M8 {f}-Zeile enthaelt nur key=value", False, rest)
            break
    else:
        check(f"M8 {f}-Zeile enthaelt nur key=value", True)

print()
print("Beispielzeile KaufCheck:     ", BEISPIELE.get("kaufcheck"))
print("Beispielzeile VerkaufsCheck: ", BEISPIELE.get("verkaufscheck"))
print()
print("EXIT", ("FEHLER: " + ", ".join(FEHLER)) if FEHLER else "OK")
sys.exit(1 if FEHLER else 0)
