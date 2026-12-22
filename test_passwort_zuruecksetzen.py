"""
Test: Passwort zurücksetzen (R-05, Releaseblocker).

Ohne Netz, ohne Mailversand (Mail-Funktion abgefangen), Temp-DB über scripts/test_isolated.py.
  P1  unbekannte Adresse: gleiche Antwort, kein Token, keine Mail
  P2  bekannte Adresse (auch mit Leerzeichen/Großbuchstaben): gleiche Antwort, genau ein offener Token,
      in der DB nur der Hash, Token nie in der Antwort
  P3  gelöschtes Konto: gleiche Antwort, kein Token
  P4  gültiger Link: neues Passwort gilt, altes nicht mehr, alte Sitzung ungültig, Cookie gelöscht
  P5  Link zweimal verwenden -> abgewiesen
  P6  abgelaufener Link -> abgewiesen, gleiche Meldung wie unbekannt (kein Orakel)
  P7  neuer Antrag entwertet den älteren Link
  P8  zu kurzes neues Passwort -> 422, Link bleibt einlösbar
  P9  Stundenlimit je Konto: weitere Anträge ohne Mail, gleiche Antwort
  P10 Mail: Link mit Fragment #token=, Gültigkeit in Minuten, Hinweis auf Abmeldung, kein Bestätigungstext
  P11 Logs ohne Adresse und Token; Rate-Limits an beiden Endpunkten
Ausführen:  python scripts/test_isolated.py test_passwort_zuruecksetzen.py
"""
import logging
import os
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
import app.database as db  # noqa: E402
import app.mailer as mailer  # noqa: E402
import app.routers.user_auth as auth  # noqa: E402

auth.limiter.enabled = False
MAILS: list[tuple[str, str]] = []
auth._reset_mail_im_hintergrund = lambda email, token, user_id: MAILS.append((email, token))


class _Sammler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.zeilen: list[str] = []

    def emit(self, record):
        self.zeilen.append(record.getMessage())


LOG = _Sammler()
logging.getLogger().addHandler(LOG)
logging.getLogger().setLevel(logging.INFO)

H = {"Authorization": f"Bearer {API_KEY}"}
c = TestClient(app, raise_server_exceptions=False)
VERGESSEN, SETZEN, LOGIN = "/api/v1/auth/passwort-vergessen", "/api/v1/auth/passwort-zuruecksetzen", "/api/v1/auth/login"


def konto(email, passwort="altesPasswort1", geloescht=False):
    with db.get_conn() as conn:
        uid = conn.execute("INSERT INTO users (email, password_hash, abo_typ, email_verified, deleted_at) VALUES (?,?,?,1,?)",
                           (email, auth._hash_pw(passwort), "none", "2026-01-01 00:00:00" if geloescht else None)).lastrowid
        conn.commit()
    return uid


def offene_token(uid):
    with db.get_conn() as conn:
        return conn.execute("SELECT token_hash FROM passwort_reset WHERE user_id=? AND eingeloest_at IS NULL",
                            (uid,)).fetchall()


uid = konto("reset@test.de")
konto("geloescht@test.de", geloescht=True)

r1 = c.post(VERGESSEN, json={"email": "niemand@test.de"}, headers=H)
check("P1 unbekannte Adresse: 200, Standardtext, keine Mail",
      r1.status_code == 200 and r1.json().get("nachricht") == auth.PASSWORT_RESET_ANTWORT and not MAILS)

r2 = c.post(VERGESSEN, json={"email": "  RESET@Test.de "}, headers=H)
tokens = offene_token(uid)
check("P2 bekannte Adresse: gleiche Antwort wie P1, genau eine Mail und ein offener Token",
      r2.status_code == 200 and r2.json() == r1.json() and len(MAILS) == 1 and len(tokens) == 1)
token = MAILS[-1][1]
check("P2 DB speichert nur den Hash, Antwort enthält keinen Token",
      tokens[0]["token_hash"] == auth._token_hash(token) and token not in r2.text and tokens[0]["token_hash"] != token)

r3 = c.post(VERGESSEN, json={"email": "geloescht@test.de"}, headers=H)
check("P3 gelöschtes Konto: gleiche Antwort, keine Mail", r3.json() == r1.json() and len(MAILS) == 1)

r = c.post(SETZEN, json={"token": token, "neues_passwort": "kurz"}, headers=H)
check("P8 zu kurzes Passwort -> 422, Link bleibt einlösbar", r.status_code == 422 and len(offene_token(uid)) == 1)

alt = TestClient(app, raise_server_exceptions=False)
check("Vorbedingung: Anmeldung mit altem Passwort", alt.post(LOGIN, json={"email": "reset@test.de", "password": "altesPasswort1"},
                                                          headers=H).status_code == 200)
check("Vorbedingung: alte Sitzung gültig", alt.get("/api/v1/auth/me", headers=H).status_code == 200)
r = c.post(SETZEN, json={"token": token, "neues_passwort": "neuesPasswort2"}, headers=H)
check("P4 gültiger Link -> 200, Cookie gelöscht", r.status_code == 200 and r.json() == {"ok": True}
      and "auth_token=" in r.headers.get("set-cookie", "") and ("Max-Age=0" in r.headers.get("set-cookie", "")
                                                               or "expires=" in r.headers.get("set-cookie", "").lower()))
check("P4 alte Sitzung danach ungültig", alt.get("/api/v1/auth/me", headers=H).status_code == 401)
check("P4 altes Passwort abgewiesen, neues angenommen",
      c.post(LOGIN, json={"email": "reset@test.de", "password": "altesPasswort1"}, headers=H).status_code == 401
      and TestClient(app).post(LOGIN, json={"email": "reset@test.de", "password": "neuesPasswort2"}, headers=H).status_code == 200)

r5 = c.post(SETZEN, json={"token": token, "neues_passwort": "nochEinsNeu3"}, headers=H)
r_unbekannt = c.post(SETZEN, json={"token": "ausgedacht-" + "x" * 30, "neues_passwort": "nochEinsNeu3"}, headers=H)
check("P5 zweite Verwendung abgewiesen, gleiche Meldung wie unbekannter Link",
      r5.status_code == 400 and r5.json() == r_unbekannt.json() and r_unbekannt.status_code == 400)

MAILS.clear()
c.post(VERGESSEN, json={"email": "reset@test.de"}, headers=H)
t_alt = MAILS[-1][1]
c.post(VERGESSEN, json={"email": "reset@test.de"}, headers=H)
t_neu = MAILS[-1][1]
r = c.post(SETZEN, json={"token": t_alt, "neues_passwort": "nochEinsNeu3"}, headers=H)
check("P7 neuer Antrag entwertet den älteren Link", r.status_code == 400 and len(offene_token(uid)) == 1)

with db.get_conn() as conn:
    conn.execute("UPDATE passwort_reset SET laeuft_ab_at='2000-01-01 00:00:00' WHERE token_hash=?", (auth._token_hash(t_neu),))
    conn.commit()
r6 = c.post(SETZEN, json={"token": t_neu, "neues_passwort": "nochEinsNeu3"}, headers=H)
check("P6 abgelaufener Link abgewiesen, gleiche Meldung", r6.status_code == 400 and r6.json() == r_unbekannt.json())

uid2 = konto("limit@test.de")
MAILS.clear()
antworten = [c.post(VERGESSEN, json={"email": "limit@test.de"}, headers=H).json() for _ in range(5)]
check("P9 Stundenlimit: höchstens 3 Mails, Antwort immer gleich",
      len(MAILS) == auth.PASSWORT_RESET_MAX_PRO_STUNDE == 3 and all(a == r1.json() for a in antworten))

text = mailer._passwort_reset_text("TOKEN123")
html_inhalt = mailer._passwort_reset_html("TOKEN123")
check("P10 Mailtext: Link mit Fragment, Minuten, Abmeldehinweis",
      "/passwort-zuruecksetzen#token=TOKEN123" in text and f"{mailer.config.PASSWORT_RESET_GUELTIG_MINUTEN} Minuten" in text
      and "allen Geräten abgemeldet" in text)
check("P10 HTML: Reset-Link und -Texte, nichts von der Bestätigungsmail übrig",
      "/passwort-zuruecksetzen#token=TOKEN123" in html_inhalt and "email-bestaetigen" not in html_inhalt
      and "bestätige" not in html_inhalt and "Neues Passwort festlegen" in html_inhalt
      and "Minuten gültig" in html_inhalt and "registriert" not in html_inhalt)

# P12 Nebenläufigkeit: gleichzeitige Anträge überschreiten das Stundenlimit nicht,
#     gleichzeitiges Einlösen desselben Links gelingt genau einmal.
from concurrent.futures import ThreadPoolExecutor  # noqa: E402
uid3 = konto("parallel@test.de")
with ThreadPoolExecutor(max_workers=10) as pool:
    erg = list(pool.map(lambda _: auth.erzeuge_reset_token(uid3), range(10)))
with db.get_conn() as conn:
    anzahl3 = conn.execute("SELECT COUNT(*) FROM passwort_reset WHERE user_id=?", (uid3,)).fetchone()[0]
check("P12 10 gleichzeitige Anträge: höchstens 3 Token erzeugt, genau 1 offen",
      sum(1 for t in erg if t) == anzahl3 == 3 and len(offene_token(uid3)) == 1, f"erzeugt={sum(1 for t in erg if t)} db={anzahl3}")
uid4 = konto("einloesen@test.de")
t4 = auth.erzeuge_reset_token(uid4)
with ThreadPoolExecutor(max_workers=6) as pool:
    codes = list(pool.map(lambda i: TestClient(app, raise_server_exceptions=False).post(
        SETZEN, json={"token": t4, "neues_passwort": f"parallelPw{i}xx"}, headers=H).status_code, range(6)))
check("P12 6 gleichzeitige Einlösungen desselben Links: genau eine erfolgreich", sorted(codes) == [200, 400, 400, 400, 400, 400],
      str(codes))

# P13 Mailer-Fehler: nie eine Ausnahme nach außen, Rückgabe False, Log ohne Adresse/Token
_alt_aktiv, _alt_senden = mailer.config.MAIL_AKTIV, mailer._sende_ueber_brevo
mailer.config.MAIL_AKTIV = False
r_aus = mailer.sende_passwort_reset_mail("geheim@test.de", "TOKENABC", user_id=7)
mailer.config.MAIL_AKTIV = True
mailer._sende_ueber_brevo = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("brevo 500 geheim@test.de"))
r_fehler = mailer.sende_passwort_reset_mail("geheim@test.de", "TOKENABC", user_id=7)
mailer.config.MAIL_AKTIV, mailer._sende_ueber_brevo = _alt_aktiv, _alt_senden
mail_log = "\n".join(z for z in LOG.zeilen if "Passwort-Reset-Mail" in z)
check("P13 Mailer ohne Konfiguration und bei Anbieterfehler: False, keine Ausnahme, Log ohne Adresse/Token",
      r_aus is False and r_fehler is False and "geheim@test.de" not in mail_log and "TOKENABC" not in mail_log
      and "RuntimeError" in mail_log and "kein Mailversand konfiguriert" in mail_log)

alles = "\n".join(LOG.zeilen)
check("P11 Logs ohne Adresse und Token",
      "reset@test.de" not in alles and "limit@test.de" not in alles and token not in alles and t_neu not in alles)
quelle = open("app/routers/user_auth.py", encoding="utf-8").read()
check("P11 Rate-Limits an beiden Endpunkten",
      '@router.post("/passwort-vergessen")\n@limiter.limit("5/minute")' in quelle
      and '@router.post("/passwort-zuruecksetzen")\n@limiter.limit("10/minute")' in quelle)

print()
print(f"{len(FEHLER)} FEHLER" if FEHLER else "ALLE TESTS OK")
sys.exit(1 if FEHLER else 0)
