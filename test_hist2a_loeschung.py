"""
HIST-2A — bewusste Nutzerloeschung bleibt wirksam (Gegenprobe).

Echte Router-/Transaktionspfade, Analyse gemockt, Temp-DB VOR den Imports, Netzsperre.
Ausfuehren:  python test_hist2a_loeschung.py
"""
from __future__ import annotations

import os
import socket
import sys
import tempfile

_HIER = os.path.dirname(os.path.abspath(__file__))
_TMP = tempfile.mkdtemp(prefix="vira_hist2a_del_")
os.environ["AUTO_KI_DB_PATH"] = os.path.join(_TMP, "test.db")
os.environ["AUTO_KI_CHROMA_PATH"] = os.path.join(_TMP, "chroma")
os.environ["AUTO_KI_DB_BACKUP_DIR"] = os.path.join(_TMP, "bk")
os.environ["AUTO_KI_ENV"] = "development"
os.environ["AUTO_KI_RATE_LIMIT"] = "1000/minute"
sys.path.insert(0, _HIER)

_ORIG = socket.socket.connect


def _nur_lokal(self, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if host in ("127.0.0.1", "localhost", "::1"):
        return _ORIG(self, addr)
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
import app.routers.kaufcheck as r_kauf  # noqa: E402
from app import check_lauf  # noqa: E402
from app.config import API_KEY  # noqa: E402

H = {"Authorization": f"Bearer {API_KEY}"}
ANALYSEN: list[int] = []
ERG = {"bericht": "Echter Bericht.", "empfehlung": "kaufen", "preis_bewertung": "marktgerecht",
       "quelle": "web", "vertrauen": "hoch", "belege": []}


async def lauf_kauf(body, retry=False):
    ANALYSEN.append(1)
    return dict(ERG)


r_kauf.run_kaufcheck = lauf_kauf
r_kauf.limiter.enabled = False
r_kauf.verbrauche_check_versuch = lambda request: None

BODY = {"marke": "BMW", "modell": "3er", "baujahr": 2018, "kilometerstand": 90000, "preis_eur": 15000}
FORM = {"marke": "BMW", "modell": "3er", "baujahr": "2018", "kilometerstand": "90000", "preis": "15000"}


def stand(uid):
    with db.get_conn() as conn:
        return conn.execute("SELECT kaufchecks_verbleibend FROM users WHERE id=?", (uid,)).fetchone()[0]


def anzahl_checks(lauf_id):
    with db.get_conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM checks WHERE lauf_id=?", (lauf_id,)).fetchone()[0]


def lauf(lauf_id):
    with db.get_conn() as conn:
        r = conn.execute("SELECT * FROM check_lauf WHERE lauf_id=?", (lauf_id,)).fetchone()
        return dict(r) if r else None


A = TestClient(main.app, raise_server_exceptions=False)
r = A.post("/api/v1/auth/register", json={"email": "a@del.test", "password": "passwort123", "agb_akzeptiert": True})
uid = r.json()["id"]
with db.get_conn() as conn:
    conn.execute("UPDATE users SET email_verified=1, checks_verbleibend=0, kaufchecks_verbleibend=5 WHERE id=?", (uid,))
    conn.commit()

k = check_lauf.neue_lauf_id()
res = A.post("/api/v1/kaufcheck", json={**BODY, "lauf_id": k, "formular": FORM}, headers=H)
cid = res.json().get("check_id")
check("D0 erfolgreicher Check, gespeichert, ein Verbrauch",
      res.status_code == 200 and isinstance(cid, int) and stand(uid) == 4 and len(ANALYSEN) == 1)

d = A.delete(f"/api/v1/checks/{cid}")
check("D1 Eigentuemer loescht den Check (204)", d.status_code == 204)
check("D2 Check ist aus Verlauf und Abruf verschwunden",
      all(c["id"] != cid for c in A.get("/api/v1/checks").json()) and A.get(f"/api/v1/checks/{cid}").status_code == 404)

st = A.get(f"/api/v1/checks/lauf/{k}")
check("D3 Laufstatus taeuscht keinen abrufbaren Check vor (kein check_id, Zustand 'geloescht')",
      st.status_code == 200 and st.json()["check_id"] is None and st.json()["status"] == "geloescht", str(st.json()))

s = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "spaet", "eingabe": FORM,
                                   "ergebnis": {"bericht": "altes Ergebnis"}, "lauf_id": k})
check("D4 verspaetete Speicherwiederholung hebt die Loeschung NICHT auf (409)",
      s.status_code == 409 and s.json().get("fehler", {}).get("code") == "lauf_geloescht",
      f"HTTP {s.status_code} {s.text[:140]}")
check("D5 kein neuer Eintrag aus dem alten Ergebnis", anzahl_checks(k) == 0
      and all(c["id"] != cid for c in A.get("/api/v1/checks").json()))

vorher = stand(uid)
check_lauf.abgleich(uid)
check_lauf.abgleich()
A.get("/api/v1/checks")
A.get(f"/api/v1/checks/lauf/{k}")
check("D6 Abgleich stellt nichts wieder her und erstattet nichts", anzahl_checks(k) == 0 and stand(uid) == vorher
      and lauf(k)["status"] == "geloescht")

# Zeit vergeht: auch ein alter, geloeschter Lauf wird nie erstattet.
with db.get_conn() as conn:
    conn.execute("UPDATE check_lauf SET erstellt_at=datetime('now','-5 days') WHERE lauf_id=?", (k,))
    conn.commit()
check_lauf.abgleich()
check("D7 auch nach Tagen: keine Erstattung des bewusst geloeschten, abgeschlossenen Checks",
      stand(uid) == vorher and lauf(k)["status"] == "geloescht")

# App-Neustart: Schema-/Migrationslauf und Startup-Abgleich erneut.
db.ensure_tables()
db.ensure_tables()
check_lauf.abgleich()
check("D8 nach erneutem App-Start (Migration + Abgleich): weiterhin geloescht, nichts zurueck",
      anzahl_checks(k) == 0 and stand(uid) == vorher and lauf(k)["status"] == "geloescht"
      and all(c["id"] != cid for c in A.get("/api/v1/checks").json()))

n = len(ANALYSEN)
s2 = A.post("/api/v1/kaufcheck", json={**BODY, "lauf_id": k, "formular": FORM}, headers=H)
check("D9 erneuter Start mit der alten Kennung -> 409, keine Analyse, kein Verbrauch",
      s2.status_code == 409 and len(ANALYSEN) == n and stand(uid) == vorher)

# Legacy-/Migrationsfall: Lauf 'abgeschlossen' OHNE Check (Check vor/nach Migration geloescht)
k2 = check_lauf.neue_lauf_id()
with db.get_conn() as conn:
    conn.execute("INSERT INTO check_lauf (lauf_id, user_id, typ, status, eingeloest_at) VALUES (?,?,?,?,CURRENT_TIMESTAMP)",
                 (k2, uid, "kauf", "abgeschlossen"))
    conn.commit()
s3 = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "x", "eingabe": {}, "ergebnis": {"bericht": "x"}, "lauf_id": k2})
check("D10 abgeschlossener Lauf ohne Check (Altbestand) laesst sich nicht neu befuellen",
      s3.status_code == 409 and anzahl_checks(k2) == 0, f"HTTP {s3.status_code}")

# Nachbarfaelle bleiben heil: Loeschen eines Altclient-Checks, Loeschen ohne Lauf.
k3 = check_lauf.neue_lauf_id()
r3 = A.post("/api/v1/kaufcheck", json={**BODY, "lauf_id": k3}, headers=H)   # alter Client
sp = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "alt", "eingabe": BODY,
                                    "ergebnis": r3.json(), "lauf_id": k3})
dd = A.delete(f"/api/v1/checks/{sp.json()['id']}")
again = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "alt", "eingabe": BODY,
                                       "ergebnis": r3.json(), "lauf_id": k3})
check("D11 Altclient-Check: Loeschen wirksam, Wiederholung 409", dd.status_code == 204 and again.status_code == 409
      and anzahl_checks(k3) == 0)
leg = A.post("/api/v1/checks", json={"typ": "kauf", "titel": "ohne", "eingabe": {}, "ergebnis": {}})
dl = A.delete(f"/api/v1/checks/{leg.json()['id']}")
check("D12 Legacy-Check ohne Laufkennung: speichern und loeschen unveraendert",
      leg.status_code == 201 and dl.status_code == 204)

B = TestClient(main.app, raise_server_exceptions=False)
B.post("/api/v1/auth/register", json={"email": "b@del.test", "password": "passwort123", "agb_akzeptiert": True})
fremd = B.delete(f"/api/v1/checks/{cid}")
check("D13 fremdes Konto kann nichts loeschen oder markieren", fremd.status_code in (403, 404))

print()
if FEHLER:
    print(f"{len(FEHLER)} FEHLER:")
    for f in FEHLER:
        print("  -", f)
    raise SystemExit(1)
print("Alle HIST-2A-Loeschtests bestanden.")
