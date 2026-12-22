"""
Test: manuelle KaufCheck-Gutschrift (Entscheidung 9 vom 22.12.2026).

Die Funktion bleibt erhalten; geprüft wird ihre Absicherung. Ohne Netz, Temp-DB über
scripts/test_isolated.py. Es wird ein Test-Admin-Key gesetzt, kein echter.
  A1  ohne Authorization: 401, keine Gutschrift
  A2  Consumer-Key statt Admin-Key: 403, keine Gutschrift
  A3  falscher Admin-Key: 403, keine Gutschrift
  A4  ohne gesetzten Admin-Key (Server): jeder Aufruf 403 (fail-closed)
  A5  gültig: additiv, vorher/nachher stimmen, bestehendes Guthaben bleibt erhalten
  A6  E-Mail mit Großbuchstaben/Leerzeichen findet das Konto (wie Login)
  A7  anzahl 0, negativ, über Obergrenze: 400, keine Gutschrift
  A8  unbekannte E-Mail: 404; gelöschtes Konto: 404, keine Gutschrift
  A9  jede Gutschrift steht im Log, ohne E-Mail-Adresse und ohne Key
  A10 Prüfung des Keys vor jeder Body-Verarbeitung der DB (kein Konto-Orakel ohne Key)
Ausführen:  python scripts/test_isolated.py test_admin_gutschrift.py
"""
import logging
import sys

sys.path.insert(0, ".")
FEHLER = []


def check(name, cond, info=""):
    print(f"[{'OK' if cond else 'FEHLER'}] {name}" + (f" ({info})" if info and not cond else ""))
    if not cond:
        FEHLER.append(name)


from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from app.config import API_KEY  # noqa: E402
import app.auth as auth_mod  # noqa: E402
import app.database as db  # noqa: E402
import app.routers.admin as admin  # noqa: E402

TEST_ADMIN_KEY = "test-admin-schluessel-nur-fuer-diesen-test-0123456789"
auth_mod.ADMIN_API_KEY = TEST_ADMIN_KEY


class _Sammler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.zeilen: list[str] = []

    def emit(self, record):
        self.zeilen.append(record.getMessage())


LOG = _Sammler()
logging.getLogger().addHandler(LOG)

c = TestClient(app, raise_server_exceptions=False)
URL = "/api/v1/admin/grant-kaufchecks"
ADMIN = {"Authorization": f"Bearer {TEST_ADMIN_KEY}"}


def konto(email, guthaben=0, geloescht=False):
    with db.get_conn() as conn:
        uid = conn.execute(
            "INSERT INTO users (email, password_hash, abo_typ, email_verified, deleted_at, kaufchecks_verbleibend)"
            " VALUES (?,?,?,1,?,?)",
            (email, "x", "none", "2026-01-01 00:00:00" if geloescht else None, guthaben)).lastrowid
    return uid


def guthaben(uid):
    with db.get_conn() as conn:
        return conn.execute("SELECT kaufchecks_verbleibend FROM users WHERE id=?", (uid,)).fetchone()[0]


uid = konto("esad-test@example.invalid", guthaben=2)
weg = konto("weg@example.invalid", guthaben=1, geloescht=True)
body = {"email": "esad-test@example.invalid", "anzahl": 3}

r = c.post(URL, json=body)
check("A1 ohne Authorization -> 401", r.status_code == 401, r.status_code)
r = c.post(URL, json=body, headers={"Authorization": f"Bearer {API_KEY}"})
check("A2 Consumer-Key -> 403", r.status_code == 403, r.status_code)
r = c.post(URL, json=body, headers={"Authorization": "Bearer falsch"})
check("A3 falscher Admin-Key -> 403", r.status_code == 403, r.status_code)
auth_mod.ADMIN_API_KEY = ""
r = c.post(URL, json=body, headers={"Authorization": "Bearer "})
check("A4 Server ohne Admin-Key: leerer Bearer -> abgewiesen", r.status_code in (401, 403), r.status_code)
r = c.post(URL, json=body, headers=ADMIN)
check("A4 Server ohne Admin-Key: alter Key -> 403 (fail-closed)", r.status_code == 403, r.status_code)
auth_mod.ADMIN_API_KEY = TEST_ADMIN_KEY
check("A1-A4 keine Gutschrift ohne gültigen Admin-Key", guthaben(uid) == 2, guthaben(uid))

LOG.zeilen.clear()
r = c.post(URL, json=body, headers=ADMIN)
j = r.json() if r.status_code == 200 else {}
check("A5 gültig -> 200", r.status_code == 200, r.status_code)
check("A5 additiv: 2 + 3 = 5", guthaben(uid) == 5, guthaben(uid))
check("A5 Antwort vorher/nachher", j.get("kaufchecks_verbleibend_vorher") == 2 and j.get("kaufchecks_verbleibend_nachher") == 5, j)

r = c.post(URL, json={"email": "  Esad-Test@Example.INVALID ", "anzahl": 1}, headers=ADMIN)
check("A6 Groß-/Kleinschreibung und Leerzeichen wie beim Login", r.status_code == 200 and guthaben(uid) == 6,
      (r.status_code, guthaben(uid)))

for anzahl in (0, -1, admin.ADMIN_GUTSCHRIFT_MAX + 1, 100000):
    r = c.post(URL, json={"email": "esad-test@example.invalid", "anzahl": anzahl}, headers=ADMIN)
    check(f"A7 anzahl={anzahl} -> 400", r.status_code == 400, r.status_code)
check("A7 keine Gutschrift bei ungültiger Anzahl", guthaben(uid) == 6, guthaben(uid))
check("A7 Obergrenze ist 50", admin.ADMIN_GUTSCHRIFT_MAX == 50)
r = c.post(URL, json={"email": "esad-test@example.invalid", "anzahl": admin.ADMIN_GUTSCHRIFT_MAX}, headers=ADMIN)
check("A7 genau die Obergrenze ist erlaubt", r.status_code == 200 and guthaben(uid) == 56, (r.status_code, guthaben(uid)))

r = c.post(URL, json={"email": "niemand@example.invalid", "anzahl": 1}, headers=ADMIN)
check("A8 unbekannte E-Mail -> 404", r.status_code == 404, r.status_code)
r = c.post(URL, json={"email": "weg@example.invalid", "anzahl": 1}, headers=ADMIN)
check("A8 gelöschtes Konto -> 404", r.status_code == 404, r.status_code)
check("A8 gelöschtes Konto bekommt nichts", guthaben(weg) == 1, guthaben(weg))

gut = [z for z in LOG.zeilen if z.startswith("admin_gutschrift ")]
check("A9 jede erfolgreiche Gutschrift im Log (3)", len(gut) == 3, gut)
check("A9 Log nennt Konto-ID, Anzahl, vorher, nachher", bool(gut) and f"user_id={uid} anzahl=3 vorher=2 nachher=5" in gut[0], gut[:1])
check("A9 Log ohne E-Mail-Adresse und ohne Key",
      not any("@" in z or TEST_ADMIN_KEY in z for z in LOG.zeilen), [z for z in LOG.zeilen if "@" in z][:2])

r_ohne = c.post(URL, json={"email": "niemand@example.invalid", "anzahl": 1})
r_ohne2 = c.post(URL, json={"email": "esad-test@example.invalid", "anzahl": 1}, headers={"Authorization": "Bearer falsch"})
check("A10 ohne gültigen Key keine Unterscheidung bekannt/unbekannt",
      r_ohne.status_code in (401, 403) and r_ohne2.status_code == 403, (r_ohne.status_code, r_ohne2.status_code))

print()
if FEHLER:
    print(f"FEHLGESCHLAGEN: {len(FEHLER)}")
    for f in FEHLER:
        print("  -", f)
    sys.exit(1)
print("Alle Prüfungen bestanden.")
