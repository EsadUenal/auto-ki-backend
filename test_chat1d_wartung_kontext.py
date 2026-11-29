"""CHAT-1d: strukturierte Wartung im Rueckfrage-Kontext, exakte Laengenrechnung, verbundene Ueberschriften.

Isoliert (Netzsperre + Temp-DB VOR den App-Imports). Echter Builder-/Router-Pfad bis zum endgueltigen
Modellkontext (Prompt-Stub). WICHTIG zur Beweiskraft:
  * Es gibt KEIN gespeichertes Original-ergebnis. Der Lexus-Fall ist aus dem echten Builder (build_insights ->
    build_laufleistungskontext -> build_kaufaktionen -> bericht) mit den echten Wortlauten aus
    test_n22_wartung_wiederkehrend.py (lex-sw-00de.pdf) REKONSTRUIERT.
  * Das vollstaendige Fehlen des Antriebsriemens im frueheren Live-Lauf ist damit NICHT reproduziert.
  * Fuellmaterial und Randfaelle sind SYNTH. Vollstaendigkeit des Kontexts ist keine Modelltreue.

Ausfuehren:  python test_chat1d_wartung_kontext.py
"""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import logging
import os
import re
import socket
import sys
import tempfile

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
_TMP = tempfile.mkdtemp(prefix="chat1d_")
os.environ["AUTO_KI_DB_PATH"] = os.path.join(_TMP, "t.db")
os.environ["AUTO_KI_CHROMA_PATH"] = os.path.join(_TMP, "chroma")
os.environ["AUTO_KI_ENV"] = "development"
BLOCKED: list[str] = []
_orig = socket.socket.connect


def _guard(self, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if host not in ("127.0.0.1", "::1", "localhost"):
        BLOCKED.append(str(host))
        raise OSError(f"NETZSPERRE {host}")
    return _orig(self, addr)


socket.socket.connect = _guard
sys.path.insert(0, ".")
logging.disable(logging.CRITICAL)
import app.database as db  # noqa: E402
db.ensure_tables()
import app.laufleistung as ll  # noqa: E402
_orig_alter = ll.fahrzeugalter
ll.fahrzeugalter = lambda bj, heute_jahr=None: _orig_alter(bj, heute_jahr=2026)
import app.llm as llm  # noqa: E402
import app.routers.analyse_frage as rf  # noqa: E402
from app.analyse_kontext import baue_analyse_kontext  # noqa: E402
from app.evidence import build_insights  # noqa: E402
from app.kaufaktionen import build_kaufaktionen, ergaenze_wartung_kurzbegruendungen  # noqa: E402
from app.kaufcheck_bericht import bericht  # noqa: E402
from app.laufleistung import build_laufleistungskontext  # noqa: E402
from app.models import EvidenceQuelle, KaufCheckRequest, TechnischeRecherche, WebFakt  # noqa: E402
from app.vehicle_identity import VehicleIdentity  # noqa: E402

FEHLER: list[str] = []
PASS = 0
MAX = llm.ANALYSE_KONTEXT_MAX
CUT = "Rest wegen Längenbegrenzung abgeschnitten"


def check(name, ok, detail=""):
    global PASS
    if ok:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FEHLER.append(name)
        print(f"  FAIL  {name}{(' — ' + detail) if detail else ''}")


print("\n[ISO]")
check("DB im Temp-Verzeichnis", os.environ["AUTO_KI_DB_PATH"].startswith(tempfile.gettempdir()))
try:
    socket.create_connection(("example.com", 80), timeout=1)
    sperre = False
except OSError as exc:
    sperre = "NETZSPERRE" in str(exc)
check("externe Verbindung wird blockiert", sperre)
BLOCKED.clear()
check("Kontextgrenze unverändert 8.000 Zeichen", MAX == 8000)

# ── Rekonstruktion Lexus (echter Builder, echte Wortlaute) ─────────────────────────────────────────
GELTUNG = " Geltungsbereich laut Quelle: Für normale Einsatzbedingungen."
ATF = "Automatikgetriebeöl Alle 60.000 km / 4 Jahre." + GELTUNG
DIFF = ("Hinterachsdifferenzialöl (außer ES 300h, NX 350h, NX 450h+, RX 300 2WD, RX 450h, RX 450hL, UX 200, UX 250h) "
        "Alle 30.000 km / 4 Jahre." + GELTUNG)
VENTIL = "Ventilspiel (Inspektion mit Messfühler, LC 500, RC F) Alle 90.000 km / 6 Jahre." + GELTUNG
RIEMEN = ("Nebenaggregat-Antriebsriemen (außer ES 300h, UX 250h, NX 350h, NX 450h+) Alle 105.000 km / 6 Jahre "
          "Danach alle 15.000 km / jährlich." + GELTUNG)
OEL_ZS = ("Lexus Care-Zwischenservice: alle 15.000 km oder einmal jährlich, je nachdem, was zuerst eintritt. Dieser "
          "Service beinhaltet einen Öl- und Filterwechsel sowie zusätzliche Inspektionen von Lenkung, Bremsen, "
          "Beleuchtung und Reifen")
OEL_FN = ("Motoröl und -filter: Bei Fahrzeugen mit Ölwechsel-Managementsystem: Motoröl- und -ölfilter wechseln (mit "
          "Fitness- und Sicherheitskontrollen), wenn die Ölwechsel-Hinweismeldung erscheint (zumindest alle 15.000 km / "
          "1 Jahr), falls für Ihr Land zutreffend.")
URL = "https://tools.lexus.ch/fileadmin/pdf_new/lex-sw-00de.pdf"
MARKT = "Die Quelle schränkt sich selbst ein (\"falls für Ihren Markt zutreffend\")."


def fakt(b, a, t):
    return WebFakt(kategorie="wartung", bauteil=b, aussage=" ".join(a.split()), confidence="mittel",
                   quellen=[EvidenceQuelle(typ="web", url=URL, titel="Lexus Garantie- und Serviceheft", qualitaet="Hersteller")],
                   taetigkeit=t, regionale_geltung="unresolved", herkunftsregion=MARKT)


FAKTEN = [fakt("Automatikgetriebeöl", ATF, "pruefen"), fakt("Hinterachsdifferenzialöl", DIFF, "ersetzen"),
          fakt("Ventilspiel", VENTIL, "pruefen"), fakt("Nebenaggregat-Antriebsriemen", RIEMEN, "pruefen"),
          fakt("Motoröl", OEL_ZS + " " + ll.WEITERE_STELLE_MARKER + " " + OEL_FN, "ersetzen")]
REQ = KaufCheckRequest(marke="Lexus", modell="RC F", baujahr=2017, kilometerstand=82000, motor="5.0 V8, Heckantrieb",
                       kraftstoff="Benzin", leistung_ps=477, getriebe="Automatik", ausstattung=[], vorbesitzer=2,
                       scheckheftgepflegt=True)
ins = build_insights(None, None, [], REQ, check_typ="kauf",
                     web_recherche=TechnischeRecherche(ausgeloest_durch="db_miss", fakten=FAKTEN), canonical_rueckrufe=[])
lk = build_laufleistungskontext(REQ, ins, heute_jahr=2026)
ka = build_kaufaktionen(REQ, None, None, ins, laufleistungskontext=lk)
ergaenze_wartung_kurzbegruendungen(ins, lk)
TEXT = bericht(REQ, VehicleIdentity.from_check_context(None, None, REQ), None, None, ins, ka, [], "kaufen_nach_besichtigung",
               type("PA", (), {"label": None})(), False, None, None, ["Inserat"])
EIN = json.loads(json.dumps(REQ.model_dump(), default=str))


def ergebnis(bericht_text, insights=True, hinweise=True):
    e = {"bericht": bericht_text, "research_status": "completed_medium"}
    if insights:
        e["insights"] = [i.model_dump() for i in ins]
    if hinweise:
        e["laufleistungskontext"] = lk.model_dump()
    return e


def ctx_von(e, eingabe=EIN, typ="kauf"):
    return baue_analyse_kontext(typ, json.dumps(e, default=str), json.dumps(eingabe, default=str), MAX)


def wartung_block(c):
    m = re.search(r"### WARTUNG JE BAUTEIL[^\n]*\n(.*?)(?=\n\n### |\Z)", c, re.S)
    return m.group(1) if m else ""


def zeile(c, bauteil):
    return next((z for z in wartung_block(c).splitlines() if z.startswith(bauteil + ":")), "")


check("Fixture: echter Bericht ist deutlich länger als die Grenze", len(TEXT) > 2 * MAX, str(len(TEXT)))
check("Fixture: echte Insights tragen die Kategorie web_wartung und die strukturierte Kurzform",
      {i.kategorie for i in ins} == {"web_wartung"} and all(i.kurzbegruendung for i in ins))

# ═══ 1. Lexus: kurzer und langer Bericht ═══════════════════════════════════════════════════════════════
print("\n[1] Rekonstruierter Lexus-Fall, alle fünf Wartungsbauteile")
KURZ = "## Kaufempfehlung\n\n**VORSICHT**\n\nKurzer SYNTH-Bericht."
ERWARTET = {
    "Automatikgetriebeöl": "Prüfung: alle 60.000 km oder 4 Jahre.",
    "Hinterachsdifferenzialöl": "Wechsel: alle 30.000 km oder 4 Jahre.",
    "Ventilspiel": "Prüfung: alle 90.000 km oder 6 Jahre.",
    "Nebenaggregat-Antriebsriemen": "Prüfung: Erstintervall 105.000 km oder 6 Jahre, danach 15.000 km / 1 Jahr.",
    "Motoröl": "Wechsel: alle 15.000 km oder 1 Jahr.",
}
for name, bericht_text in (("kurzer Bericht", KURZ), ("langer Bericht (echter Builder-Bericht)", TEXT)):
    c = ctx_von(ergebnis(bericht_text))
    check(f"{name}: Länge ≤ 8.000 und kein harter Schnitt", len(c) <= MAX and CUT not in c, str(len(c)))
    for bt, kurz in ERWARTET.items():
        z = zeile(c, bt)
        check(f"{name}: {bt}: Tätigkeit und Intervall '{kurz}' in der Wartungszeile", kurz in z, z[:120])
        # Motoröl: die Quelle nennt keinen Geltungsbereich "normale Einsatzbedingungen"; dort steht stattdessen die
        # ungeklärte bedingte Zusatzregel (eigener Test unten). Alle anderen Bauteile tragen beide Vorbehalte.
        check(f"{name}: {bt}: Marktvorbehalt (und, wo die Quelle sie nennt, Einsatzbedingungen) in DERSELBEN Zeile",
              "Geltung in Deutschland nicht bestätigt" in z and (bt == "Motoröl" or "normale Einsatzbedingungen" in z), z[:200])
    check(f"{name}: Automatikgetriebeöl und Antriebsriemen sind 'Prüfung', nicht 'Wechsel'",
          "Wechsel" not in zeile(c, "Automatikgetriebeöl").split("Vorbehalte")[0]
          and "Wechsel" not in zeile(c, "Nebenaggregat-Antriebsriemen").split("Vorbehalte")[0])
    check(f"{name}: Differenzialöl bleibt 'Wechsel' (Tätigkeit unverändert)", "Wechsel: alle 30.000 km" in zeile(c, "Hinterachsdifferenzialöl"))
    check(f"{name}: Motoröl: bedingte Zusatzregel bleibt bedingt und ungeklärt in derselben Zeile",
          "gilt nur unter einer Voraussetzung, die für dieses Fahrzeug ungeklärt ist" in zeile(c, "Motoröl"))
    check(f"{name}: Erstregel nie ohne Folgeregel", "Erstintervall 105.000" not in c or "danach 15.000 km / 1 Jahr" in zeile(c, "Nebenaggregat-Antriebsriemen"))
    check(f"{name}: kein erfundener Betrag", not re.search(r"\d+\s*[–-]\s*\d+\s*(€|Euro)", c))
    check(f"{name}: Router liefert denselben Kontext", rf._kontext_aus_check("kauf", json.dumps(ergebnis(bericht_text), default=str),
                                                                            json.dumps(EIN, default=str)) == c)
# endgültiger Modellkontext (Prompt-Stub)


class _C:
    finish_reason = None


class _K:
    def __init__(self, t): self.text = t; self.candidates = [_C()]


CAP: dict = {}


class _M:
    async def generate_content_stream(self, model, contents, config):
        CAP["system"] = config.system_instruction
        CAP["contents"] = contents

        async def g():
            yield _K("ok")
        return g()


class _A: models = _M()
class _Cl: aio = _A()


llm._get_client = lambda: _Cl()
llm._heute = lambda: dt.date(2026, 11, 28)
c_l = ctx_von(ergebnis(TEXT))
FRAGE = "Wie sieht es bei Automatikgetriebeöl und dem Nebenaggregat-Antriebsriemen aus?"
asyncio.run(_async := (lambda: None)() or asyncio.sleep(0))


async def lauf(c, frage):
    return [e async for e in llm.analyse_frage_stream(c, frage, [], "kauf")]


asyncio.run(lauf(c_l, FRAGE))
sp = CAP["system"]
check("Modellübergabe: der Wartungsblock steht unverändert im System-Prompt, die Frage ändert die Auswahl nicht",
      wartung_block(c_l) in sp and ctx_von(ergebnis(TEXT)) == c_l)
check("Modellübergabe: Antriebsriemen-Kurzform mit Marktvorbehalt im endgültigen Prompt",
      "Prüfung: Erstintervall 105.000 km oder 6 Jahre, danach 15.000 km / 1 Jahr." in sp and "Geltung in Deutschland nicht bestätigt" in zeile(sp, "Nebenaggregat-Antriebsriemen"))

# ═══ 2. ergänzender Pfad, Duplikate, getrennte Arbeiten, Widersprüche ═══════════════════════════════════
print("\n[2] Wartungshinweise als ergänzender Pfad, Duplikate und Widersprüche")
c_nur_h = ctx_von(ergebnis(KURZ, insights=False, hinweise=True))
check("nur strukturierte Wartungshinweise (ohne Insights): alle fünf Bauteile mit Kurzform",
      all(ERWARTET[b] in zeile(c_nur_h, b) for b in ERWARTET), wartung_block(c_nur_h)[:200])
c_beide = ctx_von(ergebnis(KURZ))
check("Insight und Hinweis desselben Punktes (gleiche evidence_id): EIN Eintrag je Bauteil",
      all(len([z for z in wartung_block(c_beide).splitlines() if z.startswith(b + ":")]) == 1 for b in ERWARTET))
e_div = ergebnis(KURZ, hinweise=False)
x1 = dict(e_div["insights"][4], id="web-x1", kurzbegruendung="Prüfung: alle 30.000 km. Vorbehalte: Marktbezug unbestätigt.")
x2 = dict(e_div["insights"][4], id="web-x2", kurzbegruendung="Wechsel: alle 15.000 km oder 1 Jahr. Vorbehalte: keine.")
e_div["insights"] = [x1, x2]
z_div = [z for z in wartung_block(ctx_von(e_div)).splitlines() if z.startswith("Motoröl:")]
check("unterschiedliche Arbeiten am selben Bauteil (Prüfung / Wechsel) bleiben getrennte Einträge",
      len(z_div) == 2 and any("Prüfung: alle 30.000 km" in z for z in z_div) and any("Wechsel: alle 15.000 km" in z for z in z_div))
e_dup = ergebnis(KURZ, hinweise=False)
e_dup["insights"] = [e_dup["insights"][0], dict(e_dup["insights"][0])]   # echtes Duplikat (wortgleich)
check("wortgleiche Duplikate werden zusammengeführt",
      len([z for z in wartung_block(ctx_von(e_dup)).splitlines() if z.startswith("Automatikgetriebeöl:")]) == 1)

# ═══ 3. Tätigkeit nie ergänzt, Nicht-Wartung nie als Wartung ═══════════════════════════════════════════
print("\n[3] keine erfundene Tätigkeit, keine Fremdkategorie")
base = {"kategorie": "web_wartung", "id": "w1", "titel": "Zahnriemen", "bauteil": "Zahnriemen", "confidence": "niedrig",
        "trust": "web", "beschreibung": "Zahnriemen alle 150.000 km"}
e_o = {"bericht": KURZ, "insights": [dict(base, taetigkeit="ersetzen")]}
check("Wechsel statt Prüfung (ohne Kurzform): Tätigkeit 'Wechsel' bleibt, Intervall aus der Beschreibung",
      "Zahnriemen: Wechsel: Zahnriemen alle 150.000 km" in ctx_von(e_o))
e_n = {"bericht": KURZ, "insights": [dict(base, id="w2", taetigkeit=None)]}
z_n = zeile(ctx_von(e_n), "Zahnriemen")
check("ohne Tätigkeitsangabe: 'nicht angegeben (unbekannt)', weder Prüfung noch Wechsel ergänzt",
      "Tätigkeit im Check nicht angegeben (unbekannt)" in z_n and "Prüfung:" not in z_n and "Wechsel:" not in z_n, z_n)
e_f = {"bericht": KURZ, "insights": [dict(base, kategorie="schwachstelle", id="s1", titel="Steuerkette", bauteil="Steuerkette",
                                           kurzbegruendung="Prüfung: alle 1.000 km. SYNTH-Fremdinsight.")]}
c_f = ctx_von(e_f)
check("Nicht-Wartungsinsight mit kurzbegruendung wird NICHT als Wartung ausgegeben",
      "WARTUNG JE BAUTEIL" not in c_f and "Prüfung: alle 1.000 km" not in wartung_block(c_f))
check("... und die kurzbegruendung eines Fremdinsights landet auch nicht anderswo im Kontext", "SYNTH-Fremdinsight" not in c_f)

# ═══ 4. Alte Checks ═══════════════════════════════════════════════════════════════════════════════
print("\n[4] alte Checks")
alt1 = {"bericht": "## Kaufempfehlung\n\nVORSICHT\n", "empfehlung": "VORSICHT"}
alt2 = {"bericht": "## A\nx", "insights": [{"kategorie": "wartung", "id": "a", "titel": "Ölwechsel", "beschreibung": "Alle 15.000 km.",
                                              "confidence": "mittel", "trust": "unverified_db"}]}
c1 = ctx_von(alt1, eingabe=None)
check("alter Check ohne Insights/Hinweise: Kontext ohne Fehler, kein Wartungsblock", "VORSICHT" in c1 and "WARTUNG JE BAUTEIL" not in c1)
c2 = ctx_von(alt2, eingabe=None)
z2 = zeile(c2, "Ölwechsel")
check("alter Wartungsinsight ohne kurzbegruendung/taetigkeit/Hinweise: Beschreibung bleibt, Tätigkeit unbekannt",
      "Alle 15.000 km." in z2 and "Tätigkeit im Check nicht angegeben (unbekannt)" in z2, z2)
check("alter Check: laufleistungskontext fehlt/ungültig bricht nichts",
      ctx_von({"bericht": "## A\nx", "laufleistungskontext": "kaputt", "insights": "kaputt"}, eingabe=None) != "")

# ═══ 5. Platzmangel, exakte Länge ═══════════════════════════════════════════════════════════════════
print("\n[5] Platzmangel, Überschriften, Gesamtlänge")
FILL = "Füllzeile ohne weitere Aussage zum Fahrzeug. " * 6
viele = []
for k in range(14):
    viele.append(dict(base, id=f"v{k}", titel=f"Bauteil{k}", bauteil=f"Bauteil{k}",
                      kurzbegruendung=f"Prüfung: Erstintervall {10 + k}0.000 km oder 6 Jahre, danach 15.000 km / 1 Jahr. "
                                      f"Vorbehalte: Marktbezug: Geltung in Deutschland nicht bestätigt; normale Einsatzbedingungen. " + "x" * 100))
e_viel = {"bericht": TEXT, "insights": viele}
c_v = ctx_von(e_viel)
wb = wartung_block(c_v)
eintr = [z for z in wb.splitlines() if z.strip()]
check("viele Wartungspunkte: nur GANZE Einträge (jede Zeile endet mit ihrer Herkunft, nichts abgeschnitten)",
      all(z.endswith(")") and "danach 15.000 km / 1 Jahr" in z and "Geltung in Deutschland nicht bestätigt" in z for z in eintr) and 0 < len(eintr) < 14, str(len(eintr)))
check("viele Wartungspunkte: ausgelassene Einträge sind namentlich benannt (nicht teilweise übernommen)",
      all(f"Wartung „Bauteil{k}“" in c_v for k in range(14) if f"Bauteil{k}:" not in wb) and "nicht teilweise übernommen" in c_v)
check("viele Wartungspunkte: Länge ≤ 8.000 und kein harter Schnitt", len(c_v) <= MAX and CUT not in c_v, str(len(c_v)))

# Sweep über Berichtsgrößen und Wartungsanzahl: nie über der Grenze, nie harter Schnitt
ok_laenge = True
worst = 0
for n_w in (0, 1, 5, 9, 14):
    for n_fill in (0, 1, 3, 6, 9, 14, 25):
        b = "**Kopf**\n\nDatenbasis: Test.\n\n" + "\n\n".join(
            f"## Abschnitt {i}\n\n" + "\n".join([FILL] * 10) for i in range(n_fill)) + "\n\n## Verkäuferfragen\n\n" + "\n".join(
            f"- **Frage {j}** Intervall {j}0.000 km, danach 15.000 km. Marktvorbehalt: nicht bestätigt." for j in range(12))
        c = ctx_von({"bericht": b, "insights": viele[:n_w]}, eingabe={"preis": 12000, "notiz": "x" * 400})
        worst = max(worst, len(c))
        if len(c) > MAX or CUT in c:
            ok_laenge = False
            print("     Überschreitung bei", n_w, n_fill, len(c))
check(f"Sweep (5 Wartungsmengen × 7 Berichtsgrößen): immer ≤ 8.000, nie harter Schnitt (Maximum {worst})", ok_laenge)

# Überschrift + Inhalt verbunden
risiken = "\n\n".join(f"### Eintrag {k}: Wartungsangabe\n\nIntervall alle {k}0.000 km, Marktvorbehalt: nicht bestätigt. SYNTH-Absatz {k}." for k in range(1, 9))
b_h = ("**Kopf**\n\n" + "\n\n".join(f"## Fuell {i}\n\n" + "\n".join([FILL] * 12) for i in range(5)) +
       "\n\n## Relevante Risiken und Hinweise\n\n" + risiken + "\n\n" + "\n".join([FILL] * 40))
c_h = ctx_von({"bericht": b_h, "insights": viele[:9]})
paare = [(f"### Eintrag {k}: Wartungsangabe", f"SYNTH-Absatz {k}.") for k in range(1, 9)]
inhalt_h = c_h.split("NICHT IM KONTEXT")[0]   # die Auslassungsliste nennt Ueberschriften ausgelassener Eintraege
check("Überschrift und zugehöriger Absatz stehen immer zusammen oder fehlen beide",
      all((h in inhalt_h) == (a in inhalt_h) for h, a in paare), str([(h[-24:], h in inhalt_h, a in inhalt_h) for h, a in paare]))
check("Fixture: mindestens ein Überschriftseintrag wurde übernommen (der Test ist nicht leer)", any(h in inhalt_h for h, _ in paare))
check("ein ausgelassener Überschriftseintrag steht namentlich in der Auslassungsliste",
      any((h not in inhalt_h) and (h in c_h) for h, _ in paare) or all(h in inhalt_h for h, _ in paare))
check("eigenständige Einträge bleiben getrennt (kein Überschriftsblock schluckt den nächsten)",
      sum(1 for h, _ in paare if h in inhalt_h) == sum(1 for _, a in paare if a in inhalt_h))

# ═══ 6. Zusammenführung: eine evidence_id ist ein BELEG, nicht zwingend eine Arbeit ═══════════════════
print("\n[6] gleiche evidence_id: nur echte Duplikate werden zusammengeführt")


def hw(bauteil, kurz, taet, eid="E1", herkunft="web_wartung"):
    return {"bauteil": bauteil, "status": "darueber", "intervall_text": "SYNTH", "hinweis": "SYNTH", "herkunft": herkunft,
            "evidence_id": eid, "intervall_kurz": kurz, "taetigkeit": taet}


def ins_(bauteil, kurz, eid="E1", taet="pruefen"):
    return {"kategorie": "web_wartung", "id": eid, "titel": bauteil, "bauteil": bauteil, "confidence": "mittel", "trust": "web",
            "taetigkeit": taet, "kurzbegruendung": kurz, "beschreibung": "SYNTH"}


def kontext6(insights, hinweise):
    e = {"bericht": KURZ, "insights": insights, "laufleistungskontext": {"wartungshinweise": hinweise}}
    return ctx_von(e, eingabe=None)


def eintraege_von(c, bauteil):
    return [z for z in wartung_block(c).splitlines() if z.startswith(bauteil + ":")]


# Fall 1: gleiche evidence_id, unterschiedliche Bauteile
c1 = kontext6([ins_("Getriebeöl", "Prüfung: alle 60.000 km.")],
              [hw("Getriebeöl", "Prüfung: alle 60.000 km.", "pruefen"), hw("Differenzialöl", "Wechsel: alle 30.000 km.", "ersetzen")])
check("Fall 1 (gleiche ID, andere Bauteile): beide Bauteile bleiben erhalten, jedes mit der eigenen Kurzform",
      len(eintraege_von(c1, "Getriebeöl")) == 1 and "Prüfung: alle 60.000 km." in eintraege_von(c1, "Getriebeöl")[0]
      and len(eintraege_von(c1, "Differenzialöl")) == 1 and "Wechsel: alle 30.000 km." in eintraege_von(c1, "Differenzialöl")[0],
      wartung_block(c1)[:300])
check("Fall 1: das Insight wird nicht mit der Kurzform eines FREMDEN Bauteils vermischt",
      all("30.000" not in z for z in eintraege_von(c1, "Getriebeöl")))
# Fall 2: gleiche ID, gleiches Bauteil, Prüfung versus Wechsel
c2 = kontext6([ins_("Getriebeöl", "Prüfung: alle 60.000 km.")],
              [hw("Getriebeöl", "Prüfung: alle 60.000 km.", "pruefen"), hw("Getriebeöl", "Wechsel: alle 120.000 km.", "ersetzen")])
z2 = eintraege_von(c2, "Getriebeöl")
check("Fall 2 (gleiche ID, gleiches Bauteil, Prüfung vs. Wechsel): beide Tätigkeiten bleiben getrennte Einträge",
      len(z2) == 2 and any("Prüfung: alle 60.000 km." in z for z in z2) and any("Wechsel: alle 120.000 km." in z for z in z2), str(z2))
# Fall 3: gleiche ID, Bauteil und Tätigkeit, aber widersprüchliche Intervalle bzw. Bedingungen
c3 = kontext6([ins_("Getriebeöl", "Prüfung: alle 60.000 km.")],
              [hw("Getriebeöl", "Prüfung: alle 60.000 km.", "pruefen"),
               hw("Getriebeöl", "Prüfung: alle 90.000 km. Vorbehalt: nur bei schwerem Einsatz.", "pruefen")])
z3 = eintraege_von(c3, "Getriebeöl")
check("Fall 3 (gleiche ID/Bauteil/Tätigkeit, widersprüchliche Intervalle/Bedingungen): beide Angaben bleiben sichtbar",
      len(z3) == 2 and any("alle 60.000 km." in z and "90.000" not in z for z in z3)
      and any("alle 90.000 km" in z and "nur bei schwerem Einsatz" in z for z in z3), str(z3))
# Fall 4: tatsächlich identisch (Insight und Hinweis)
c4 = kontext6([ins_("Getriebeöl", "Prüfung: alle 60.000 km.")], [hw("Getriebeöl", "Prüfung: alle 60.000 km.", "pruefen")])
check("Fall 4 (identisch aus Insight und Hinweis): genau EIN Eintrag", len(eintraege_von(c4, "Getriebeöl")) == 1, str(eintraege_von(c4, "Getriebeöl")))
check("Fall 4: Fallback-Text verdoppelt die Tätigkeit nicht ('Prüfung: Prüfung:')", "Prüfung: Prüfung" not in c4)
c4b = kontext6([], [hw("Getriebeöl", "Prüfung: alle 60.000 km.", "pruefen"), hw("Getriebeöl", "Prüfung: alle 60.000 km.", "pruefen")])
check("Fall 4b: zwei wortgleiche Hinweise ohne Insight werden zusammengeführt", len(eintraege_von(c4b, "Getriebeöl")) == 1)
# Erhalt bis zum Modellkontext
asyncio.run(lauf(c2, "Frage?"))
check("Modellübergabe Fall 2: beide Tätigkeiten stehen im endgültigen System-Prompt",
      "Prüfung: alle 60.000 km." in CAP["system"] and "Wechsel: alle 120.000 km." in CAP["system"])
asyncio.run(lauf(c1, "Frage?"))
check("Modellübergabe Fall 1: beide Bauteile stehen im endgültigen System-Prompt",
      "Differenzialöl: Wechsel: alle 30.000 km." in CAP["system"] and "Getriebeöl: Prüfung: alle 60.000 km." in CAP["system"])

check("keine externe Verbindung", not BLOCKED, str(BLOCKED[:3]))
print(f"\n{PASS} PASS / {len(FEHLER)} FAIL")
for f in FEHLER:
    print("  -", f)
sys.exit(1 if FEHLER else 0)
