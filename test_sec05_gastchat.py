"""
SEC-05: Gastchat (ohne Login) auf 5 Nachrichten je IP und UTC-Kalendermonat.

Prueft ueber den echten Router POST /api/v1/chat:
  G1) dieselbe IP: Nachricht 1-5 zulaessig, die 6. blockiert (429) -- ohne
      Gemini- und ohne Tavily-Aufruf, mit Stream und ohne Stream
  G2) der Gasthinweis verweist auf die Anmeldung, nicht auf Plus
  G3) eine zweite IP hat ihr eigenes Fuenferkontingent
  G4) ein Bestandszaehler mit >= 5 Gastnachrichten im laufenden Monat wird
      nicht zurueckgesetzt und blockiert sofort
  G5) Monatswechsel: neues Fuenferkontingent, Vormonat unberuehrt
  G6) nach Anmeldung von derselben (erschoepften) IP: eigene 5 Kontonachrichten,
      Gastverbrauch nicht uebertragen, die 6. vor Gemini/Tavily blockiert
  G7) Konfiguration: Gast 5, Free 5, Plus/AutoFinder unveraendert
  G8) Kontozaehler >= 5 im laufenden Monat wird nicht zurueckgesetzt
  G9) Plus bleibt bei seinem bezahlten Kontingent

Isolation: Temp-DB und Netzsperre VOR den App-Importen. Provider sind Mocks mit
Aufrufzaehlern; jede zugelassene Anfrage loest genau 1 Gemini- und 1 Tavily-
Mock-Aufruf aus.

Ausfuehren:  python test_sec05_gastchat.py
"""
import os
import socket
import sys
import tempfile
from datetime import datetime, timedelta, timezone

_HIER = os.path.dirname(os.path.abspath(__file__))
_TMP = tempfile.mkdtemp(prefix="vira_sec05_")
os.environ["AUTO_KI_DB_PATH"] = os.path.join(_TMP, "test.db")
os.environ["AUTO_KI_CHROMA_PATH"] = os.path.join(_TMP, "chroma")
os.environ["AUTO_KI_DB_BACKUP_DIR"] = os.path.join(_TMP, "bk")
os.environ["AUTO_KI_ENV"] = "development"
# Globales Middleware-Rate-Limit (Default 20/min) ist nicht Gegenstand dieses
# Tests -- wie in den bestehenden Router-Tests angehoben.
os.environ["AUTO_KI_RATE_LIMIT"] = "1000/minute"
sys.path.insert(0, _HIER)

# Netzsperre (nur externe Ziele; Loopback bleibt fuer asyncio offen).
_ORIG_CONNECT = socket.socket.connect


def _nur_lokal(self, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if host in ("127.0.0.1", "localhost", "::1"):
        return _ORIG_CONNECT(self, addr)
    raise OSError(f"NETZSPERRE: {host}")


socket.socket.connect = _nur_lokal

import app.database as db  # noqa: E402
db.ensure_tables()

FEHLER: list[str] = []


def check(name, cond, detail=""):
    print(f"[{'OK' if cond else 'FEHLER'}] {name}" + (f" -- {detail}" if detail and not cond else ""))
    if not cond:
        FEHLER.append(name)


try:
    socket.create_connection(("93.184.216.34", 443), timeout=2)
    check("ISO: externe Verbindung gesperrt", False)
except OSError:
    check("ISO: externe Verbindung gesperrt", True)
check("ISO: Temp-DB vor App-Import gesetzt", str(db.DB_PATH).startswith(_TMP), str(db.DB_PATH))

from fastapi.testclient import TestClient  # noqa: E402

import app.main as main  # noqa: E402
import app.routers.chat as r_chat  # noqa: E402
import app.routers.user_auth as auth  # noqa: E402
import app.usage_limit as ul  # noqa: E402
from app.config import (  # noqa: E402
    API_KEY, AUTOFINDER_FREE_LIMIT_MONATLICH, AUTOFINDER_PLUS_LIMIT_MONATLICH,
    CHAT_FREE_LIMIT_MONATLICH, CHAT_GAST_LIMIT_MONATLICH, CHAT_PLUS_LIMIT_MONATLICH,
)

H = {"Authorization": f"Bearer {API_KEY}"}

# ── Provider-Mocks mit Aufrufzaehlern ────────────────────────────────────────
AUFRUFE = {"gemini": 0, "tavily": 0, "scope": 0}


async def gemini_mock():
    AUFRUFE["gemini"] += 1
    return "Antwort."


async def tavily_mock():
    AUFRUFE["tavily"] += 1
    return []


async def chat_stream_mock(message, verlauf, fahrzeug_kontext=None):
    await tavily_mock()
    text = await gemini_mock()
    yield {"type": "text", "delta": text}
    yield {"type": "meta", "quelle": "gespräch", "vertrauen": "keine", "belege": []}


_orig_scope = r_chat.provider_scope


def scope_zaehler(*args, **kwargs):
    AUFRUFE["scope"] += 1
    return _orig_scope(*args, **kwargs)


r_chat.chat_stream = chat_stream_mock
r_chat.provider_scope = scope_zaehler


def stand():
    return dict(AUFRUFE)


def client(ip, cookies=None):
    return TestClient(main.app, raise_server_exceptions=False, client=(ip, 50000), cookies=cookies)


def sende(c, stream=False):
    return c.post("/api/v1/chat", headers=H, json={"message": "Hallo", "verlauf": [], "stream": stream})


# ── G7) Konfiguration ────────────────────────────────────────────────────────
check("G7: Gastlimit ist 5", CHAT_GAST_LIMIT_MONATLICH == 5, str(CHAT_GAST_LIMIT_MONATLICH))
import app.config as _cfg_mod  # noqa: E402
_cfg_quelle = open(_cfg_mod.__file__, encoding="utf-8").read()
check("G7: Free- und Gastlimit fest im Code (keine Env-Uebersteuerung)",
      "AUTO_KI_CHAT_FREE_LIMIT_MONATLICH\"" not in _cfg_quelle
      and "AUTO_KI_CHAT_GAST_LIMIT_MONATLICH" not in _cfg_quelle)
check("G7: Free 5, Plus/AutoFinder unveraendert (5/100/5/50)",
      (CHAT_FREE_LIMIT_MONATLICH, CHAT_PLUS_LIMIT_MONATLICH,
       AUTOFINDER_FREE_LIMIT_MONATLICH, AUTOFINDER_PLUS_LIMIT_MONATLICH) == (5, 100, 5, 50))

# ── G1/G2) dieselbe IP ───────────────────────────────────────────────────────
IP_A = "203.0.113.11"
A = client(IP_A)
codes = []
for i in range(5):
    codes.append(sende(A, stream=(i % 2 == 0)).status_code)
check("G1: Gastnachricht 1-5 zulaessig", codes == [200] * 5, str(codes))
check("G1: Zaehler der IP steht bei 5", ul.stand(f"ip:{IP_A}", ul.ART_CHAT) == 5,
      str(ul.stand(f"ip:{IP_A}", ul.ART_CHAT)))
check("G1: 5 zugelassene Anfragen -> je 1 Gemini/Tavily-Mock und 1 Provider-Scope",
      stand() == {"gemini": 5, "tavily": 5, "scope": 5}, str(stand()))

vorher = stand()
r6 = sende(A, stream=False)
check("G1: die 6. Nachricht (ohne Stream) wird blockiert (429)", r6.status_code == 429, str(r6.status_code))
r7 = sende(A, stream=True)
check("G1: auch mit Stream blockiert (429)", r7.status_code == 429, str(r7.status_code))
check("G1: nach dem Limit kein Gemini-, kein Tavily-Aufruf und kein Provider-Scope",
      stand() == vorher, f"{vorher} -> {stand()}")
check("G1: blockierte Anfragen zaehlen nicht weiter", ul.stand(f"ip:{IP_A}", ul.ART_CHAT) == 5)

f = (r6.json().get("detail") or r6.json()).get("fehler", {})
check("G2: bestehender Fehlercode (Frontend erkennt ihn)", f.get("code") == "monatslimit_erreicht", str(f))
check("G2: Text nennt 5 Gast-Nachrichten und diesen Monat",
      "5 kostenlosen Gast-Nachrichten" in f.get("nachricht", "") and "diesen Monat" in f.get("nachricht", ""),
      f.get("nachricht"))
check("G2: Text enthaelt den vorgegebenen Anmeldehinweis",
      "Melde dich kostenlos an und erhalte 5 weitere Nachrichten pro Monat." in f.get("nachricht", "")
      and f.get("hinweis") == "Melde dich kostenlos an und erhalte 5 weitere Nachrichten pro Monat.",
      str(f))
check("G2: Anmeldung statt Plus signalisiert",
      f.get("anmelden_hilft") is True and f.get("plus_hilft") is False, str(f))
check("G2: Text nennt keine Technik",
      not any(w in f.get("nachricht", "").lower() for w in ("429", "fehler:", "gemini", "tavily", "api", "ip")))
print("    Gast sieht bei Nachricht 6:", f.get("nachricht"))

# ── G3) zweite IP ────────────────────────────────────────────────────────────
IP_B = "198.51.100.22"
B = client(IP_B)
codes_b = [sende(B).status_code for _ in range(5)]
check("G3: zweite IP hat eigene 5 Nachrichten", codes_b == [200] * 5, str(codes_b))
check("G3: und wird bei ihrer 6. ebenfalls blockiert", sende(B).status_code == 429)
check("G3: Zaehler der ersten IP unberuehrt", ul.stand(f"ip:{IP_A}", ul.ART_CHAT) == 5)

# ── G4) Bestandszaehler >= 5 im laufenden Monat ──────────────────────────────
IP_C = "192.0.2.33"
with db.get_conn() as conn:
    conn.execute("INSERT INTO usage_monat (schluessel, art, monat_utc, anzahl) VALUES (?,?,?,?)",
                 (f"ip:{IP_C}", ul.ART_CHAT, ul.monat_utc(), 12))
    conn.commit()
vorher = stand()
rc = sende(client(IP_C))
check("G4: Bestandszaehler 12 (alte 20er-Grenze) blockiert sofort", rc.status_code == 429, str(rc.status_code))
check("G4: Bestandszaehler wird nicht zurueckgesetzt", ul.stand(f"ip:{IP_C}", ul.ART_CHAT) == 12,
      str(ul.stand(f"ip:{IP_C}", ul.ART_CHAT)))
check("G4: kein Provider-Aufruf", stand() == vorher)

# ── G5) Monatswechsel ────────────────────────────────────────────────────────
dieser = ul.monat_utc()
naechster = (datetime.now(timezone.utc).replace(day=1) + timedelta(days=32)).strftime("%Y-%m")
_orig_monat = ul.monat_utc
ul.monat_utc = lambda: naechster
try:
    codes_n = [sende(A).status_code for _ in range(6)]
finally:
    ul.monat_utc = _orig_monat
check("G5: neuer Monat -> wieder 5 zulaessig, 6. blockiert", codes_n == [200] * 5 + [429], str(codes_n))
check("G5: Zaehler im neuen Monat = 5", ul.stand(f"ip:{IP_A}", ul.ART_CHAT, monat=naechster) == 5)
check("G5: Vormonat unberuehrt", ul.stand(f"ip:{IP_A}", ul.ART_CHAT, monat=dieser) == 5)

# ── G6) angemeldet von derselben erschoepften IP ─────────────────────────────
with db.get_conn() as conn:
    cur = conn.execute("INSERT INTO users (email, password_hash, abo_typ, email_verified) VALUES (?,?,?,1)",
                       ("sec05-konto@test.de", "x", "none"))
    conn.commit()
    uid = cur.lastrowid
token = auth._make_token(uid, "sec05-konto@test.de")
K = client(IP_A, cookies={"auth_token": token})
check("G6: Gastverbrauch wird nicht auf das Konto uebertragen", ul.stand(f"user:{uid}", ul.ART_CHAT) == 0)
vorher = stand()
codes_k = [sende(K).status_code for _ in range(5)]
check("G6: nach Anmeldung von derselben (erschoepften) IP: Nachricht 1-5 zulaessig",
      codes_k == [200] * 5, str(codes_k))
check("G6: zaehlt am Konto, nicht an der IP",
      ul.stand(f"user:{uid}", ul.ART_CHAT) == 5 and ul.stand(f"ip:{IP_A}", ul.ART_CHAT) == 5)
check("G6: Provider fuer die 5 Kontonachrichten wie gewohnt aufgerufen",
      stand() == {k: vorher[k] + 5 for k in vorher}, f"{vorher} -> {stand()}")
vorher = stand()
rk = sende(K)
rk2 = sende(K, stream=True)
fk = (rk.json().get("detail") or rk.json()).get("fehler", {})
check("G6: die 6. Kontonachricht wird blockiert (429, mit und ohne Stream)",
      rk.status_code == 429 and rk2.status_code == 429, f"{rk.status_code}/{rk2.status_code}")
check("G6: vor Gemini und Tavily blockiert", stand() == vorher, f"{vorher} -> {stand()}")
check("G6: Kontohinweis verweist auf Plus (enthaelt laut Berechtigungslogik mehr Chat), nicht auf Gast",
      fk.get("code") == "monatslimit_erreicht" and fk.get("plus_hilft") is True
      and "Gast" not in fk.get("nachricht", "") and "5 kostenlosen KI-Chat-Nachrichten" in fk.get("nachricht", ""),
      str(fk))
check("G6: Plus enthaelt laut Berechtigungslogik mehr Chat-Nachrichten",
      ul.limit_fuer(ul.ART_CHAT, True) == 100 > ul.limit_fuer(ul.ART_CHAT, False) == 5)

# ── G8) Bestandszaehler eines Kontos im laufenden Monat bleibt ───────────────
with db.get_conn() as conn:
    cur = conn.execute("INSERT INTO users (email, password_hash, abo_typ, email_verified) VALUES (?,?,?,1)",
                       ("sec05-bestand@test.de", "x", "none"))
    conn.commit()
    uid_b = cur.lastrowid
    conn.execute("INSERT INTO usage_monat (schluessel, art, monat_utc, anzahl) VALUES (?,?,?,?)",
                 (f"user:{uid_b}", ul.ART_CHAT, ul.monat_utc(), 12))
    conn.commit()
vorher = stand()
rb = sende(client("192.0.2.44", cookies={"auth_token": auth._make_token(uid_b, "sec05-bestand@test.de")}))
check("G8: Konto mit 12 Nachrichten (alte 20er-Grenze) ist sofort am Limit", rb.status_code == 429)
check("G8: Kontozaehler wird nicht zurueckgesetzt", ul.stand(f"user:{uid_b}", ul.ART_CHAT) == 12)
check("G8: kein Provider-Aufruf", stand() == vorher)

# ── G9) Plus bleibt bei seinem bezahlten Kontingent ──────────────────────────
from app import plus as _plus  # noqa: E402
with db.get_conn() as conn:
    cur = conn.execute("INSERT INTO users (email, password_hash, abo_typ, email_verified) VALUES (?,?,?,1)",
                       ("sec05-plus@test.de", "x", "none"))
    conn.commit()
    uid_p = cur.lastrowid
_plus.grant_periode(uid_p, f"sub_{uid_p}", None,
                    int((datetime.now(timezone.utc) + timedelta(days=25)).timestamp()))
P = client("192.0.2.55", cookies={"auth_token": auth._make_token(uid_p, "sec05-plus@test.de")})
codes_p = [sende(P).status_code for _ in range(8)]
check("G9: Plus-Konto ist nicht an die 5 gebunden (8 von 8 zulaessig)", codes_p == [200] * 8, str(codes_p))

print()
if FEHLER:
    print(f"{len(FEHLER)} FEHLER:", *FEHLER, sep="\n  ")
    sys.exit(1)
print("ALLE SEC-05-GASTCHAT-TESTS GRUEN")
