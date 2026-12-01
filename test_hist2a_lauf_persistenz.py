"""
HIST-2A — verlaessliche Speicherung bezahlter Checks (Abnahmetests).

Echte Router- und Transaktionspfade (FastAPI TestClient bzw. lokaler uvicorn),
Analyse und Sprachmodell gemockt, temporaere DB VOR jedem App-Import, kein Netz.
Ausfuehren:  python test_hist2a_lauf_persistenz.py

Deckt ab:
  V  Validierung vor Kontingent/Provider
  N  normaler Erfolg (neuer Client) und Providerwert-Entfernung beim VerkaufsCheck
  S  Ergebnis-Schreibfehler: Rollback, Kennung bleibt, sichere Speicherung danach
  A  Antwortverlust nach Commit: Status + idempotentes POST /checks
  W  wiederholter/paralleler Laufstart mit derselben Kennung (kein zweiter Verbrauch)
  P  paralleles POST /checks -> genau ein Check
  X  abweichender Inhalt, fremdes Konto, falscher Typ
  L  Reload/Login, erneutes Oeffnen, Rueckfragen zum gespeicherten Check
  U  Unterbrechung (Prozessausfall simuliert): Abgleich erstattet genau einmal,
     spaeterer Abschluss scheitert sauber
  F  bekannte Fehlerpfade: genau eine Erstattung, auch mit Abgleich danach
  K  alte Clients (ohne Formular), Altlaeufe (legacy_offen), MAX-Abo
  M  Migration wiederholt, problematischer Altbestand, gesperrter Pfad
  C  Client-Abbruch am lokalen uvicorn-Server
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sqlite3
import sys
import tempfile
import threading
import time

_HIER = os.path.dirname(os.path.abspath(__file__))
_TMP = tempfile.mkdtemp(prefix="vira_hist2a_")
os.environ["AUTO_KI_DB_PATH"] = os.path.join(_TMP, "test.db")
os.environ["AUTO_KI_CHROMA_PATH"] = os.path.join(_TMP, "chroma")
os.environ["AUTO_KI_DB_BACKUP_DIR"] = os.path.join(_TMP, "bk")
os.environ["AUTO_KI_ENV"] = "development"
os.environ["AUTO_KI_RATE_LIMIT"] = "1000/minute"
sys.path.insert(0, _HIER)

# Netzsperre (nur externe Ziele; Loopback bleibt fuer asyncio/uvicorn offen).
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
import app.routers.analyse_frage as r_frage  # noqa: E402
import app.routers.kaufcheck as r_kauf  # noqa: E402
import app.routers.verkaufscheck as r_verk  # noqa: E402
from app import check_gate, check_lauf  # noqa: E402
from app.config import API_KEY, CHECK_EINGABE_MAX_ZEICHEN  # noqa: E402
from app.gemini_retry import GeminiFehlgeschlagen  # noqa: E402

H = {"Authorization": f"Bearer {API_KEY}"}
LAUFAUFRUFE: list[str] = []
ERGEBNIS_K = {"bericht": "Echter Bericht K.", "empfehlung": "kaufen", "preis_bewertung": "marktgerecht",
              "quelle": "web", "vertrauen": "hoch", "belege": []}
ERGEBNIS_V = {"bericht": "Echter Bericht V.", "quelle": "web", "vertrauen": "hoch", "belege": []}


async def lauf_kauf(body, retry=False):
    LAUFAUFRUFE.append("kauf")
    assert getattr(body, "formular", None) is None and getattr(body, "lauf_id", None) is None, \
        "Formular/Laufkennung duerfen nicht in die Analyse"
    return dict(ERGEBNIS_K)


async def lauf_verk(body, retry=False):
    LAUFAUFRUFE.append("verkauf")
    return dict(ERGEBNIS_V)


r_kauf.run_kaufcheck = lauf_kauf
r_verk.run_verkaufscheck = lauf_verk
# Die Router-eigenen Rate-Limits (10/min je IP) sind nicht Gegenstand dieses Tests;
# ohne Abschaltung liefen die vielen Laeufe in 429 statt in die geprueften Pfade.
for _mod in (r_kauf, r_verk, r_frage):
    _mod.limiter.enabled = False
# Ebenso der taegliche Versuchszaehler (P2-7, eigene Tests in test_security_block3.py).
r_kauf.verbrauche_check_versuch = lambda request: None
r_verk.verbrauche_check_versuch = lambda request: None

FRAGEN_LLM: list[str] = []


async def frage_stream(kontext, frage, verlauf, typ):
    FRAGEN_LLM.append(kontext)
    yield {"type": "text", "delta": "Antwort."}


r_frage.analyse_frage_stream = frage_stream

BODY_K = {"marke": "BMW", "modell": "3er", "baujahr": 2018, "kilometerstand": 90000, "preis_eur": 15000}
BODY_V = {"marke": "VW", "modell": "Golf", "baujahr": 2017, "kilometerstand": 80000, "preis_vorstellung": 9000}
FORM_K = {"marke": "BMW", "modell": "3er", "baujahr": "2018", "kilometerstand": "90000", "preis": "15000"}
FORM_V = {"marke": "VW", "modell": "Golf", "baujahr": "2017", "kilometerstand": "80000", "preis": "9000"}


def client():
    return TestClient(main.app, raise_server_exceptions=False)


def code(resp):
    try:
        return resp.json()["fehler"]["code"]
    except Exception:
        try:
            return resp.json()["detail"]["fehler"]["code"]
        except Exception:
            return None


def registriere(c, email):
    r = c.post("/api/v1/auth/register", json={"email": email, "password": "passwort123", "agb_akzeptiert": True})
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    setze(uid, "checks_verbleibend", 0)
    setze(uid, "email_verified", 1)
    return uid


def setze(uid, spalte, wert):
    with db.get_conn() as conn:
        conn.execute(f"UPDATE users SET {spalte}=? WHERE id=?", (wert, uid))
        conn.commit()


def stand(uid, spalte="kaufchecks_verbleibend"):
    with db.get_conn() as conn:
        return conn.execute(f"SELECT {spalte} FROM users WHERE id=?", (uid,)).fetchone()[0]


def lauf(lauf_id):
    with db.get_conn() as conn:
        r = conn.execute("SELECT * FROM check_lauf WHERE lauf_id=?", (lauf_id,)).fetchone()
        return dict(r) if r else None


def checks_zu(lauf_id):
    with db.get_conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM checks WHERE lauf_id=?", (lauf_id,)).fetchone()[0]


def lid():
    return check_lauf.neue_lauf_id()


A = client()
uid_a = registriere(A, "a@hist2a.test")

# ═══ V: Validierung vor Kontingent/Provider ══════════════════════════════════
setze(uid_a, "kaufchecks_verbleibend", 5)
LAUFAUFRUFE.clear()
gross = {"x": "y" * (CHECK_EINGABE_MAX_ZEICHEN + 10)}
k = lid()
r = A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k, "formular": gross}, headers=H)
check("V1 zu grosses Formular -> 422, kein Verbrauch, kein Lauf, keine Analyse",
      r.status_code == 422 and stand(uid_a) == 5 and lauf(k) is None and not LAUFAUFRUFE, f"HTTP {r.status_code}")
r = A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": "nicht-hex"}, headers=H)
check("V2 ungueltige Laufkennung -> 422, kein Verbrauch", r.status_code == 422 and stand(uid_a) == 5)

# ═══ N: normaler Erfolg, neuer Client ════════════════════════════════════════
k1 = lid()
r = A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k1, "formular": FORM_K}, headers=H)
j = r.json()
check("N1 Erfolg -> check_id + gespeichert, Kennung gespiegelt",
      r.status_code == 200 and isinstance(j.get("check_id"), int) and j.get("speicher_status") == "gespeichert"
      and j.get("lauf_id") == k1, f"HTTP {r.status_code} {str(j)[:160]}")
check("N2 genau ein Verbrauch, genau eine Analyse", stand(uid_a) == 4 and LAUFAUFRUFE == ["kauf"])
check("N3 Lauf abgeschlossen, genau ein Check", lauf(k1)["status"] == "abgeschlossen" and checks_zu(k1) == 1)
g = A.get(f"/api/v1/checks/{j['check_id']}").json()
erwartet = {kk: v for kk, v in j.items() if kk not in ("check_id", "speicher_status")}
check("N4 gespeicherte Eingabe = Formular, Ergebnis = tatsaechlicher Lauf",
      g["eingabe"] == FORM_K and g["ergebnis"] == erwartet and g["titel"] == "BMW 3er 2018",
      f"{g['titel']} / {str(g['ergebnis'])[:120]}")
liste = A.get("/api/v1/checks").json()
check("N5 Check steht im Verlauf", any(c["id"] == j["check_id"] for c in liste))

uid_vk = uid_a
setze(uid_a, "verkaufschecks_verbleibend", 3)
kv = lid()
rv = A.post("/api/v1/verkaufscheck", json={**BODY_V, "lauf_id": kv, "formular": FORM_V}, headers=H)
jv = rv.json()
gv = A.get(f"/api/v1/checks/{jv.get('check_id')}").json()
dump_v = {kk: v for kk, v in jv.items() if kk not in ("check_id", "speicher_status")}
check("N6 VerkaufsCheck: gespeichert, Providerwert-Regel angewendet",
      rv.status_code == 200 and jv.get("speicher_status") == "gespeichert"
      and gv["ergebnis"] == check_lauf.speicherbares_ergebnis("verkauf", dump_v),
      f"HTTP {rv.status_code}")

# ═══ S: Ergebnis-Schreibfehler, Rollback, sichere Speicherung ════════════════
orig_insert = check_lauf._insert_check


def kaputt(*a, **k):
    raise sqlite3.OperationalError("disk I/O error (simuliert)")


check_lauf._insert_check = kaputt
LAUFAUFRUFE.clear()
k2 = lid()
r = A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k2, "formular": FORM_K}, headers=H)
check_lauf._insert_check = orig_insert
j2 = r.json()
check("S1 Schreibfehler: Ergebnis trotzdem geliefert, nicht als gespeichert ausgegeben",
      r.status_code == 200 and j2.get("check_id") is None and j2.get("speicher_status") == "ausstehend"
      and j2.get("bericht") == "Echter Bericht K.", str(j2)[:160])
check("S2 Rollback: kein Check; Kennung erhalten, Ergebnis am Lauf gesichert",
      checks_zu(k2) == 0 and lauf(k2)["status"] == "ergebnis" and lauf(k2)["ergebnis"] is not None)
vor = stand(uid_a)
s = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "egal", "eingabe": {"x": 1},
                                   "ergebnis": {"bericht": "GEFAELSCHT"}, "lauf_id": k2})
check("S3 sichere Speicherung mit derselben Kennung -> 201 aus SERVER-Ergebnis",
      s.status_code == 201 and s.json()["ergebnis"]["bericht"] == "Echter Bericht K."
      and s.json()["eingabe"] == FORM_K, f"HTTP {s.status_code} {s.text[:160]}")
check("S4 keine neue Analyse, kein Verbrauch", LAUFAUFRUFE == ["kauf"] and stand(uid_a) == vor)
s2 = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "egal", "eingabe": {}, "ergebnis": {}, "lauf_id": k2})
check("S5 Wiederholung -> 200, derselbe Check", s2.status_code == 200 and s2.json()["id"] == s.json()["id"]
      and checks_zu(k2) == 1)

# S6: Schreibfehler, danach Wiederherstellung durch den Abgleich (Reload ohne Client-Zutun)
check_lauf._insert_check = kaputt
k3 = lid()
A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k3, "formular": FORM_K}, headers=H)
check_lauf._insert_check = orig_insert
liste = A.get("/api/v1/checks").json()   # Abgleich laeuft hier
check("S6 Abgleich legt den Check aus dem gesicherten Ergebnis an (Reload)",
      checks_zu(k3) == 1 and lauf(k3)["status"] == "abgeschlossen" and lauf(k3)["grund"] == "wiederhergestellt")

# ═══ A: Antwortverlust nach erfolgreichem Commit ═════════════════════════════
k4 = lid()
A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k4, "formular": FORM_K}, headers=H)  # Antwort "verloren"
st = A.get(f"/api/v1/checks/lauf/{k4}")
check("A1 Status nach verlorener Antwort: abgeschlossen + check_id",
      st.status_code == 200 and st.json()["status"] == "abgeschlossen" and isinstance(st.json()["check_id"], int))
w = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "t", "eingabe": FORM_K, "ergebnis": {}, "lauf_id": k4})
check("A2 Speicher-Wiederholung findet den vorhandenen Eintrag",
      w.status_code == 200 and w.json()["id"] == st.json()["check_id"] and checks_zu(k4) == 1)

# ═══ W: wiederholter / paralleler Laufstart mit derselben Kennung ════════════
LAUFAUFRUFE.clear()
vor = stand(uid_a)
r = A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k4, "formular": FORM_K}, headers=H)
check("W1 erneuter Start mit benutzter Kennung -> 409, keine Analyse, kein Verbrauch",
      r.status_code == 409 and code(r) == "lauf_existiert" and not LAUFAUFRUFE and stand(uid_a) == vor,
      f"HTTP {r.status_code} {code(r)}")

setze(uid_a, "kaufchecks_verbleibend", 5)
k5 = lid()
cookie = A.cookies.get("auth_token")
ergebnisse = []


def starte():
    c = client()
    c.cookies.set("auth_token", cookie)
    ergebnisse.append(c.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k5, "formular": FORM_K}, headers=H))


LAUFAUFRUFE.clear()
faeden = [threading.Thread(target=starte) for _ in range(6)]
[f.start() for f in faeden]
[f.join() for f in faeden]
ok = [x for x in ergebnisse if x.status_code == 200]
konflikt = [x for x in ergebnisse if x.status_code == 409]
abgewiesen = [x for x in ergebnisse if x.status_code != 200]
check("W2 6 parallele Starts derselben Kennung -> genau ein Lauf, ein Verbrauch, ein Check",
      len(ok) == 1 and len(ergebnisse) == 6 and stand(uid_a) == 4 and len(LAUFAUFRUFE) == 1 and checks_zu(k5) == 1
      and all(code(x) in ("lauf_existiert", "dienst_ausgelastet") for x in abgewiesen),
      f"ok={len(ok)} 409={len(konflikt)} rest={stand(uid_a)} laeufe={len(LAUFAUFRUFE)} "
      f"codes={sorted(x.status_code for x in ergebnisse)} {[x.text[:80] for x in ergebnisse if x.status_code not in (200, 409)][:2]}")

# ═══ P: paralleles POST /checks auf einen Lauf im Zustand `ergebnis` ═════════
k6 = lid()
r = A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k6}, headers=H)   # alter Client: ohne Formular
check("P0 alter Client: Ergebnis am Lauf gesichert, kein Check, ehrlich 'ausstehend'",
      r.json().get("speicher_status") == "ausstehend" and r.json().get("check_id") is None
      and lauf(k6)["status"] == "ergebnis" and checks_zu(k6) == 0)
antworten = []


def speichere():
    c = client()
    c.cookies.set("auth_token", cookie)
    antworten.append(c.post("/api/v1/checks", json={"typ": "kauf", "titel": "Alt", "eingabe": BODY_K,
                                                   "ergebnis": r.json(), "lauf_id": k6}))


faeden = [threading.Thread(target=speichere) for _ in range(10)]
[f.start() for f in faeden]
[f.join() for f in faeden]
ids = {x.json().get("id") for x in antworten if x.status_code in (200, 201)}
codes = sorted(x.status_code for x in antworten)
check("P1 10 parallele POST /checks -> genau ein Check, alle dieselbe ID",
      checks_zu(k6) == 1 and len(ids) == 1 and codes.count(201) == 1 and codes.count(200) == 9, str(codes))
check("P2 abgleich legt fuer Alt-Client-Laeufe NICHTS automatisch an (kein Formular)",
      check_lauf.abgleich(uid_a)["wiederhergestellt"] == 0)

# ═══ X: abweichender Inhalt, fremdes Konto, falscher Typ ═════════════════════
vorher = A.get(f"/api/v1/checks/{j['check_id']}").json()
x = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "ANDERS", "eingabe": {"a": 1},
                                   "ergebnis": {"bericht": "ANDERS"}, "lauf_id": k1})
nachher = A.get(f"/api/v1/checks/{j['check_id']}").json()
check("X1 abweichender Inhalt mit gleicher Kennung ueberschreibt nichts",
      x.status_code == 200 and nachher == vorher)
B = client()
uid_b = registriere(B, "b@hist2a.test")
xb = B.post("/api/v1/checks", json={"typ": "kauf", "titel": "f", "eingabe": {}, "ergebnis": {}, "lauf_id": k1})
xs = B.get(f"/api/v1/checks/lauf/{k1}")
check("X2 fremdes Konto: Speichern und Status -> 404, kein Leak",
      xb.status_code == 404 and xs.status_code == 404 and code(xb) == "lauf_unbekannt")
rb = B.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k1, "formular": FORM_K}, headers=H)
check("X3 fremdes Konto kann mit fremder Kennung keinen Lauf starten",
      rb.status_code == 409 and "status" not in json.dumps(rb.json().get("fehler", rb.json())))
xt = A.post("/api/v1/checks", json={"typ": "verkauf", "titel": "t", "eingabe": {}, "ergebnis": {}, "lauf_id": k1})
check("X4 falscher Typ -> 409", xt.status_code == 409 and code(xt) == "lauf_typ_falsch")

# ═══ L: Reload/Login, erneutes Oeffnen, Rueckfragen ══════════════════════════
A.post("/api/v1/auth/logout")
L = client()
L.post("/api/v1/auth/login", json={"email": "a@hist2a.test", "password": "passwort123"})
liste = L.get("/api/v1/checks")
offen = L.get(f"/api/v1/checks/{j['check_id']}")
FRAGEN_LLM.clear()
fr = L.post("/api/v1/analyse-frage", json={"check_id": j["check_id"], "frage": "Warum?"}, headers=H)
check("L1 nach neuem Login: Check im Verlauf und abrufbar",
      liste.status_code == 200 and any(c["id"] == j["check_id"] for c in liste.json()) and offen.status_code == 200)
check("L2 Rueckfragen zum serverseitig gespeicherten Check moeglich (Nachweis vorhanden)",
      fr.status_code == 200 and len(FRAGEN_LLM) == 1 and "Echter Bericht K." in FRAGEN_LLM[0],
      f"HTTP {fr.status_code} {fr.text[:120]}")
A = L
cookie = A.cookies.get("auth_token")

# ═══ U: Unterbrechung (Prozessausfall simuliert), Abgleich, spaeter Abschluss ═
setze(uid_a, "kaufchecks_verbleibend", 3)
orig_get_conn = check_lauf.get_conn


def db_weg():
    raise sqlite3.OperationalError("database unavailable (simuliert)")


orig_gesichert = r_kauf.persistenz_gesichert
orig_pruefe = r_kauf.pruefe_vor_lauf
r_kauf.persistenz_gesichert = lambda: True      # die DB faellt erst NACH dem Start aus
check_lauf.get_conn = db_weg          # nur der Abschluss faellt aus; Entnahme+Lauf laufen ueber check_gate
k7 = lid()
r_kauf.pruefe_vor_lauf = lambda uid, lid_: None
r = A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k7, "formular": FORM_K}, headers=H)
check_lauf.get_conn = orig_get_conn
r_kauf.persistenz_gesichert = orig_gesichert
r_kauf.pruefe_vor_lauf = orig_pruefe
check("U1 Abschluss und Ausweichpfad scheitern -> Ergebnis geliefert, 'fehlgeschlagen', Lauf bleibt 'laufend'",
      r.status_code == 200 and r.json().get("speicher_status") == "fehlgeschlagen"
      and lauf(k7)["status"] == "laufend" and checks_zu(k7) == 0 and stand(uid_a) == 2, f"{r.status_code} {r.text[:120]}")
s = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "t", "eingabe": FORM_K, "ergebnis": r.json(), "lauf_id": k7})
check("U2 offener Lauf: Speichern abgewiesen statt Client-Inhalt zu uebernehmen",
      s.status_code == 409 and code(s) == "lauf_laeuft")
A.get("/api/v1/checks")
check("U3 junger offener Lauf wird NICHT erstattet (kein Erstatten wegen Timeout)",
      lauf(k7)["status"] == "laufend" and stand(uid_a) == 2)
with db.get_conn() as conn:
    conn.execute("UPDATE check_lauf SET erstellt_at=datetime('now','-31 minutes') WHERE lauf_id=?", (k7,))
    conn.commit()
A.get("/api/v1/checks")
A.get(f"/api/v1/checks/lauf/{k7}")
check_lauf.abgleich()
check("U4 ueberfaelliger Lauf -> genau einmal erstattet (drei Abgleiche)",
      lauf(k7)["status"] == "erstattet" and lauf(k7)["grund"] == "unterbrochen" and stand(uid_a) == 3)
z = check_gate.CheckZugriff(user_id=uid_a, typ="kauf", quelle="kaufchecks_verbleibend", lauf_id=k7)
spaet = check_lauf.schliesse_ab(z, "kauf", dict(ERGEBNIS_K, lauf_id=k7))
check("U5 spaeter Abschluss nach Erstattung scheitert sauber (kein Check, kein Verbrauch)",
      spaet == (None, "fehlgeschlagen") and checks_zu(k7) == 0 and stand(uid_a) == 3)
s = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "t", "eingabe": FORM_K, "ergebnis": {}, "lauf_id": k7})
check("U6 erstatteter Lauf laesst sich nicht mehr speichern", s.status_code == 409 and code(s) == "lauf_erstattet")

# ═══ F: bekannte Fehlerpfade ═════════════════════════════════════════════════


async def lauf_kaputt(body, retry=False):
    raise GeminiFehlgeschlagen("simuliert")


r_kauf.run_kaufcheck = lauf_kaputt
vor = stand(uid_a)
k8 = lid()
r = A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": k8, "formular": FORM_K}, headers=H)
check_lauf.abgleich()
with db.get_conn() as conn:
    conn.execute("UPDATE check_lauf SET erstellt_at=datetime('now','-90 minutes') WHERE lauf_id=?", (k8,))
    conn.commit()
check_lauf.abgleich()
check("F1 Providerausfall -> 503, genau eine Erstattung, auch nach Abgleich",
      r.status_code == 503 and lauf(k8)["status"] == "erstattet" and stand(uid_a) == vor, f"{r.status_code} {stand(uid_a)}/{vor}")
r_kauf.run_kaufcheck = lauf_kauf

# ═══ K: Altlauf (legacy_offen) und MAX-Abo ═══════════════════════════════════
alt = lid()
with db.get_conn() as conn:
    conn.execute("INSERT INTO check_lauf (lauf_id, user_id, typ, status) VALUES (?,?,?,?)",
                 (alt, uid_a, "kauf", "legacy_offen"))
    conn.commit()
k_a = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "Alt", "eingabe": BODY_K,
                                     "ergebnis": {"bericht": "vom Client"}, "lauf_id": alt})
k_b = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "Alt2", "eingabe": BODY_K,
                                     "ergebnis": {"bericht": "anders"}, "lauf_id": alt})
check("K1 Altlauf: bisheriger Vertrag einmalig, Wiederholung liefert denselben",
      k_a.status_code == 201 and k_b.status_code == 200 and k_b.json()["id"] == k_a.json()["id"]
      and k_b.json()["ergebnis"]["bericht"] == "vom Client" and checks_zu(alt) == 1)
leg = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "ohne", "eingabe": {}, "ergebnis": {}})
check("K2 Legacy-Speichern ohne Kennung bleibt erlaubt (ohne Nachweis)",
      leg.status_code == 201)
setze(uid_a, "abo_typ", "max")
r_kauf.run_kaufcheck = lauf_kaputt
km = lid()
A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": km, "formular": FORM_K}, headers=H)
r_kauf.run_kaufcheck = lauf_kauf
km2 = lid()
r = A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": km2, "formular": FORM_K}, headers=H)
check("K3 MAX-Abo: Fehler -> erstattet ohne Guthabenaenderung, Erfolg -> gespeichert",
      lauf(km)["status"] == "erstattet" and lauf(km)["quelle"] == "unbegrenzt"
      and r.json().get("speicher_status") == "gespeichert")
setze(uid_a, "abo_typ", "none")

# ═══ M: Migration ════════════════════════════════════════════════════════════
with db.get_conn() as conn:
    vorher_n = conn.execute("SELECT COUNT(*) FROM checks").fetchone()[0]
db.ensure_tables()
db.ensure_tables()
with db.get_conn() as conn:
    nachher_n = conn.execute("SELECT COUNT(*) FROM checks").fetchone()[0]
check("M1 Migration wiederholt: idempotent, Index vorhanden, Bestand unveraendert",
      check_lauf.persistenz_gesichert() and vorher_n == nachher_n)

alt_db = sqlite3.connect(os.path.join(_TMP, "altbestand.db"))
alt_db.row_factory = sqlite3.Row
alt_db.executescript("""
CREATE TABLE check_lauf (lauf_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, typ TEXT NOT NULL,
                         erstellt_at DATETIME DEFAULT CURRENT_TIMESTAMP, eingeloest_at DATETIME);
CREATE TABLE checks (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, typ TEXT, titel TEXT,
                     eingabe TEXT, ergebnis TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, lauf_id TEXT);
INSERT INTO check_lauf (lauf_id, user_id, typ, eingeloest_at) VALUES ('a1', 1, 'kauf', CURRENT_TIMESTAMP);
INSERT INTO check_lauf (lauf_id, user_id, typ) VALUES ('a2', 1, 'kauf');
INSERT INTO checks (user_id, typ, titel, eingabe, ergebnis, lauf_id) VALUES (1,'kauf','x','{}','{}','dup');
INSERT INTO checks (user_id, typ, titel, eingabe, ergebnis, lauf_id) VALUES (1,'kauf','y','{}','{}','dup');
""")
vor_inhalt = [tuple(r) for r in alt_db.execute("SELECT * FROM checks ORDER BY id")]
db._migriere_lauf_persistenz(alt_db)
db._migriere_lauf_persistenz(alt_db)
alt_db.commit()
nach_inhalt = [tuple(r) for r in alt_db.execute("SELECT * FROM checks ORDER BY id")]
idx = alt_db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (db.UX_CHECKS_LAUF,)).fetchone()
zust = dict(alt_db.execute("SELECT lauf_id, status FROM check_lauf").fetchall())
check("M2 Altbestand mit Duplikaten: nichts geloescht/geaendert, Index NICHT angelegt",
      vor_inhalt == nach_inhalt and idx is None)
check("M3 Altlaeufe bekommen ihren Zustand (eingeloest -> abgeschlossen, sonst legacy_offen)",
      zust == {"a1": "abgeschlossen", "a2": "legacy_offen"}, str(zust))
alt_db.close()

with db.get_conn() as conn:
    conn.execute(f"DROP INDEX {db.UX_CHECKS_LAUF}")
    conn.commit()
vor = stand(uid_a)
LAUFAUFRUFE.clear()
r = A.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": lid(), "formular": FORM_K}, headers=H)
s = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "t", "eingabe": {}, "ergebnis": {}, "lauf_id": k1})
check("M4 ohne Eindeutigkeit: neuer Pfad gesperrt (503), nichts berechnet, keine Analyse",
      r.status_code == 503 and code(r) == "speicherung_gesperrt" and s.status_code == 503
      and stand(uid_a) == vor and not LAUFAUFRUFE, f"{r.status_code}/{s.status_code}")
db.ensure_tables()
check("M5 Migration legt den Index wieder an, Pfad wieder offen", check_lauf.persistenz_gesichert())

# ═══ C: Client-Abbruch am lokalen uvicorn-Server ═════════════════════════════
import httpx  # noqa: E402
import uvicorn  # noqa: E402


async def lauf_langsam(body, retry=False):
    LAUFAUFRUFE.append("langsam")
    await asyncio.sleep(2.0)
    return dict(ERGEBNIS_K)


r_kauf.run_kaufcheck = lauf_langsam
srv_sock = socket.socket()
srv_sock.bind(("127.0.0.1", 0))
port = srv_sock.getsockname()[1]
srv_sock.close()
server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
thread = threading.Thread(target=server.run, daemon=True)
thread.start()
for _ in range(50):
    if server.started:
        break
    time.sleep(0.1)
basis = f"http://127.0.0.1:{port}"
with httpx.Client(base_url=basis) as hc:
    hc.post("/api/v1/auth/login", json={"email": "a@hist2a.test", "password": "passwort123"})
    setze(uid_a, "kaufchecks_verbleibend", 2)
    kc = lid()
    abgebrochen = False
    try:
        hc.post("/api/v1/kaufcheck", json={**BODY_K, "lauf_id": kc, "formular": FORM_K}, headers=H, timeout=0.5)
    except httpx.TimeoutException:
        abgebrochen = True
    zwischen = (lauf(kc) or {}).get("status")
    time.sleep(3.5)
    st = hc.get(f"/api/v1/checks/lauf/{kc}")
print(f"[INFO] C: Status direkt nach Abbruch: {zwischen}; nach 3,5 s: {st.json() if st.status_code == 200 else st.status_code}")
check("C1 Client bricht ab, waehrend der Lauf noch arbeitet", abgebrochen and zwischen == "laufend")
check("C2 Lauf wurde nach dem Abbruch serverseitig abgeschlossen und gespeichert",
      st.status_code == 200 and st.json()["status"] == "abgeschlossen" and isinstance(st.json()["check_id"], int)
      and stand(uid_a) == 1, str(st.json() if st.status_code == 200 else st.status_code))
server.should_exit = True
thread.join(timeout=5)
r_kauf.run_kaufcheck = lauf_kauf

print()
if FEHLER:
    print(f"{len(FEHLER)} FEHLER:")
    for f in FEHLER:
        print("  -", f)
    raise SystemExit(1)
print("Alle HIST-2A-Tests bestanden.")
