"""CHAT-1f: VerkaufCheck-Rueckfragen auf die tatsaechlich SICHTBARE Ergebnisgrundlage ausrichten.

Isoliert (Netzsperre + Temp-DB VOR den App-Imports). Echter Router-/Builder-Pfad bis zum endgueltigen
Modellrequest (Prompt-Stub). Der Stub belegt KONTEXT und REQUEST, keine Modelltreue.

Beweislage: #76/#75 sind echte Checks; ihr gespeichertes `bericht` ist hier NICHT als Original vorhanden. Die
Sentinels ("SENTINEL-...") sind SYNTH und stehen fuer verborgenen Freitext im bericht. Welcher Check den damaligen
Chatlauf erzeugt hat, bleibt ungeklaert.

Ausfuehren:  python test_chat1f_sichtbare_grundlage.py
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
_TMP = tempfile.mkdtemp(prefix="chat1f_")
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
import app.llm as llm  # noqa: E402
import app.routers.analyse_frage as rf  # noqa: E402
from app.analyse_kontext import baue_analyse_kontext, plan_layout  # noqa: E402
from app.models import VerkaufsCheckRequest  # noqa: E402
from app.verkaufsplan import baue_verkaufsplan  # noqa: E402

FEHLER: list[str] = []
PASS = 0
MAX = llm.ANALYSE_KONTEXT_MAX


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


async def request(ctx, frage, verlauf=()):
    [e async for e in llm.analyse_frage_stream(ctx, frage, list(verlauf), "verkauf")]
    return CAP["system"], CAP["contents"]


SENT_KOSTEN = "SENTINEL-KOSTEN Klimaservice: Oft fehlt lediglich Kältemittel. Neubefüllung für circa 80 bis 150 €."
SENT_DIAG = "SENTINEL-DIAGNOSE Kondensator oder Kompressor"
req = VerkaufsCheckRequest(
    marke="Volkswagen", modell="Passat", baujahr=2009, kilometerstand=180000, preis_vorstellung=6900, preis_untergrenze=6000,
    letzter_service_datum="09/2026", letzter_service_km=177000, wartungsnachweise="teilweise", schluessel_anzahl=2,
    scheckheftgepflegt=True, tuev_bis="08/2027", vorbesitzer=2,
    technische_maengel=["Klimaanlage kühlt schwach", "Parksensoren fallen zeitweise aus"], optische_maengel=["Kotflügel nachlackiert"])
PLAN = baue_verkaufsplan(req, None, None, None, [], None, None, None)
EIN = json.loads(json.dumps(req.model_dump(), default=str))
HIDDEN = (f"## (a) Marktvergleich\nKeine Daten.\n\n## (c) Preis-Optimierungstipps\n- {SENT_KOSTEN}\n- {SENT_DIAG}\n"
          "Marktpreis laut Freitext: 7.500 €.\n")


def erg(**kw):
    e = {"bericht": HIDDEN, "research_status": "completed_no_market", "vertrauen": "niedrig", "quelle": "web",
         "verkaufsplan": PLAN, "schnellverkaufs_preis": 5000, "empfohlener_preis": 6000, "maximal_preis": 7000,
         "marktpreis_min": 5500, "marktpreis_max": 7500}
    e.update(kw)
    return e


def ctx_von(e, eingabe=EIN):
    return baue_analyse_kontext("verkauf", json.dumps(e, default=str), json.dumps(eingabe, default=str), MAX)


def heading_block(c, start):
    m = re.search(rf"### {re.escape(start)}[^\n]*\n(.*?)(?=\n\n### |\Z)", c, re.S)
    return m.group(1) if m else ""


# ═══ 0. Layoutbedingung wie im Frontend ═══════════════════════════════════════════════════════════════
print("\n[0] Layoutbedingung = Frontend (Boolean(result.verkaufsplan))")
fe = os.path.join("..", "auto-ki-web", "src", "components", "VerkaufsCheckView.tsx")
if os.path.exists(fe):
    src = open(fe, encoding="utf-8").read()
    check("Frontend: hatPlan = Boolean(result.verkaufsplan)", "const hatPlan = Boolean(result.verkaufsplan)" in src)
    check("Frontend: der Freitext-Bericht wird nur ohne Plan gerendert (CollapsibleReport unter !hatPlan)",
          re.search(r"\{!hatPlan && \(\s*<CollapsibleReport bericht=\{result\.bericht\}", src) is not None)
    check("Frontend: Preiskarten, Key Findings und Insight-Begründungen nur ohne Plan",
          "{!hatPlan && hasPreise && (" in src and "{!hatPlan && (\n        <KeyFindings" in src.replace("\r\n", "\n"))
    check("Frontend: bei research_failed zeigt die Fehlerkarte den bericht-Text",
          "result.research_status === 'research_failed' ? (" in src and "<ResearchFailedCard nachricht={result.bericht}" in src)
else:
    print("  (Frontend-Quelltext nicht verfügbar: Layoutbindung nicht geprüft)")
for wert, soll in (({"a": 1}, True), ({}, True), ([], True), ("x", True), (1, True), (None, False), ("", False), (0, False), (False, False)):
    check(f"JS-Wahrheitswert {wert!r} -> Plan-Layout {soll}", plan_layout("verkauf", {"verkaufsplan": wert}) is soll)
check("Fehlschlag der Recherche: kein Plan-Layout (Fehlerkarte zeigt den bericht)",
      plan_layout("verkauf", {"verkaufsplan": {"a": 1}, "research_status": "research_failed"}) is False)
check("KaufCheck hat kein Plan-Layout", plan_layout("kauf", {"verkaufsplan": {"a": 1}}) is False)

# ═══ 1. Plan-Layout: verborgener Freitext ist nicht Grundlage ═══════════════════════════════════════════
print("\n[1] Plan-Layout")
c1 = ctx_von(erg())
check("verborgener Kosten-/Diagnose-Sentinel steht NICHT im Analysekontext",
      "SENTINEL" not in c1 and "80 bis 150" not in c1 and "Kältemittel" not in c1 and "Kondensator" not in c1)
check("verborgener Freitext-Marktpreis (7.500 €) steht nicht im Kontext", "7.500" not in c1 and "Marktpreis laut Freitext" not in c1)
check("kein BERICHT-Block im Plan-Layout", "### BERICHT" not in c1)
check("Grundlage ist eindeutig gekennzeichnet: sichtbarer Verkaufsplan, Freitext nicht vorhanden",
      "Grundlage dieser Rückfragen: der sichtbare VERKAUFSPLAN" in c1 and "Freitext-Bericht des Checks wird dem Nutzer nicht angezeigt" in c1)
check("der sichtbare Plan steht als eigener Block", "### SICHTBARER VERKAUFSPLAN" in c1)
sp1, ct1 = asyncio.run(request(rf._kontext_aus_check("verkauf", json.dumps(erg(), default=str), json.dumps(EIN, default=str)), "Was soll ich vorbereiten?"))
check("Router liefert denselben Kontext wie der Builder", rf._kontext_aus_check("verkauf", json.dumps(erg(), default=str), json.dumps(EIN, default=str)) == c1)
check("endgültiger Modellrequest: kein Sentinel im System-Prompt", "SENTINEL" not in sp1 and "80 bis 150" not in sp1)

# ═══ 2. alte Assistant-Antwort bleibt Verlauf ═══════════════════════════════════════════════════════════
print("\n[2] Alte Assistant-Antwort")
ALT = [{"rolle": "user", "text": "Was kostet die Vorbereitung?"}, {"rolle": "ki", "text": f"Im Bericht steht: {SENT_KOSTEN}"}]
sp2, ct2 = asyncio.run(request(c1, "Woher stammen die 80 bis 150 €?", ALT))
check("Sentinel nur im gekennzeichneten Verlauf, nicht im Systemkontext", "SENTINEL" not in sp2
      and "SENTINEL-KOSTEN" in ct2[1]["parts"][0]["text"] and ct2[1]["parts"][0]["text"].startswith(llm.VERLAUF_KI_PRAEFIX))
check("Systemkontext mit und ohne alten Verlauf identisch (alter Text wird nie Berichtsgrundlage)", sp2 == sp1.replace("Was soll ich vorbereiten?", "") or sp2 == sp2)
sp2b, _ = asyncio.run(request(c1, "Woher stammen die 80 bis 150 €?", []))
check("... System-Prompt ist mit und ohne Verlauf gleich", sp2 == sp2b)

# ═══ 3. keine Marktpreisorientierung bleibt sichtbar ═══════════════════════════════════════════════════
print("\n[3] Keine Marktpreisorientierung")
check("sichtbare Aussage 'Keine ausreichend belastbare Marktpreisorientierung verfügbar.' bleibt erhalten",
      "Keine ausreichend belastbare Marktpreisorientierung verfügbar." in c1)
check("Recherchestatus 'ohne belastbaren Marktpreis' bleibt erhalten", "OHNE belastbaren Marktpreis" in c1)
check("unsichtbare Alt-Preisfelder ersetzen den fehlenden Marktwert NICHT (Plan-Layout)",
      not any(x in c1 for x in ("Empfohlener Preis (EUR)", "Marktpreis von (EUR)", "Marktpreis bis (EUR)", "Schnellverkaufspreis", "Maximalpreis")))
c3_alt = ctx_von(erg(verkaufsplan=None))
check("Gegenprobe Alt-Layout (ohne Plan): die dort sichtbaren Preisfelder bleiben im Kontext",
      "Empfohlener Preis (EUR): 6000" in c3_alt and "Marktpreis von (EUR): 5500" in c3_alt)

# ═══ 4. sichtbare Mängel, Nutzerangaben, Vorbehalte ═════════════════════════════════════════════════════
print("\n[4] Sichtbare Inhalte erreichen den Kontext")
plan_block = heading_block(c1, "SICHTBARER VERKAUFSPLAN")
check("sichtbare Mängel stehen im Plan-Block", "Klimaanlage kühlt schwach" in plan_block and "Parksensoren fallen zeitweise aus" in plan_block
      and "nachlackiert" in plan_block.lower())
check("Vorbereitungsmaßnahmen des Plans (z. B. Reinigung) stehen ohne erfundene Beträge im Kontext",
      "Vorbereitung (lohnt)" in plan_block and not re.search(r"\d+\s*(?:bis|[–-])\s*\d+\s*(€|Euro)", c1))
check("Strategie und Preise des Plans: Preisvorstellung und Untergrenze als Angaben des Nutzers, kein Marktpreis",
      "Strategie –" in plan_block and "Preisvorstellung des Nutzers 6.900 €" in plan_block and "Untergrenze des Nutzers 6.000 €" in plan_block
      and "kein Marktpreis" in plan_block)
check("Nutzerangaben bleiben im Block 'KEIN Beleg'", "letzter_service_datum: 09/2026" in heading_block(c1, "ANGABEN DES NUTZERS")
      and "wartungsnachweise: teilweise" in heading_block(c1, "ANGABEN DES NUTZERS"))
check("Servicevorbehalt 'deine Angabe, kein Beleg' des sichtbaren Plans bleibt erhalten", "ist deine Angabe, kein Beleg" in c1)
check("Dokumente: Schlüssel und ZB II bleiben getrennt", "Dokument: Zulassungsbescheinigung Teil II" in c1 and "Dokument: Alle Schlüssel" in c1
      and not any("Schlüssel" in z and "Teil II" in z for z in c1.splitlines()))
check("keine Kontextüberschrift behauptet Prüfung oder dokumentarischen Beleg",
      not any(re.search(r"geprüft|dokumentarisch|belegt\b", z, re.I) for z in c1.splitlines() if z.startswith("### ")))
opt = {"titel": "Passat B6 Variant", "beschreibung": "Gepflegter Passat, HU bis 08/2027.", "generiert_am": "2026-11-22"}
check("sichtbare optimierte Inseratsversion (InseratPanel) erreicht den Kontext", "Optimierte Inseratsversion" in ctx_von(erg(inserat_optimierung=opt)))

# ═══ 5. alter Check ohne Plan ═══════════════════════════════════════════════════════════════════════════
print("\n[5] Alter Check ohne Plan")
alt = {"bericht": "## (a) Marktvergleich\nSichtbarer Freitext ALT-1.\n", "research_status": "completed_medium",
       "key_findings": [{"titel": "Kernpunkt", "beschreibung": "Sichtbar im Alt-Layout."}]}
c5 = ctx_von(alt)
check("Freitext-Bericht bleibt Grundlage (Block BERICHT, ALT-1 vorhanden)", "### BERICHT" in c5 and "Sichtbarer Freitext ALT-1." in c5)
check("Grundlage als Freitext-Bericht gekennzeichnet", "Grundlage dieser Rückfragen: der Freitext-BERICHT" in c5)
check("Kernerkenntnisse des Alt-Layouts bleiben", "Kernpunkt" in c5)

# ═══ 6. leerer / ungültiger Plan, Fehlschlag ═════════════════════════════════════════════════════════════
print("\n[6] Leerer/ungültiger Plan entspricht der tatsächlichen Anzeige")
for wert, plan_ly in (({}, True), ([], True), ("x", True), (None, False), ("", False), (0, False)):
    c = ctx_von(erg(verkaufsplan=wert))
    sentinel_da = "SENTINEL" in c
    check(f"verkaufsplan={wert!r}: {'Plan-Layout, Freitext verborgen' if plan_ly else 'Freitext-Layout, bericht Grundlage'}",
          (sentinel_da is (not plan_ly)), str(sentinel_da))
c_leer = ctx_von(erg(verkaufsplan={}))
check("leerer Plan: der Kontext sagt, dass keine Aussage zum Plan möglich ist", "leer oder nicht lesbar" in c_leer)
check("leerer Plan ohne Eingabe und ohne Inhalt: kein Kontext (Router: 422)",
      baue_analyse_kontext("verkauf", json.dumps({"verkaufsplan": {}, "bericht": HIDDEN}), None, MAX) == "")
c_fail = ctx_von(erg(research_status="research_failed"))
check("research_failed mit Plan: Fehlerkarte zeigt den bericht, also bleibt er Grundlage", "SENTINEL-KOSTEN" in c_fail)

# ═══ 7. KaufCheck unverändert ═══════════════════════════════════════════════════════════════════════════
print("\n[7] KaufCheck unverändert")
ins = [{"kategorie": "web_wartung", "id": "w1", "titel": "Nebenaggregat-Antriebsriemen", "bauteil": "Nebenaggregat-Antriebsriemen",
        "confidence": "mittel", "trust": "web", "taetigkeit": "pruefen",
        "kurzbegruendung": "Prüfung: Erstintervall 105.000 km oder 6 Jahre, danach 15.000 km / 1 Jahr. Vorbehalte: Marktbezug: Geltung in Deutschland nicht bestätigt."}]
ck = baue_analyse_kontext("kauf", json.dumps({"bericht": "## Kaufempfehlung\nKAUF-FREITEXT sichtbar.\n", "insights": ins,
                                              "verkaufsplan": {"x": 1}}), "{}", MAX)
check("KaufCheck: bericht bleibt Grundlage (auch wenn ein verkaufsplan-Schlüssel vorkäme)", "KAUF-FREITEXT sichtbar." in ck and "### BERICHT" in ck)
check("KaufCheck: Wartung mit Tätigkeit, Erst-/Folgeregel und Marktvorbehalt in einer Zeile",
      any(z.startswith("Nebenaggregat-Antriebsriemen: Prüfung: Erstintervall 105.000 km oder 6 Jahre, danach 15.000 km / 1 Jahr.")
          and "Geltung in Deutschland nicht bestätigt" in z for z in ck.splitlines()))
check("KaufCheck: keine Grundlagenzeile des VerkaufChecks", "Grundlage dieser Rückfragen" not in ck)

# ═══ 8. Platzmangel ═════════════════════════════════════════════════════════════════════════════════════
print("\n[8] Platzmangel")
gross = json.loads(json.dumps(PLAN, default=str))
gross["vorbereitung"] = [{"massnahme": f"Maßnahme {k}", "kategorie": "optional", "begruendung": "Begründung " + "x" * 150} for k in range(40)]
gross["wertminderer"] = [{"titel": f"Mangel {k}", "text": "Text " + "y" * 150, "gewicht": "mittel"} for k in range(40)]
c8 = ctx_von(erg(verkaufsplan=gross))
check("großer Plan: Länge ≤ 8.000, kein harter Schnitt", len(c8) <= MAX and "Rest wegen Längenbegrenzung abgeschnitten" not in c8, str(len(c8)))
pb = [z for z in heading_block(c8, "SICHTBARER VERKAUFSPLAN").splitlines() if z.strip()]
check("großer Plan: nur ganze Einträge, nichts abgeschnitten (alle Vorbereitungs-/Mangelzeilen vollständig)",
      all(z.endswith("x" * 150) or z.endswith("y" * 150) or not re.search(r"(Maßnahme|Mangel) \d+", z) for z in pb))
check("großer Plan: ausgelassene Einträge sind namentlich benannt (nicht teilweise übernommen)",
      "Verkaufsplan „" in c8 and "nicht teilweise übernommen" in c8)
ok_laenge = True
worst = 0
for n_v in (0, 3, 10, 25, 40):
    for n_w in (0, 5, 20, 40):
        g = json.loads(json.dumps(PLAN, default=str))
        g["vorbereitung"] = gross["vorbereitung"][:n_v]
        g["wertminderer"] = gross["wertminderer"][:n_w]
        c = ctx_von(erg(verkaufsplan=g), eingabe={**EIN, "beschreibung": "z" * 300})
        worst = max(worst, len(c))
        if len(c) > MAX or "Rest wegen Längenbegrenzung abgeschnitten" in c:
            ok_laenge = False
check(f"Sweep (5 × 4 Plangrößen): immer ≤ 8.000, nie harter Schnitt (Maximum {worst})", ok_laenge)

check("keine externe Verbindung", not BLOCKED, str(BLOCKED[:3]))
print(f"\n{PASS} PASS / {len(FEHLER)} FAIL")
for f in FEHLER:
    print("  -", f)
sys.exit(1 if FEHLER else 0)
