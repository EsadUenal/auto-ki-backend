"""
Provider-Kapazitaet: 8 reservierte Plaetze fuer Checks mit bevorzugter Berechtigung
im 32er-Pool (Kontolimit 2 bleibt).

Bevorzugt (serverseitig, check_gate.hat_bevorzugte_berechtigung): MAX-Abo, Plus-
Monatskontingent, gekauftes typgebundenes Guthaben — fuer GENAU diesen Check.
Altguthaben (checks_verbleibend) bleibt nutzbar, zaehlt aber wie "andere".

Echte Router (Gate via @provider_action, Versuchszaehler, Entnahme, Laufanlage),
gemockte Analyse, die offen gehalten wird. Andere Funktionen belegen Plaetze ueber
den echten provider_scope. Temp-DB und Netzsperre VOR jedem App-Import, kein Provider.
Ausfuehren:  python test_check_reserve.py

  R1  24 andere Aktionen: weitere andere abgewiesen, 8 bevorzugte Checks (beide
      Endpunkte, alle Berechtigungsarten) starten, 33. Start abgewiesen — ohne
      Aenderung an Guthaben, Versuchszaehler und Laufanlage
  R2  ohne andere Aktionen: alle 32 Plaetze fuer bevorzugte Checks nutzbar
  R3  gemischte parallele Starts
  R4  Freigabe bei Erfolg, Fehler und Abbruch
  R5  Limit 2 je Konto bleibt
  R6  Regel fuer abweichende Gesamtgrenzen: Reserve = min(8, Gesamt // 4)
  R7  Altguthaben: nutzbar, zaehlt als "andere"; fehlendes/unpassendes Guthaben
  R8  zwei konkurrierende Starts auf dasselbe letzte Guthaben (verschiedene Laufkennungen)
  R9  inzwischen ungueltiger Anspruch: keine Abbuchung, kein Lauf, Platz frei
  R10 Vorabpruefung und Abbuchung teilen eine Regelkette (gleiche Quelle, lesend)
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess
import sys
import tempfile

_HIER = os.path.dirname(os.path.abspath(__file__))
_TMP = tempfile.mkdtemp(prefix="vira_reserve_")
os.environ["AUTO_KI_DB_PATH"] = os.path.join(_TMP, "test.db")
os.environ["AUTO_KI_CHROMA_PATH"] = os.path.join(_TMP, "chroma")
os.environ["AUTO_KI_DB_BACKUP_DIR"] = os.path.join(_TMP, "bk")
os.environ["AUTO_KI_ENV"] = "development"
os.environ["AUTO_KI_RATE_LIMIT"] = "100000/minute"
os.environ["AUTO_KI_PROVIDER_GLOBAL_MAX_CONCURRENT"] = "32"   # Produktionswert
os.environ["AUTO_KI_PROVIDER_USER_MAX_CONCURRENT"] = "2"      # Produktionswert
sys.path.insert(0, _HIER)

_ORIG = socket.socket.connect


def _nur_lokal(self, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if host in ("127.0.0.1", "localhost", "::1"):
        return _ORIG(self, addr)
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

import httpx  # noqa: E402
import app.main as main  # noqa: E402
import app.routers.kaufcheck as r_kauf  # noqa: E402
import app.routers.user_auth as r_auth  # noqa: E402
import app.routers.verkaufscheck as r_verk  # noqa: E402
from app import check_gate, check_lauf  # noqa: E402
from app import provider_control as pc  # noqa: E402
from app.config import (API_KEY, PROVIDER_CHECK_RESERVE, PROVIDER_GLOBAL_MAX_CONCURRENT,  # noqa: E402
                        PROVIDER_USER_MAX_CONCURRENT)

logging.getLogger("app.mailer").setLevel(logging.CRITICAL)
check("CFG gesamt=32, je Konto=2, Reserve=8",
      (PROVIDER_GLOBAL_MAX_CONCURRENT, PROVIDER_USER_MAX_CONCURRENT, PROVIDER_CHECK_RESERVE) == (32, 2, 8))

for _m in (r_kauf, r_verk, r_auth):
    if hasattr(_m, "limiter"):
        _m.limiter.enabled = False   # Router-Rate-Limits (je IP) sind nicht Gegenstand

H = {"Authorization": f"Bearer {API_KEY}"}
TOR = asyncio.Event()
LAUF = {"n": 0, "fehler": False}


async def _halten():
    LAUF["n"] += 1
    try:
        await TOR.wait()
        if LAUF["fehler"]:
            raise RuntimeError("simulierter Analysefehler")
    finally:
        LAUF["n"] -= 1


async def lauf_kauf(body, retry=False):
    await _halten()
    return {"bericht": "B", "empfehlung": "kaufen", "preis_bewertung": "marktgerecht",
            "quelle": "web", "vertrauen": "hoch", "belege": []}


async def lauf_verk(body, retry=False):
    await _halten()
    return {"bericht": "B", "quelle": "web", "vertrauen": "hoch", "belege": []}


r_kauf.run_kaufcheck = lauf_kauf
r_verk.run_verkaufscheck = lauf_verk

BODY_K = {"marke": "BMW", "modell": "3er", "baujahr": 2018, "kilometerstand": 90000, "preis_eur": 15000}
BODY_V = {"marke": "VW", "modell": "Golf", "baujahr": 2017, "kilometerstand": 80000, "preis_vorstellung": 9000}
SPALTEN = ("kaufchecks_verbleibend", "verkaufschecks_verbleibend", "checks_verbleibend",
           "plus_kaufchecks_verbleibend", "plus_verkaufschecks_verbleibend")


def q(sql, *a):
    with db.get_conn() as conn:
        return conn.execute(sql, a).fetchone()[0]


def stand(uid):
    with db.get_conn() as conn:
        r = conn.execute(f"SELECT {', '.join(SPALTEN)} FROM users WHERE id=?", (uid,)).fetchone()
    return tuple(r)


def versuche(uid):
    return q("SELECT COUNT(*) FROM usage_taeglich WHERE schluessel=?", f"user:{uid}")


def laeufe():
    return q("SELECT COUNT(*) FROM check_lauf")


def code(r):
    try:
        j = r.json()
        return (j.get("fehler") or j.get("detail", {}).get("fehler") or {}).get("code")
    except Exception:
        return None


# Berechtigungsarten: (kauf, verkauf, legacy, plus_kauf, plus_verkauf, plus_aktiv, max)
ARTEN = {
    "gekauft_kauf":   dict(kaufchecks_verbleibend=1),
    "gekauft_verk":   dict(verkaufschecks_verbleibend=1),
    "plus_kauf":      dict(plus_kaufchecks_verbleibend=1, plus_period_end="2099-01-01 00:00:00"),
    "plus_verk":      dict(plus_verkaufschecks_verbleibend=1, plus_period_end="2099-01-01 00:00:00"),
    "max":            dict(abo_typ="max"),
    "altguthaben":    dict(checks_verbleibend=1),
    "keins":          dict(),
    "nur_verkauf":    dict(verkaufschecks_verbleibend=1),     # fuer KaufCheck unpassend
    "plus_abgelaufen": dict(plus_kaufchecks_verbleibend=1, plus_period_end="2000-01-01 00:00:00"),
}
_NR = {"i": 0}


async def konto(art="gekauft_kauf", **extra):
    _NR["i"] += 1
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app, raise_app_exceptions=False),
                          base_url="http://test", timeout=60)
    r = await c.post("/api/v1/auth/register",
                     json={"email": f"r{_NR['i']}@reserve.test", "password": "passwort123", "agb_akzeptiert": True})
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    werte = dict(checks_verbleibend=0, email_verified=1, kaufchecks_verbleibend=0, verkaufschecks_verbleibend=0)
    werte.update(ARTEN[art])
    werte.update(extra)
    with db.get_conn() as conn:
        for k, v in werte.items():
            conn.execute(f"UPDATE users SET {k}=? WHERE id=?", (v, uid))
        conn.commit()
    return c, uid


def endpunkt_von(art):
    return "verkauf" if art in ("gekauft_verk", "plus_verk") else "kauf"


async def start(c, endpunkt, lauf_id=None):
    if endpunkt == "kauf":
        body = dict(BODY_K)
        pfad = "/api/v1/kaufcheck"
    else:
        body = dict(BODY_V)
        pfad = "/api/v1/verkaufscheck"
    if lauf_id:
        body["lauf_id"] = lauf_id
    return await c.post(pfad, json=body, headers=H)


async def andere(feature, key, ergebnis: list):
    """Belegt einen Platz wie Chat/AutoFinder/Rueckfrage; haelt bis TOR."""
    try:
        async with pc.provider_scope(feature, key=key):
            ergebnis.append("an")
            await TOR.wait()
            if LAUF["fehler"]:
                raise RuntimeError("simulierter Fehler in anderer Aktion")
    except pc.ProviderCapacityExceeded:
        ergebnis.append("ab")


async def stabil():
    for _ in range(150):
        await asyncio.sleep(0.02)


def frei():
    return pc._global_active == 0 and pc._other_active == 0 and not pc._active_by_key


ANDERE_FEATURES = ("chat", "autofinder", "analyse_frage", "ersatzteile", "inseratsoptimierung")
PRIO_ARTEN = ["gekauft_kauf", "gekauft_verk", "plus_kauf", "plus_verk", "max", "gekauft_kauf", "gekauft_verk", "max"]


async def main_async():
    # ── R1 ───────────────────────────────────────────────────────────────────
    TOR.clear()
    res_andere: list[str] = []
    andere_tasks = [asyncio.create_task(andere(ANDERE_FEATURES[i % 5], f"a{i}", res_andere)) for i in range(24)]
    await stabil()
    check("R1 24 andere Aktionen laufen", res_andere.count("an") == 24 and pc._other_active == 24)
    extra: list[str] = []
    await andere("chat", "a-extra", extra)
    check("R1 25. andere Aktion abgewiesen (Reserve geschuetzt)", extra == ["ab"], str(extra))
    konten = [await konto(a) for a in PRIO_ARTEN]
    konto9 = await konto("gekauft_kauf")
    konto_alt = await konto("altguthaben")
    konto_keins = await konto("keins")
    konto_unpassend = await konto("nur_verkauf")
    tasks = [asyncio.create_task(start(c, endpunkt_von(PRIO_ARTEN[i]))) for i, (c, _) in enumerate(konten)]
    await stabil()
    check("R1 8 bevorzugte Checks (beide Endpunkte, alle Berechtigungsarten) starten zusaetzlich",
          LAUF["n"] == 8 and not any(t.done() for t in tasks), f"laufend={LAUF['n']}")
    check("R1 Pool voll: 32 gesamt, davon 24 andere", pc._global_active == 32 and pc._other_active == 24)
    for name, (c, uid), ep in (("33. bevorzugter Check", konto9, "kauf"),
                               ("Check mit Altguthaben", konto_alt, "kauf"),
                               ("Check ohne Guthaben", konto_keins, "kauf"),
                               ("Check mit unpassendem Guthaben", konto_unpassend, "kauf")):
        vorher = (stand(uid), versuche(uid), laeufe())
        r = await start(c, ep)
        nachher = (stand(uid), versuche(uid), laeufe())
        check(f"R1 {name} -> 503 dienst_ausgelastet", r.status_code == 503 and code(r) == "dienst_ausgelastet",
              f"{r.status_code} {code(r)}")
        check(f"R1 {name}: Guthaben, Versuchszaehler und Laufanlage unveraendert", vorher == nachher,
              f"{vorher} -> {nachher}")
    TOR.set()
    res = await asyncio.gather(*tasks)
    await asyncio.gather(*andere_tasks)
    check("R1 8 bevorzugte Checks enden mit 200", all(x.status_code == 200 for x in res),
          str([x.status_code for x in res]))
    check("R1 genau 1 Guthaben je bevorzugtem Konto entnommen (max: keines)",
          all(sum(stand(u)) == (0 if a == "max" else 0) for a, (_, u) in zip(PRIO_ARTEN, konten)))
    check("R4 alle Plaetze nach Erfolg frei", frei(), f"g={pc._global_active} o={pc._other_active}")
    for c, _ in konten + [konto9, konto_alt, konto_keins, konto_unpassend]:
        await c.aclose()

    # ── R2 ───────────────────────────────────────────────────────────────────
    TOR.clear()
    konten = [await konto("gekauft_kauf" if i % 2 else "gekauft_verk") for i in range(33)]
    tasks = [asyncio.create_task(start(c, "kauf" if i % 2 else "verkauf")) for i, (c, _) in enumerate(konten)]
    await stabil()
    ab = [t.result() for t in tasks if t.done()]
    check("R2 ohne andere Aktionen: 32 bevorzugte Checks laufen", LAUF["n"] == 32, f"laufend={LAUF['n']}")
    check("R2 genau 1 Check abgewiesen (503)", len(ab) == 1 and ab[0].status_code == 503
          and code(ab[0]) == "dienst_ausgelastet")
    TOR.set()
    await asyncio.gather(*tasks)
    check("R2 Plaetze frei", frei())
    for c, _ in konten:
        await c.aclose()

    # ── R3 ───────────────────────────────────────────────────────────────────
    for runde, (n_andere, n_checks) in enumerate(((30, 10), (40, 40), (10, 30))):
        TOR.clear()
        res_andere = []
        konten = [await konto("gekauft_kauf" if i % 2 else "gekauft_verk") for i in range(n_checks)]
        alle = []
        for i in range(max(n_andere, n_checks)):
            if i < n_andere:
                alle.append(asyncio.create_task(andere(ANDERE_FEATURES[i % 5], f"m{runde}-{i}", res_andere)))
            if i < n_checks:
                alle.append(asyncio.create_task(start(konten[i][0], "kauf" if i % 2 else "verkauf")))
        await stabil()
        an_andere = res_andere.count("an")
        an_checks = LAUF["n"]
        check(f"R3.{runde} gemischt {n_andere}+{n_checks}: andere<=24, gesamt<=32",
              an_andere <= 24 and pc._global_active <= 32 and pc._other_active == an_andere,
              f"andere={an_andere} checks={an_checks} gesamt={pc._global_active}")
        check(f"R3.{runde} bevorzugte Checks erhalten mindestens die Reserve",
              an_checks >= min(n_checks, 8) and an_checks + an_andere == pc._global_active,
              f"checks={an_checks}")
        TOR.set()
        await asyncio.gather(*alle)
        check(f"R3.{runde} Plaetze frei", frei())
        for c, _ in konten:
            await c.aclose()

    # ── R4 Fehler und Abbruch ────────────────────────────────────────────────
    TOR.clear()
    LAUF["fehler"] = True
    c, uid = await konto("gekauft_kauf", kaufchecks_verbleibend=2)
    res_andere = []
    t_check = asyncio.create_task(start(c, "kauf"))
    t_and = asyncio.create_task(andere("chat", "fehler-chat", res_andere))
    await stabil()
    check("R4 vor Fehler belegt: 1 Check + 1 andere", pc._global_active == 2 and pc._other_active == 1,
          f"g={pc._global_active} o={pc._other_active}")
    TOR.set()
    r = await t_check
    try:
        await t_and
    except RuntimeError:
        pass
    check("R4 Check-Fehler -> 500, Guthaben erstattet", r.status_code == 500 and stand(uid)[0] == 2,
          f"{r.status_code} {stand(uid)}")
    check("R4 Plaetze nach Fehler frei", frei(), f"g={pc._global_active} o={pc._other_active}")
    LAUF["fehler"] = False

    TOR.clear()
    res_andere = []
    t_check = asyncio.create_task(start(c, "kauf"))
    t_and = asyncio.create_task(andere("autofinder", "abbruch-af", res_andere))
    await stabil()
    check("R4 vor Abbruch belegt", pc._global_active == 2 and pc._other_active == 1)
    t_check.cancel()
    t_and.cancel()
    for t in (t_check, t_and):
        try:
            await t
        except (asyncio.CancelledError, Exception):
            pass
    await stabil()
    check("R4 Plaetze nach Abbruch frei", frei(), f"g={pc._global_active} o={pc._other_active}")
    await c.aclose()

    # ── R5 ───────────────────────────────────────────────────────────────────
    TOR.clear()
    c, uid = await konto("gekauft_kauf", kaufchecks_verbleibend=5, verkaufschecks_verbleibend=5)
    tasks = [asyncio.create_task(start(c, a)) for a in ("kauf", "verkauf", "kauf")]
    await stabil()
    ab = [t.result() for t in tasks if t.done()]
    check("R5 je Konto 2 gleichzeitig, 3. abgewiesen",
          LAUF["n"] == 2 and len(ab) == 1 and ab[0].status_code == 503 and code(ab[0]) == "dienst_ausgelastet")
    TOR.set()
    await asyncio.gather(*tasks)
    check("R5 Plaetze frei", frei())
    await c.aclose()

    # ── R7 Altguthaben, fehlendes/unpassendes Guthaben ───────────────────────
    TOR.clear()
    c_alt, u_alt = await konto("altguthaben")
    t = asyncio.create_task(start(c_alt, "kauf"))
    await stabil()
    check("R7 Altguthaben ist nutzbar (Pool frei): Check laeuft, zaehlt als 'andere'",
          LAUF["n"] == 1 and pc._other_active == 1 and pc._global_active == 1)
    TOR.set()
    r = await t
    check("R7 Altguthaben: 200 und Altguthaben um 1 reduziert", r.status_code == 200 and stand(u_alt)[2] == 0)
    # Altguthaben-Checks fuellen nur den 'andere'-Anteil; bevorzugte danach weiter moeglich
    TOR.clear()
    alt = [await konto("altguthaben") for _ in range(25)]
    prio = await konto("gekauft_kauf")
    t_alt = [asyncio.create_task(start(c, "kauf")) for c, _ in alt]
    await stabil()
    check("R7 24 Altguthaben-Checks laufen, der 25. wird abgewiesen",
          LAUF["n"] == 24 and sum(1 for x in t_alt if x.done()) == 1, f"laufend={LAUF['n']}")
    t_prio = asyncio.create_task(start(prio[0], "kauf"))
    await stabil()
    check("R7 bevorzugter Check wird trotz 24 'anderen' angenommen", LAUF["n"] == 25 and not t_prio.done())
    TOR.set()
    await asyncio.gather(*t_alt, t_prio)
    check("R7 Plaetze frei", frei())
    for c, _ in alt + [prio, (c_alt, u_alt)]:
        await c.aclose()

    # fehlendes / unpassendes Guthaben bei freiem Pool: 402, kein Lauf, Platz frei
    for art in ("keins", "nur_verkauf", "plus_abgelaufen_ohne_rest"):
        a = "plus_abgelaufen" if art == "plus_abgelaufen_ohne_rest" else art
        c, uid = await konto(a, **({"plus_kaufchecks_verbleibend": 1} if a == "plus_abgelaufen" else {}))
        vorher = (stand(uid), versuche(uid), laeufe())
        r = await start(c, "kauf")
        check(f"R7 {art}: 402 payment_required, kein Lauf, Platz frei",
              r.status_code == 402 and code(r) == "payment_required" and laeufe() == vorher[2] and frei(),
              f"{r.status_code} {code(r)} frei={frei()}")
        check(f"R7 {art}: Guthaben unveraendert", stand(uid) == vorher[0])
        await c.aclose()

    # ── R8 zwei konkurrierende Starts, dasselbe letzte Guthaben ──────────────
    TOR.clear()
    c, uid = await konto("gekauft_kauf")   # genau 1 Guthaben
    l1, l2 = check_lauf.neue_lauf_id(), check_lauf.neue_lauf_id()
    laeufe_vor = laeufe()
    t1 = asyncio.create_task(start(c, "kauf", l1))
    t2 = asyncio.create_task(start(c, "kauf", l2))
    await stabil()
    fertig = [t for t in (t1, t2) if t.done()]
    check("R8 genau ein Start abgewiesen (402), der andere laeuft", len(fertig) == 1 and
          fertig[0].result().status_code == 402 and code(fertig[0].result()) == "payment_required",
          str([(t.done() and t.result().status_code) for t in (t1, t2)]))
    check("R8 hoechstens eine Abbuchung (Guthaben 1 -> 0) und genau ein neuer Lauf",
          stand(uid)[0] == 0 and laeufe() - laeufe_vor == 1, f"{stand(uid)} neue_laeufe={laeufe() - laeufe_vor}")
    check("R8 Platz des abgewiesenen Starts freigegeben (nur der laufende belegt)",
          pc._global_active == 1 and pc._active_by_key and sum(pc._active_by_key.values()) == 1,
          f"g={pc._global_active} keys={dict(pc._active_by_key)}")
    TOR.set()
    await asyncio.gather(t1, t2)
    check("R8 Plaetze nach Ende frei", frei())
    await c.aclose()

    # ── R9 inzwischen ungueltiger Anspruch ───────────────────────────────────
    c, uid = await konto("keins")
    orig = check_gate.hat_bevorzugte_berechtigung
    check_gate.hat_bevorzugte_berechtigung = lambda user_id, typ: True   # Vorabpruefung sagt "bevorzugt"
    try:
        vorher = (stand(uid), laeufe(), versuche(uid))
        r = await start(c, "kauf")
    finally:
        check_gate.hat_bevorzugte_berechtigung = orig
    check("R9 ungueltiger Anspruch trotz Vorrang-Vorabpruefung: 402, keine Abbuchung, kein Lauf",
          r.status_code == 402 and stand(uid) == vorher[0] and laeufe() == vorher[1], f"{r.status_code}")
    check("R9 belegter Platz freigegeben", frei(), f"g={pc._global_active} o={pc._other_active}")
    await c.aclose()

    # ── R10 gemeinsame Regelkette (lesend) ───────────────────────────────────
    faelle = [
        ("plus+gekauft+alt", dict(plus_kaufchecks_verbleibend=1, plus_period_end="2099-01-01 00:00:00",
                                  kaufchecks_verbleibend=1, checks_verbleibend=1), "plus_kaufchecks_verbleibend", True),
        ("gekauft+alt", dict(kaufchecks_verbleibend=1, checks_verbleibend=1), "kaufchecks_verbleibend", True),
        ("nur alt", dict(checks_verbleibend=2), "checks_verbleibend", False),
        ("max", dict(abo_typ="max"), "unbegrenzt", True),
        ("plus abgelaufen + gekauft", dict(plus_kaufchecks_verbleibend=3, plus_period_end="2000-01-01 00:00:00",
                                           kaufchecks_verbleibend=1), "kaufchecks_verbleibend", True),
        ("nichts", dict(), None, False),
    ]
    for name, werte, quelle_erw, bev_erw in faelle:
        c, uid = await konto("keins", **werte)
        vorher = stand(uid)
        q_peek = check_gate.naechste_quelle(uid, "kauf")
        b_peek = check_gate.hat_bevorzugte_berechtigung(uid, "kauf")
        check(f"R10 {name}: Vorabpruefung liest nur", stand(uid) == vorher)
        if quelle_erw is None:
            try:
                check_gate.entnehme_kaufcheck(uid)
                q_real = "entnommen"
            except Exception:
                q_real = None
        else:
            q_real = check_gate.entnehme_kaufcheck(uid).quelle
        check(f"R10 {name}: Vorabquelle == tatsaechliche Quelle == {quelle_erw}",
              q_peek == q_real == quelle_erw, f"peek={q_peek} real={q_real}")
        check(f"R10 {name}: bevorzugt={bev_erw}", b_peek is bev_erw)
        await c.aclose()
    check("R10 Konto ohne Zeile / unbekannte Kennung: kein Vorrang",
          check_gate.hat_bevorzugte_berechtigung(10**9, "kauf") is False)
    check("R10 Vorrangpruefung ohne user_id (anonym) oder fremdes Feature: kein Vorrang",
          pc._bevorzugt("kaufcheck", None) is False and pc._bevorzugt("chat", 1) is False)

    # ── R6b Reserve skaliert mit der zur Laufzeit geltenden Gesamtgrenze ─────
    alt_gesamt = pc.PROVIDER_GLOBAL_MAX_CONCURRENT
    try:
        for gesamt, andere_max in ((1, 1), (3, 3), (4, 3), (8, 6), (32, 24)):
            pc.PROVIDER_GLOBAL_MAX_CONCURRENT = gesamt
            TOR.clear()
            res: list[str] = []
            ts = [asyncio.create_task(andere("chat", f"s{gesamt}-{i}", res)) for i in range(gesamt + 2)]
            await stabil()
            check(f"R6b Gesamt {gesamt}: genau {andere_max} andere laufen, Rest abgewiesen",
                  res.count("an") == andere_max and pc._other_active == andere_max,
                  f"an={res.count('an')} ab={res.count('ab')}")
            TOR.set()
            await asyncio.gather(*ts)
            check(f"R6b Gesamt {gesamt}: Plaetze frei", frei())
    finally:
        pc.PROVIDER_GLOBAL_MAX_CONCURRENT = alt_gesamt


asyncio.run(main_async())

# ── R6 Regel fuer abweichende Gesamtgrenzen (eigener Prozess je Wert) ─────────
for gesamt, erwartet in ((32, 8), (40, 8), (100, 8), (24, 6), (16, 4), (8, 2), (4, 1), (3, 0), (1, 0), (0, 0)):
    env = dict(os.environ, AUTO_KI_PROVIDER_GLOBAL_MAX_CONCURRENT=str(gesamt))
    out = subprocess.run([sys.executable, "-c", "from app.config import PROVIDER_CHECK_RESERVE as r; print(r)"],
                         cwd=_HIER, env=env, capture_output=True, text=True).stdout.strip().splitlines()
    wert = out[-1] if out else "?"
    check(f"R6 Gesamt {gesamt} -> Reserve {erwartet}, andere hoechstens {gesamt - erwartet}",
          wert == str(erwartet), f"ist={wert}")

print()
print("EXIT", ("FEHLER: " + ", ".join(FEHLER)) if FEHLER else "OK")
sys.exit(1 if FEHLER else 0)
