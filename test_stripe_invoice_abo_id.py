"""Stripe P1: Abo-ID bei invoice.paid (subscription_cycle) in beiden Formaten.

Seit API 2025-03-31.basil steht die Abo-ID einer Rechnung nur noch unter
``parent.subscription_details.subscription``; der Webhook-Endpunkt laeuft auf
2026-05-27.dahlia. Vorher las ENFAL nur das Top-Level-Feld ``subscription`` und
setzte bei echten Verlaengerungen deshalb nie ein Kontingent zurueck.

Alle Events laufen HMAC-signiert ueber den echten Endpunkt
``POST /api/v1/payments/webhook`` (inkl. ``stripe.Webhook.construct_event``).
Geprueft werden die tatsaechlichen DB-Werte vorher/nachher, nicht nur HTTP 200.

Hermetisch: Netzsperre und Temp-DB werden VOR allen App-Importen aktiv
nachgewiesen; die lokale .env wird nicht geladen; alle Secrets sind Testwerte.
Aufruf: python test_stripe_invoice_abo_id.py
"""
import hashlib
import hmac
import json
import os
import socket
import sys
import tempfile
import time

FEHLER = []


def check(name, cond, detail=""):
    print(f"[{'OK' if cond else 'FEHLER'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FEHLER.append(name)


# ── 1) Netzsperre (nur externe Ziele; Loopback bleibt offen) ───────────────────
_LOOPBACK = ("127.0.0.1", "::1", "localhost")
_orig_connect = socket.socket.connect
_orig_create = socket.create_connection


def _connect(self, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if isinstance(host, str) and (host.startswith("127.") or host in _LOOPBACK):
        return _orig_connect(self, addr)
    raise ConnectionRefusedError(f"NETZSPERRE: {host}")


def _create(addr, *a, **k):
    if addr[0] not in _LOOPBACK:
        raise ConnectionRefusedError(f"NETZSPERRE: {addr[0]}")
    return _orig_create(addr, *a, **k)


socket.socket.connect = _connect
socket.create_connection = _create


def _gesperrt(ziel):
    try:
        if ziel[0][0].isdigit():
            s = socket.socket()
            s.settimeout(3)
            s.connect(ziel)
        else:
            socket.create_connection(ziel, timeout=3)
    except ConnectionRefusedError as e:
        return "NETZSPERRE" in str(e)
    return False


netz = _gesperrt(("1.1.1.1", 443)) and _gesperrt(("api.stripe.com", 443))
check("Netzsperre vor App-Import aktiv nachgewiesen (1.1.1.1:443, api.stripe.com:443)", netz)
if not netz:
    raise SystemExit(2)

# ── 2) Temp-DB und Test-Secrets vor App-Import ─────────────────────────────────
_TMP = tempfile.mkdtemp(prefix="stripe_invoice_abo_id_")
os.environ["AUTO_KI_DB_PATH"] = os.path.join(_TMP, "test.db")
os.environ["AUTO_KI_CHROMA_PATH"] = os.path.join(_TMP, "chroma")
os.environ["AUTO_KI_DB_BACKUP_DIR"] = os.path.join(_TMP, "bk")
os.environ["AUTO_KI_ENV"] = "development"
os.environ["AUTO_KI_RATE_LIMIT"] = "1000/minute"
for _k in [k for k in os.environ if k.startswith("STRIPE_")]:
    del os.environ[_k]
WH_SECRET = "whsec_" + "t" * 32            # Testwert, kein echtes Secret
os.environ["STRIPE_WEBHOOK_SECRET"] = WH_SECRET
os.environ["STRIPE_SECRET_KEY"] = "sk_test_" + "x" * 24

import dotenv  # noqa: E402
dotenv.load_dotenv = lambda *a, **k: False   # lokale .env nicht nachladen

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app.database as db  # noqa: E402
db.ensure_tables()
with db.get_conn() as _c:
    _pfad = _c.execute("PRAGMA database_list").fetchone()[2]
check("Temp-DB vor App-Import aktiv", os.path.normcase(_pfad) == os.path.normcase(os.environ["AUTO_KI_DB_PATH"]), _pfad)

from fastapi.testclient import TestClient  # noqa: E402
import app.config as config  # noqa: E402
import app.main as main  # noqa: E402
import app.routers.payments as pay  # noqa: E402

check("Webhook-Secret ist der Testwert", pay.STRIPE_WEBHOOK_SECRET == WH_SECRET)

# Stripe-Abruf der Subscription lokal ersetzen (nur bei gefundenem Plus-Abo).
JETZT = int(time.time())
ABRUFE = []


class _Sub:
    def __init__(self, sid):
        self.id = sid
        self.cancel_at = None
        self.current_period_start = JETZT
        self.current_period_end = JETZT + 30 * 86400


def _retrieve(sid, **_):
    ABRUFE.append(sid)
    return _Sub(sid)


pay.stripe.Subscription.retrieve = staticmethod(_retrieve)

PLUS_K, PLUS_V = config.PLUS_KAUFCHECKS_PRO_MONAT, config.PLUS_VERKAUFSCHECKS_PRO_MONAT
PRO_CHECKS = pay._ABO_CHECKS["pro"]
ALT_ENDE = "2026-11-03T00:00:00+00:00"
FELDER = ("abo_typ, checks_verbleibend, ersatzteil_suchen_verbleibend, plus_subscription_id, "
          "plus_kaufchecks_verbleibend, plus_verkaufschecks_verbleibend, plus_period_end, "
          "kaufchecks_verbleibend")

_n = [0]


def plus_user(sub_id):
    _n[0] += 1
    return _user(f"plus{_n[0]}@test.local", plus_subscription_id=sub_id, plus_kaufchecks_verbleibend=0,
                 plus_verkaufschecks_verbleibend=0, plus_period_end=ALT_ENDE, kaufchecks_verbleibend=2)


def pro_user(sub_id):
    _n[0] += 1
    return _user(f"pro{_n[0]}@test.local", abo_typ="pro", checks_verbleibend=0,
                 ersatzteil_suchen_verbleibend=0, stripe_subscription_id=sub_id)


def _user(email, **f):
    sp = {"abo_typ": "none", "checks_verbleibend": 0, **f}
    with db.get_conn() as c:
        cur = c.execute(
            f"INSERT INTO users (email, password_hash, {', '.join(sp)}) VALUES (?, ?, {', '.join('?' * len(sp))})",
            (email, "x", *sp.values()))
        c.commit()
        return cur.lastrowid


def zeile(uid):
    with db.get_conn() as c:
        return dict(c.execute(f"SELECT {FELDER} FROM users WHERE id=?", (uid,)).fetchone())


def senden(event):
    payload = json.dumps(event, separators=(",", ":"))
    ts = str(int(time.time()))
    sig = hmac.new(WH_SECRET.encode(), f"{ts}.{payload}".encode(), hashlib.sha256).hexdigest()
    cl = TestClient(main.app, raise_server_exceptions=False)
    return cl.post("/api/v1/payments/webhook", content=payload,
                   headers={"stripe-signature": f"t={ts},v1={sig}", "content-type": "application/json"})


def rechnung(evt_id, *, parent_sub=None, top_sub=None, billing_reason="subscription_cycle",
             parent_type="subscription_details"):
    inv = {"id": "in_" + evt_id, "object": "invoice", "billing_reason": billing_reason,
           "status": "paid", "customer": "cus_test"}
    if parent_sub is not None:
        inv["parent"] = {"type": parent_type, "quote_details": None,
                         "subscription_details": {"metadata": {}, "subscription": parent_sub}}
    else:
        inv["parent"] = None
    if top_sub is not None:
        inv["subscription"] = top_sub
    return {"id": evt_id, "object": "event", "api_version": "2026-05-27.dahlia", "type": "invoice.paid",
            "created": JETZT, "livemode": False, "data": {"object": inv}}


def fall(name, uid, event):
    vor = zeile(uid)
    ABRUFE.clear()
    r = senden(event)
    nach = zeile(uid)
    print(f"\n== {name} ==\n   HTTP {r.status_code} {r.text}\n   vorher:  {vor}\n   nachher: {nach}")
    check(f"{name}: HTTP 200", r.status_code == 200, f"HTTP {r.status_code}")
    return vor, nach


def plus_zurueckgesetzt(vor, nach):
    return (nach["plus_kaufchecks_verbleibend"] == PLUS_K and nach["plus_verkaufschecks_verbleibend"] == PLUS_V
            and nach["plus_period_end"] != vor["plus_period_end"]
            and nach["kaufchecks_verbleibend"] == vor["kaufchecks_verbleibend"])   # gekauft bleibt


# ── Positive Faelle ────────────────────────────────────────────────────────────
u = plus_user("sub_plus_dahlia")
vor, nach = fall("Plus, dahlia (parent, String-ID)", u, rechnung("evt_plus_dahlia", parent_sub="sub_plus_dahlia"))
check("Plus dahlia: Kontingent zurueckgesetzt, gekauftes Guthaben unveraendert", plus_zurueckgesetzt(vor, nach))
check("Plus dahlia: Periode bei Stripe abgefragt", ABRUFE == ["sub_plus_dahlia"], str(ABRUFE))

u = pro_user("sub_pro_dahlia")
vor, nach = fall("Legacy-Pro, dahlia (parent, String-ID)", u, rechnung("evt_pro_dahlia", parent_sub="sub_pro_dahlia"))
check("Legacy-Pro dahlia: checks_verbleibend zurueckgesetzt",
      nach["checks_verbleibend"] == PRO_CHECKS and nach["abo_typ"] == "pro", str(nach))

u = plus_user("sub_plus_obj")
vor, nach = fall("Plus, dahlia (parent, Objekt mit id)", u,
                 rechnung("evt_plus_obj", parent_sub={"id": "sub_plus_obj", "object": "subscription"}))
check("Plus Objekt-ID: Kontingent zurueckgesetzt", plus_zurueckgesetzt(vor, nach))

u = plus_user("sub_plus_alt")
vor, nach = fall("Plus, Altformat (Top-Level subscription)", u, rechnung("evt_plus_alt", top_sub="sub_plus_alt"))
check("Plus Altformat: Kontingent zurueckgesetzt", plus_zurueckgesetzt(vor, nach))

u = pro_user("sub_pro_alt_obj")
vor, nach = fall("Legacy-Pro, Altformat (Top-Level, Objekt mit id)", u,
                 rechnung("evt_pro_alt_obj", top_sub={"id": "sub_pro_alt_obj", "object": "subscription"}))
check("Legacy-Pro Altformat Objekt: zurueckgesetzt", nach["checks_verbleibend"] == PRO_CHECKS)

u = plus_user("sub_plus_beide")
vor, nach = fall("Plus, beide Stellen mit derselben ID", u,
                 rechnung("evt_plus_beide", parent_sub="sub_plus_beide", top_sub="sub_plus_beide"))
check("Gleiche ID an beiden Stellen: zurueckgesetzt", plus_zurueckgesetzt(vor, nach))

# ── Negative Faelle: nichts darf sich aendern ─────────────────────────────────
def unveraendert(name, uid, event):
    vor, nach = fall(name, uid, event)
    check(f"{name}: DB unveraendert", vor == nach, f"{vor} -> {nach}")
    check(f"{name}: kein Stripe-Abruf", ABRUFE == [], str(ABRUFE))


unveraendert("Fehlende ID (parent=null, kein Top-Level)", plus_user("sub_plus_fehlt"),
             rechnung("evt_fehlt"))
unveraendert("Leere ID im parent", plus_user("sub_plus_leer"),
             rechnung("evt_leer", parent_sub=""))
unveraendert("Unbekannte ID (Plus-Konto mit anderer ID)", plus_user("sub_plus_bekannt"),
             rechnung("evt_unbekannt", parent_sub="sub_voellig_unbekannt"))
unveraendert("Unbekannte ID (Pro-Konto mit anderer ID)", pro_user("sub_pro_bekannt"),
             rechnung("evt_unbekannt_pro", parent_sub="sub_voellig_unbekannt_2"))
_w = plus_user("sub_plus_wider")
unveraendert("Widerspruechliche IDs (parent bekannt, Top-Level anders)", _w,
             rechnung("evt_wider", parent_sub="sub_plus_wider", top_sub="sub_anderes"))
unveraendert("Widerspruechliche IDs (Top-Level bekannt, parent anders)", pro_user("sub_pro_wider"),
             rechnung("evt_wider_2", parent_sub="sub_anderes_2", top_sub="sub_pro_wider"))
unveraendert("Manuelle Rechnung mit bekannter ID", plus_user("sub_plus_manuell"),
             rechnung("evt_manuell", parent_sub="sub_plus_manuell", billing_reason="manual"))
unveraendert("Erstrechnung (subscription_create) mit bekannter ID", pro_user("sub_pro_create"),
             rechnung("evt_create", parent_sub="sub_pro_create", billing_reason="subscription_create"))
unveraendert("parent.type ist nicht subscription_details", plus_user("sub_plus_quote"),
             rechnung("evt_quote", parent_sub="sub_plus_quote", parent_type="quote_details"))

# ── Idempotenz: dasselbe Event setzt nur einmal zurueck ───────────────────────
u = plus_user("sub_plus_idem")
ev = rechnung("evt_idem", parent_sub="sub_plus_idem")
vor, nach = fall("Idempotenz, erste Zustellung", u, ev)
check("Idempotenz: erste Zustellung setzt zurueck", plus_zurueckgesetzt(vor, nach))
with db.get_conn() as c:   # Nutzer verbraucht danach Kontingent
    c.execute("UPDATE users SET plus_kaufchecks_verbleibend=1, plus_verkaufschecks_verbleibend=0 WHERE id=?", (u,))
    c.commit()
vor2, nach2 = fall("Idempotenz, gleiches Event erneut", u, ev)
check("Idempotenz: zweite Zustellung aendert nichts", vor2 == nach2 and nach2["plus_kaufchecks_verbleibend"] == 1,
      f"{vor2} -> {nach2}")
check("Idempotenz: kein zweiter Stripe-Abruf", ABRUFE == [], str(ABRUFE))

u = pro_user("sub_pro_idem")
ev = rechnung("evt_idem_pro", parent_sub="sub_pro_idem")
fall("Idempotenz Pro, erste Zustellung", u, ev)
with db.get_conn() as c:
    c.execute("UPDATE users SET checks_verbleibend=3 WHERE id=?", (u,))
    c.commit()
vor2, nach2 = fall("Idempotenz Pro, gleiches Event erneut", u, ev)
check("Idempotenz Pro: zweite Zustellung aendert nichts", nach2["checks_verbleibend"] == 3, str(nach2))

# ── Signatur bleibt Pflicht ───────────────────────────────────────────────────
u = plus_user("sub_plus_sig")
vor = zeile(u)
r = TestClient(main.app, raise_server_exceptions=False).post(
    "/api/v1/payments/webhook", content=json.dumps(rechnung("evt_sig", parent_sub="sub_plus_sig")),
    headers={"stripe-signature": f"t={int(time.time())},v1={'0' * 64}", "content-type": "application/json"})
check("Falsche Signatur: HTTP 400 und DB unveraendert", r.status_code == 400 and zeile(u) == vor, f"HTTP {r.status_code}")

print()
if FEHLER:
    print(f"{len(FEHLER)} FEHLER:")
    for f in FEHLER:
        print("  -", f)
    raise SystemExit(1)
print("Alle Stripe-invoice.paid-Abo-ID-Tests bestanden.")
