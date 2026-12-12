"""
Offene Befunde der KaufCheck-Live-Runde vom 11.12.2026 (ein Paket).

  KCR-06 Duster   "1.5 dCi 115 PS" erschien als durch 3 Webquellen bestätigt, 115 PS zugleich unbestätigt.
  KCR-06 Golf     Identitätsphase verwarf "VW Golf"-Quellen als fremde Marke (Log: titel_fremde_marke=5,
                  marke_fehlt=6) -> keine Web-Bestätigung sichtbar.
  KCR-11 Octavia  Wasserpumpen-Hinweis "insbesondere bei den 1.2 TSI und 1.4 TSI Motoren" im 2.0-TDI-Check.
  KCR-05 Astra    "Kostenhinweis: ca. 300 €" an der Wasserpumpe, Betrag gehört zum Thermostatgehäuse.
  KCR-12 Passat   Hauptkarte "Ob die Arbeit gemacht wurde, ist unbekannt" trotz Inseratangabe 178.000 km;
                  konkrete Wartungs-/Schadensdetails (Ölservice, Öl-/Filterwechsel, Inspektion, Stoßfänger
                  2024 mit Rechnung, Wartungsrechnungen ab 2022) wurden zu allgemeinen Fragen.

Quellentexte mit "SYNTHETISCH" sind erfunden (die Originalquellen der Live-Läufe sind nicht gespeichert, nur
ihre Domains im Log); sie beweisen nur die Regel, keine Fahrzeugfakten. Inserattexte: wörtlich aus dem Auftrag
der Runde (Golf, Astra, Octavia, Duster); Passat-Inserat teilweise rekonstruiert (Volltext nicht dokumentiert).

    python scripts/test_isolated.py test_kcr_live_befunde_1112.py
"""
import asyncio
import datetime as dt
import json
import os
import re
import socket
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if (detail and not ok) else ""))
    if not ok:
        FAILS.append(name)


# ── 0) Isolation, VOR jedem App-Import ───────────────────────────────────────
print("== 0: Isolation ==")
try:
    socket.create_connection(("93.184.216.34", 443), timeout=2)
    _netz = False
except Exception:
    _netz = True
check("0.1 externes Netz gesperrt", _netz)
check("0.2 temporäre DB gesetzt", "enfal_offline_" in os.environ.get("AUTO_KI_DB_PATH", ""))
check("0.3 keine Provider-Keys", not os.environ.get("GEMINI_API_KEY") and not os.environ.get("TAVILY_API_KEY"))
if FAILS:
    sys.exit(1)

from app import kaufcheck as kc  # noqa: E402
from app.models import KaufCheckRequest, KaufCheckResponse  # noqa: E402
from app.technical_research import (  # noqa: E402
    FixtureTechnicalResearchProvider, recherchiere_technisch, _ziel, werte_identitaet_aus, ausgerichtet,
)


def t(url, titel, inhalt):
    return {"url": url, "title": titel, "content": inhalt}


async def _lauf(req, fixture=None, heute=dt.date(2026, 12, 11)):
    orig = (kc.call_gemini_json, kc.recherchiere_technisch, kc.tavily_search_with_fallback,
            kc.marktpreis_recherche_moeglich, kc.vertiefe_marktrecherche, kc._heute)
    prov = FixtureTechnicalResearchProvider(fixture or {})

    async def gemini(system, user):
        return {"risiko_evidence_ids": []}

    async def verboten(*a, **k):
        raise AssertionError("Marktprovider darf nicht laufen")

    async def technik(r, br, info, brg, mm, provider=None):
        return await recherchiere_technisch(r, br, info, brg, mm, provider=prov)

    kc.call_gemini_json, kc.recherchiere_technisch = gemini, technik
    kc.tavily_search_with_fallback, kc.vertiefe_marktrecherche = verboten, verboten
    kc.marktpreis_recherche_moeglich = lambda *a: False
    kc._heute = lambda: heute
    try:
        return KaufCheckResponse(**await kc.run_kaufcheck(req))
    finally:
        (kc.call_gemini_json, kc.recherchiere_technisch, kc.tavily_search_with_fallback,
         kc.marktpreis_recherche_moeglich, kc.vertiefe_marktrecherche, kc._heute) = orig


def lauf(req, fixture=None):
    return asyncio.run(_lauf(req, fixture))


def aktionen(res, bereich: str) -> list:
    b = getattr(res.kaufaktionen, bereich)
    return list(b.fahrzeugspezifisch) + list(b.basis)


def alle_texte(res) -> str:
    return json.dumps(res.model_dump(), ensure_ascii=False, default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o))


def sichtbar(res) -> dict[str, str]:
    """Die regulären Ausgabepfade: Risiken/Insights, vier Prüfbereiche, Key Findings, Bericht, Laufleistung."""
    ka = res.kaufaktionen.model_dump() if res.kaufaktionen else {}
    return {
        "Risiken": json.dumps([i.model_dump() for i in res.insights], ensure_ascii=False, default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o)),
        "Key Findings": json.dumps([f.model_dump() for f in res.key_findings], ensure_ascii=False, default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o)),
        "Besichtigung": json.dumps(ka.get("besichtigung"), ensure_ascii=False, default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o)),
        "Probefahrt": json.dumps(ka.get("probefahrt"), ensure_ascii=False, default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o)),
        "Verkäuferfragen": json.dumps(ka.get("verkaeuferfragen"), ensure_ascii=False, default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o)),
        "Unterlagen": json.dumps(ka.get("dokumente"), ensure_ascii=False, default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o)),
        "Bericht": res.bericht or "",
    }


# ══ A) KCR-06 Duster: Teilbestätigung ohne Leistung ═════════════════════════
print("\n== A: KCR-06 Duster — Leistungsangabe braucht den Leistungskonsens ==")
DUSTER_MOTOR = "1.5 dCi 115 PS, Frontantrieb"
# SYNTHETISCH, nach den im Log genannten Domains (auto-data.net, autozeitung.de, auto-motor-und-sport.de):
# der Name "Blue dCi 115" steht neben einer abweichenden Leistung; die Leistung selbst ist widersprüchlich.
DUSTER_TEIL = [
    t("https://www.auto-data.net/de/dacia-duster-ii-1.5-dci-116hp-34930",
      "Dacia Duster II 1.5 Blue dCi (116 PS) | Technische Daten",
      "Dacia Duster II 1.5 dCi 115 Diesel mit 116 PS und Frontantrieb. Der Dacia Duster 1.5 dCi 115 hat 85 kW."),
    t("https://www.autozeitung.de/dacia-duster-dauertest-202747.html",
      "Dacia Duster im Dauertest",
      "Der Dacia Duster mit dem 1.5 dCi 115 Diesel im Dauertest. Der Dacia Duster ist ein Diesel."),
    t("https://www.auto-motor-und-sport.de/suv/gebrauchtwagen/gebrauchtwagencheck-dacia-duster-2",
      "Gebrauchtwagencheck Dacia Duster 2",
      "Der Dacia Duster 2 mit 1.5 dCi 115 Diesel ist sparsam. Der Dacia Duster fährt mit Diesel."),
]
# SYNTHETISCH Gegenprobe "gültiger Treffer": drei starke Quellen nennen genau 115 PS als Leistung.
DUSTER_VOLL = [
    t(f"https://{d}/dacia-duster-1-5-dci", "Dacia Duster 1.5 dCi im Test",
      "Der Dacia Duster 1.5 dCi 115 PS Diesel: der Dacia Duster 1.5 dCi leistet 115 PS.")
    for d in ("www.auto-data.net", "www.autozeitung.de", "www.auto-motor-und-sport.de")
]


def web(motor, quellen, marke="Dacia", modell="Duster", baujahr=2018):
    w, _ = werte_identitaet_aus(quellen, _ziel(marke, modell, baujahr, motor, None))
    return w


w = web(DUSTER_MOTOR, DUSTER_TEIL)
check("A1 Identität belegt (Modell/Diesel), Leistung NICHT bestätigt", w.belegt and w.leistung_ps is None,
      f"belegt={w.belegt} ps={w.leistung_ps}")
check("A2 Motor nur im belegten Teil bestätigt: „1.5 dCi“, nicht „1.5 dCi 115 PS“", w.motor == "1.5 dCi", repr(w.motor))
check("A3 Leistungsangabe bleibt unbelegter Rest",
      (w.feldwerte.get("engine_name") or {}).get("unbelegter_rest") == ["115", "PS"],
      repr((w.feldwerte.get("engine_name") or {}).get("unbelegter_rest")))
check("A4 Diesel als Einzelbestätigung bleibt", w.kraftstoff == "diesel", repr(w.kraftstoff))
w_voll = web(DUSTER_MOTOR, DUSTER_VOLL)
check("A5 Gegenprobe: Leistung per Konsens bestätigt (115) -> ganze Motorangabe bestätigt",
      w_voll.leistung_ps == 115 and w_voll.motor == "1.5 dCi 115 PS", f"{w_voll.leistung_ps} {w_voll.motor!r}")
w_kw = web("1.5 dCi 85 kW, Frontantrieb", DUSTER_TEIL)
check("A6 kW-Angabe ohne Leistungskonsens bleibt ebenfalls offen", w_kw.motor in (None, "1.5 dCi"), repr(w_kw.motor))
w_ohne = web("1.5 dCi, Frontantrieb", DUSTER_TEIL)
check("A7 Gegenprobe ohne Leistungsangabe: Motor „1.5 dCi“ voll bestätigt (unverändert)",
      w_ohne.motor == "1.5 dCi" and not (w_ohne.feldwerte.get("engine_name") or {}).get("unbelegter_rest"),
      repr(w_ohne.motor))

DUSTER_TEXT = ("Dacia Duster, 1.5 dCi mit 115 PS und Schaltgetriebe, 85.000 km. Ein Vorbesitzer, laut "
               "Inserat unfallfrei. Öl- und Filterwechsel bei 81.000 km sind per Rechnung belegt. Für "
               "frühere Wartungen liegen nur einzelne Belege vor. Ein Nachweis zum Zahnriemenwechsel "
               "liegt nicht vor. An der Beifahrertür ist ein kleiner Kratzer. HU bis Mai 2028.")


def duster(**kw):
    base = dict(marke="Dacia", modell="Duster", baujahr=2018, kilometerstand=85000, motor=DUSTER_MOTOR,
                kraftstoff="diesel", leistung_ps=115, getriebe="manuell",
                ausstattung=["Klimaanlage", "Navigation", "Rückfahrkamera", "Tempomat", "Bluetooth"],
                preis_eur=11900, beschreibung=DUSTER_TEXT, unfallfrei="ja", vorbesitzer=1,
                tuev_bis="05/2028", verkaeuferart="privat", servicehistorie="teilweise")
    base.update(kw)
    return KaufCheckRequest(**base)


rd = lauf(duster(), {"identitaet": DUSTER_TEIL})
txt = alle_texte(rd)
check("A8 Ausgabe: „1.5 dCi“ als Teil durch Webquellen bestätigt", "„1.5 dCi“ durch Webquellen bestätigt" in txt)
check("A9 Ausgabe: NICHT mehr „1.5 dCi 115 PS“ als durch Webquellen bestätigt",
      "„1.5 dCi 115 PS“ durch Webquellen bestätigt" not in txt)
check("A10 Leistung 115 PS bleibt als nicht unabhängig bestätigt sichtbar",
      bool(re.search(r"115 PS[^\"]{0,120}nicht unabhängig", txt)))
check("A11 Diesel bleibt durch Webquellen bestätigt", bool(re.search(r"[Dd]iesel[^\"]{0,160}bestätigt", txt)))
vt = [z for z in (rd.vergleichstabelle or []) if "Motor" in (z.merkmal if hasattr(z, "merkmal") else str(z))] \
    if hasattr(rd, "vergleichstabelle") else []
rd_voll = lauf(duster(), {"identitaet": DUSTER_VOLL})
check("A12 Gegenprobe im Lauf: bestätigte Leistung -> ganze Angabe bestätigt",
      "115 PS" in alle_texte(rd_voll) and "„1.5 dCi“ durch Webquellen bestätigt" not in alle_texte(rd_voll))

# KCR-06 Folge (Abschluss 12.12.): zusammengeschriebene Einheit und bloße Zahl.
# Vorher: "1.5 dCi 115PS" -> motor=None (auch "1.5 dCi" verloren); "1.5 dCi 115" bei leistung_ps=115 ->
# „1.5 dCi 115“ durch Webquellen bestätigt, obwohl 115 PS unbestätigt war.
def web_ps(motor, quellen, ps):
    w, _ = werte_identitaet_aus(quellen, _ziel("Dacia", "Duster", 2018, motor, {"leistung_ps": ps}))
    return w


w = web_ps("1.5 dCi 115PS, Frontantrieb", DUSTER_TEIL, None)
check("A13 „115PS“ ohne Leistungskonsens: „1.5 dCi“ bleibt bestätigt, Leistung offen",
      w.motor == "1.5 dCi" and w.leistung_ps is None and w.kraftstoff == "diesel"
      and (w.feldwerte.get("engine_name") or {}).get("unbelegter_rest") == ["115", "PS"], f"{w.motor!r} {w.leistung_ps}")
w = web_ps("1.5 dCi 115PS, Frontantrieb", DUSTER_VOLL, None)
check("A14 „115PS“ mit Leistungskonsens: ganze Angabe bestätigt", w.motor == "1.5 dCi 115 PS" and w.leistung_ps == 115,
      f"{w.motor!r} {w.leistung_ps}")
w = web_ps("1.5 dCi 115, Frontantrieb", DUSTER_TEIL, 115)
check("A15 „1.5 dCi 115“ bei angegebenen 115 PS ohne Konsens: die Zahl bestätigt nichts über den Namen",
      w.motor == "1.5 dCi" and w.leistung_ps is None
      and (w.feldwerte.get("engine_name") or {}).get("unbelegter_rest") == ["115"], f"{w.motor!r} {w.leistung_ps}")
w = web_ps("1.5 dCi 115, Frontantrieb", DUSTER_VOLL, 115)
check("A16 „1.5 dCi 115“ mit Leistungskonsens 115: Name und Leistung bestätigt",
      w.motor == "1.5 dCi 115" and w.leistung_ps == 115, f"{w.motor!r} {w.leistung_ps}")
w = web_ps("1.5 dCi 115, Frontantrieb", DUSTER_VOLL, None)
check("A17 „1.5 dCi 115“ ohne Leistungsangabe: Namensteil, keine Leistung erfunden",
      w.motor == "1.5 dCi 115" and w.leistung_ps is None, f"{w.motor!r} {w.leistung_ps}")
for motor_, ps_ in (("1.5 dCi 115PS, Frontantrieb", 115), ("1.5 dCi 115, Frontantrieb", 115),
                    ("1.5 dCi 115, Frontantrieb", None)):
    txt_ = alle_texte(lauf(duster(motor=motor_, leistung_ps=ps_), {"identitaet": DUSTER_TEIL}))
    bestaetigt = set(re.findall(r"„([^“]{0,40})“ durch Webquellen bestätigt", txt_))
    if ps_:
        check(f"A18 Lauf {motor_!r} ps={ps_}: nur „1.5 dCi“ bestätigt, 115 PS sichtbar nicht unabhängig bestätigt",
              bestaetigt == {"1.5 dCi"} and bool(re.search(r"115 PS[^\"]{0,120}nicht unabhängig", txt_))
              and bool(re.search(r"[Dd]iesel[^\"]{0,160}bestätigt", txt_)), str(bestaetigt))
    else:
        check(f"A19 Lauf {motor_!r} ohne Leistungsangabe: Name bestätigt, nirgends „115 PS“",
              bestaetigt == {"1.5 dCi 115"} and "115 PS" not in txt_, str(bestaetigt))

# ══ B) KCR-06 Golf: "VW" ist die eigene Marke ═══════════════════════════════
print("\n== B: KCR-06 Golf — Schreibvariante „VW“ zählt als eigene Marke ==")
# SYNTHETISCH: Titel in der Schreibweise "VW Golf", wie sie das Log als titel_fremde_marke/marke_fehlt verwarf.
GOLF = [
    t("https://www.autozeitung.de/vw-golf-7-gebrauchtwagen", "VW Golf 7 Gebrauchtwagen-Check",
      "Der VW Golf 7 mit 1.4 TSI und 125 PS ist ein Benziner. Der VW Golf 1.4 TSI leistet 125 PS."),
    t("https://www.auto-motor-und-sport.de/vw-golf-vii-1-4-tsi", "VW Golf VII 1.4 TSI im Test",
      "Der VW Golf VII 1.4 TSI mit 125 PS fährt mit Benzin. Der VW Golf 1.4 TSI hat 125 PS."),
]
r_vw = GOLF[0]
check("B1 „VW Golf“-Titel ist für Marke „Volkswagen“ ausgerichtet (vorher titel_fremde_marke:vw)",
      ausgerichtet(r_vw, "Volkswagen", "Golf")[0], repr(ausgerichtet(r_vw, "Volkswagen", "Golf")))
check("B2 Gegenprobe: fremde Marke im Titel bleibt verworfen",
      ausgerichtet(t("https://x.de/a", "Opel Astra im Test", "Opel Astra und VW Golf im Vergleich."),
                   "Volkswagen", "Golf")[1] == "titel_fremde_marke:opel")
check("B3 Gegenprobe: „VW“ macht keine andere Marke zur eigenen (Seat Leon für Volkswagen Golf)",
      not ausgerichtet(t("https://x.de/b", "Seat Leon im Test", "Der Seat Leon mit 1.4 TSI."),
                       "Volkswagen", "Golf")[0])
wg = web("1.4 TSI 125 PS, Frontantrieb", GOLF, marke="Volkswagen", modell="Golf", baujahr=2017)
check("B4 Identität belegt aus „VW Golf“-Quellen", wg.belegt, f"belegt={wg.belegt}")
check("B5 1.4 TSI, Benzin und 125 PS werden aus diesen Quellen bestätigt",
      wg.motor == "1.4 TSI 125 PS" and wg.kraftstoff == "benzin" and wg.leistung_ps == 125,
      f"{wg.motor!r} {wg.kraftstoff!r} {wg.leistung_ps!r}")

# ══ C) KCR-11 Octavia: Fokusangabe im Fließtext ═════════════════════════════
print("\n== C: KCR-11 Octavia — Fokusangabe „insbesondere bei den 1.2 TSI und 1.4 TSI“ ==")
from app.database import get_alle_baureihen_kurz, get_baureihe  # noqa: E402
from app.motor_applicability import schwachstelle_applicability, _scope_applicability  # noqa: E402


def baureihe(bid):
    k = next(x for x in get_alle_baureihen_kurz() if x["id"] == bid)
    return get_baureihe(k["marke"], k["modell"], k["generation"])


def motor(br, bezeichnung):
    m = next(m for m in br["motoren"] if m.get("bezeichnung") == bezeichnung)
    return {**m, "variante_id": m.get("variante_id") or m.get("id")}


oct3 = baureihe("skoda-octavia-dritte-generation")
wapu = next(s for s in oct3["schwachstellen_baureihe"] if s["id"] == 1227)
tdi = motor(oct3, "2.0 TDI (110 kW / 150 PS)")
tsi14 = next(m for m in oct3["motoren"] if (m.get("bezeichnung") or "").startswith("1.4 TSI"))
tsi14 = {**tsi14, "variante_id": tsi14.get("variante_id") or tsi14.get("id")}
check("C1 Ursache reproduziert: Klammer-Regel allein ließ 1227 am 2.0 TDI stehen",
      _scope_applicability(wapu, tdi, oct3)[0] == "kompatibel")
check("C2 2.0 TDI: Wasserpumpe 1227 ausgeschlossen (fokus_motor_widerspruch)",
      schwachstelle_applicability(wapu, tdi, oct3) == ("incompatible", "fokus_motor_widerspruch"),
      repr(schwachstelle_applicability(wapu, tdi, oct3)))
check("C3 Gegenprobe 1.4 TSI: Wasserpumpe bleibt", schwachstelle_applicability(wapu, tsi14, oct3)[0] == "kompatibel",
      repr(schwachstelle_applicability(wapu, tsi14, oct3)))
a3 = baureihe("audi-a3-typ-8p")
zms = next(s for s in a3["schwachstellen_baureihe"] if s["id"] == 543)
check("C4 Falschausschluss-Wächter: ZMS „bei Dieselmotoren und leistungsstärkeren Benzinern“ bleibt am 1.4 TFSI",
      schwachstelle_applicability(zms, motor(a3, "1.4 TFSI (125 PS)"), a3)[0] == "kompatibel")
foc = baureihe("ford-focus-mk3")
kup = next(s for s in foc["schwachstellen_baureihe"] if s["id"] == 1113)
check("C5 Falschausschluss-Wächter: „1.0 EcoBoost Motoren und Dieselmotoren“ bleibt am 1.0 EcoBoost",
      schwachstelle_applicability(kup, motor(foc, "1.0 EcoBoost 100 PS"), foc)[0] == "kompatibel")
tig = baureihe("volkswagen-tiguan-ii")
tw = next(s for s in tig["schwachstellen_baureihe"] if s["id"] == 885)
check("C6 gleicher Hubraum bleibt zugeordnet: „1.4 TSI“-Hinweis am 1.4 eHybrid",
      schwachstelle_applicability(tw, motor(tig, "1.4 eHybrid (150 PS) Plug-in-Hybrid"), tig)[0] == "kompatibel")

OCTAVIA_TEXT = ("Škoda Octavia III Combi, 2.0 TDI, 150 PS, Schalter, 120.000 km. Ein Vorbesitzer, laut Inserat "
                "unfallfrei. Serviceheft und Wartungsrechnungen sind vollständig vorhanden. Letzte Inspektion im "
                "September 2026 bei 116.000 km. Am hinteren Stoßfänger sind oberflächliche Ladekratzer. HU bis "
                "September 2028.")


def octavia(**kw):
    base = dict(marke="Skoda", modell="Octavia", baujahr=2016, kilometerstand=120000,
                motor="2.0 TDI 150 PS, Frontantrieb", kraftstoff="diesel", leistung_ps=150, getriebe="manuell",
                ausstattung=["Navigation", "Sitzheizung", "Einparkhilfe vorn und hinten", "Tempomat",
                             "Klimaautomatik"], preis_eur=12500, beschreibung=OCTAVIA_TEXT, unfallfrei="ja",
                vorbesitzer=1, tuev_bis="09/2028", verkaeuferart="haendler", servicehistorie="vollstaendig_angegeben")
    base.update(kw)
    return KaufCheckRequest(**base)


def wasserpumpe_spuren(res) -> dict[str, list[str]]:
    """C7 (geschärft): tatsächliche Aktionstitel und Texte je Prüfbereich, Risiken und Berichtszeilen."""
    out = {"Risiken": [i.titel for i in res.insights if "Wasserpumpe" in i.titel or "1.4 TSI" in (i.beschreibung or "")]}
    for name, b in (("Besichtigung", "besichtigung"), ("Probefahrt", "probefahrt"),
                    ("Verkäuferfragen", "verkaeuferfragen"), ("Unterlagen", "dokumente")):
        out[name] = [a.titel for a in aktionen(res, b) if "Wasserpumpe" in a.titel + " " + a.aktion
                     or "1.2 TSI" in a.aktion or "1.4 TSI" in a.aktion]
    out["Bericht"] = [z for z in (res.bericht or "").splitlines() if "Wasserpumpe" in z or "1.4 TSI" in z]
    return out


ro = lauf(octavia())
for abschnitt, treffer in wasserpumpe_spuren(ro).items():
    check(f"C7 2.0 TDI: kein Wasserpumpen-Hinweis zu 1.2/1.4 TSI in {abschnitt}", not treffer, str(treffer))
# Negativkontrolle: mit der alten Regel (nur Klammer-Scope) muss C7 den Fehler in jedem Prüfbereich finden,
# in dem er live sichtbar war.
import app.motor_applicability as _ma  # noqa: E402
import app.evidence as _ev  # noqa: E402
_neu_ma, _neu_ev = _ma.schwachstelle_applicability, getattr(_ev, "schwachstelle_applicability", None)
_ma.schwachstelle_applicability = _ma._scope_applicability
if _neu_ev is not None:
    _ev.schwachstelle_applicability = _ma._scope_applicability
try:
    alt_spuren = wasserpumpe_spuren(lauf(octavia()))
finally:
    _ma.schwachstelle_applicability = _neu_ma
    if _neu_ev is not None:
        _ev.schwachstelle_applicability = _neu_ev
check("C7a Negativkontrolle: alte Regel -> C7 schlägt in Risiken, Besichtigung, Probefahrt, Verkäuferfragen und "
      "Bericht an", all(alt_spuren[k] for k in ("Risiken", "Besichtigung", "Probefahrt", "Verkäuferfragen", "Bericht")),
      str({k: len(v) for k, v in alt_spuren.items()}))
check("C7b unbekannte Variante: Hinweis bleibt (kein Ausschluss ohne erkannte Motorisierung)",
      schwachstelle_applicability(wapu, None, oct3)[0] == "kompatibel"
      and bool(wasserpumpe_spuren(lauf(octavia(motor=None, leistung_ps=None)))["Risiken"]))
gemischt_s = {**wapu, "id": 990001,
              "beschreibung": "SYNTHETISCH: Undichtigkeiten, insbesondere bei den 1.4 TSI und 2.0 TDI Motoren."}
check("C7c tatsächlich gemischter Geltungsbereich (1.4 TSI und 2.0 TDI) bleibt am 2.0 TDI",
      schwachstelle_applicability(gemischt_s, tdi, oct3)[0] == "kompatibel",
      repr(schwachstelle_applicability(gemischt_s, tdi, oct3)))
check("C8 2.0 TDI: kein Insight „Wasserpumpe: gemeldeter Hinweis“",
      not any(i.titel.startswith("Wasserpumpe") for i in ro.insights))
check("C9 getrennte Octavia-Rückrufe bleiben sichtbar (Regression)",
      sum(1 for i in ro.insights if i.kategorie == "rueckruf") >= 1)
ro_tsi = lauf(octavia(motor="1.4 TSI 150 PS, Frontantrieb", kraftstoff="benzin", leistung_ps=150,
                      beschreibung=OCTAVIA_TEXT.replace("2.0 TDI", "1.4 TSI")))
check("C10 Gegenprobe 1.4 TSI im Lauf: Wasserpumpen-Hinweis erscheint",
      any(i.titel.startswith("Wasserpumpe") for i in ro_tsi.insights),
      str([i.titel for i in ro_tsi.insights if i.kategorie == "schwachstelle"]))
check("C11 Empfehlung 2.0 TDI unverändert gestuft (kein Floor durch entfernten Hinweis erhöht)",
      ro.empfehlung in ("kaufen_nach_besichtigung", "unbekannt"), ro.empfehlung)

# ══ D) KCR-05 Astra: 300 € beim Thermostatgehäuse ═══════════════════════════
print("\n== D: KCR-05 Astra — Kostenangabe bleibt beim Thermostatgehäuse ==")
ASTRA_TEXT = ("Opel Astra K, 1.4 Turbo mit 150 PS und Schaltgetriebe, 78.000 km. Nach einem Auffahrunfall "
              "wurde der hintere Stoßfänger 2024 in einer Werkstatt ersetzt. Die Rechnung ist vorhanden. "
              "Letzte Inspektion im März 2026 bei 74.000 km. Die Wartungsrechnungen ab 2022 liegen vor, "
              "frühere Nachweise fehlen. HU bis Februar 2028.")


def astra(**kw):
    base = dict(marke="Opel", modell="Astra", baujahr=2017, kilometerstand=78000,
                motor="1.4 Turbo 150 PS, Frontantrieb", kraftstoff="benzin", leistung_ps=150, getriebe="manuell",
                ausstattung=["Sitzheizung", "Lenkradheizung", "Einparkhilfe hinten", "Tempomat", "Bluetooth"],
                preis_eur=11900, beschreibung=ASTRA_TEXT, unfallfrei="nein", vorbesitzer=2,
                tuev_bis="02/2028", verkaeuferart="privat", servicehistorie="teilweise")
    base.update(kw)
    return KaufCheckRequest(**base)


ra = lauf(astra())
alle_a = [a for b in ("besichtigung", "probefahrt", "verkaeuferfragen", "dokumente") for a in aktionen(ra, b)]
wapu_a = [a for a in alle_a if "Wasserpumpe" in a.titel]
check("D1 Wasserpumpen-Aktionen vorhanden (Ausgangslage wie live)", bool(wapu_a), str([a.titel for a in alle_a])[:300])
check("D2 keine Wasserpumpen-Aktion trägt den Kostenhinweis ca. 300 €",
      not any((a.kostenhinweis or "") == "ca. 300 €" for a in wapu_a), str([(a.titel, a.kostenhinweis) for a in wapu_a]))
check("D3 der Betrag steht beim Thermostatgehäuse im Zusatz „Gilt auch für“",
      any("„Thermostatgehäuse“ (Kostenhinweis: ca. 300 €)" in a.aktion for a in wapu_a),
      str([a.aktion[-160:] for a in wapu_a]))
thermo_risk = [i for i in ra.insights if "Thermostatgehäuse" in i.titel]
check("D4 Risiko Thermostatgehäuse behält seine Kostenangabe",
      any("300" in (i.beschreibung or "") or "300" in (i.einfluss or "") for i in thermo_risk)
      or "Thermostatgehäuse" in alle_texte(ra) and "ca. 300 €" in alle_texte(ra))
from app import kaufaktionen as ka_mod  # noqa: E402
_orig_k = ka_mod._kostenhinweis
ka_mod._kostenhinweis = lambda _k: None
try:
    ra_ohne = lauf(astra())
finally:
    ka_mod._kostenhinweis = _orig_k
rang = lambda res: sorted((b, a.id, a.rang, a.prioritaet) for b in ("besichtigung", "probefahrt", "verkaeuferfragen",
                                                                     "dokumente") for a in aktionen(res, b))
check("D5 ungeprüfte Kosten beeinflussen weder Rang/Priorität noch Auswahl der Aktionen", rang(ra) == rang(ra_ohne))
check("D6 … noch die Empfehlung", (ra.empfehlung, ra.recommendation_state) == (ra_ohne.empfehlung,
                                                                            ra_ohne.recommendation_state))
# KCR-05 Folge (Abschluss 12.12.): gleicher Namensanfang genügt nicht.
# Vorher: Aktion "Kühlmittel-Pumpe" trug kostenhinweis 'ca. 300 €' des Kühlmittel-Thermostats (ebenso Brems-Scheiben).
from app.evidence import build_insights as _bi  # noqa: E402
from app.kaufaktionen import build_kaufaktionen as _bk  # noqa: E402
_VER = {f: {"status": "verified", "source": "https://example.test/x", "date": "2026-08-24"}
        for f in ("schwachstellen", "motorprobleme", "rueckrufe", "wartung")}
for erstes, zweites in (("Kühlmittel-Pumpe", "Kühlmittel-Thermostat"), ("Brems-Scheiben", "Brems-Leitungen")):
    br_ = {"id": "t", "marke": "T", "modell": "M", "generation": "G", "bauzeitraum_von": 2015, "bauzeitraum_bis": 2023,
           "karosserie": [], "motoren": [], "ausstattungslinien": [], "rueckrufe": [], "verification": _VER,
           "schwachstellen_baureihe": [{"bauteil": erstes, "beschreibung": "SYNTHETISCH: undicht.",
                                        "betroffene_baujahre": "Alle", "schweregrad": "mittel"}]}
    mo_ = {"variante_id": "tm", "bezeichnung": "TestMotor 2.0", "motorcode": "T20", "kraftstoff": "Diesel",
           "leistung_ps": 150, "leistung_kw": 110, "kritische_wartung": [],
           "schwachstellen_motor": [{"bauteil": zweites, "beschreibung": "SYNTHETISCH: defekt.", "baujahre": None,
                                     "kosten_ca": "300 EUR"}]}
    rq_ = KaufCheckRequest(marke="T", modell="M", baujahr=2020)
    ka_ = _bk(rq_, br_, mo_, _bi(br_, mo_, [], rq_, check_typ="kauf"))
    erste_akt = [a for b in ("besichtigung", "probefahrt", "verkaeuferfragen")
                 for a in getattr(ka_, b).fahrzeugspezifisch if erstes in a.titel]
    check(f"D7 {erstes}/{zweites}: Aktion „{erstes}“ trägt den Betrag nicht, er steht sichtbar beim {zweites}",
          bool(erste_akt) and all(a.kostenhinweis is None and f"„{zweites}“ (Kostenhinweis: ca. 300 €)" in a.aktion
                                  for a in erste_akt), str([(a.titel, a.kostenhinweis) for a in erste_akt]))
    eigene = [a for a in ka_.dokumente.fahrzeugspezifisch if zweites in a.titel]
    check(f"D8 {zweites}: eigene Aktion behält ihren Betrag", any(a.kostenhinweis == "ca. 300 €" for a in eigene),
          str([(a.titel, a.kostenhinweis) for a in eigene]))
# Astra 8322 (eigener Geltungsbereich, FIN-Betroffenheit offen, Durchführungsnachweis nur bei belegter
# Betroffenheit) braucht den KBA-Import und ist in test_kcr01_kampagnen_geltungsbereich.py unverändert geprüft;
# die Regression läuft im Paket mit.

# ══ E) KCR-12: Inseratdetails bleiben konkret ═══════════════════════════════
print("\n== E: KCR-12 — konkrete Wartungs- und Schadensangaben, Passat-Hauptkarte ==")
sa = sichtbar(ra)
check("E1 Astra Schaden wörtlich: Stoßfänger 2024 + Rechnung in Verkäuferfrage",
      "Nach einem Auffahrunfall wurde der hintere Stoßfänger 2024 in einer Werkstatt ersetzt. Die Rechnung ist "
      "vorhanden." in sa["Verkäuferfragen"])
check("E2 Astra Unterlage verlangt gezielt die genannte Rechnung",
      "Die genannten Unterlagen (Rechnung) zeigen lassen" in sa["Unterlagen"])
check("E3 Astra Servicehistorie wörtlich: Wartungsrechnungen ab 2022, frühere fehlen",
      "Die Wartungsrechnungen ab 2022 liegen vor, frühere Nachweise fehlen." in sa["Unterlagen"])
check("E4 Astra Inspektion bleibt als Art erhalten", "bei rund 74.000 km im 03/2026 (Inspektion)" in alle_texte(ra))
check("E5 Astra Bericht nennt Schaden und Servicehistorie als Angabe",
      "Schaden und Reparatur laut Inserat" in sa["Bericht"] and "Servicehistorie laut Inserat" in sa["Bericht"])
check("E6 Schadensangabe ist als ungeprüft gekennzeichnet", "kein geprüfter Nachweis" in sa["Verkäuferfragen"])

GOLF_TEXT = ("VW Golf VII mit 1.4 TSI, 125 PS und DSG, 63.500 km. Ein Vorbesitzer. Ein Parkrempler hinten wurde "
             "2025 in einer Werkstatt repariert, Rechnung und Fotos sind vorhanden. Serviceheft und "
             "Wartungsrechnungen sind vollständig. Letzter Ölservice bei 61.000 km. HU bis November 2028.")
rg = lauf(KaufCheckRequest(marke="Volkswagen", modell="Golf", baujahr=2017, kilometerstand=63500,
                           motor="1.4 TSI, Frontantrieb", kraftstoff="benzin", leistung_ps=125, getriebe="automatik",
                           preis_eur=14900, beschreibung=GOLF_TEXT, unfallfrei="nein", vorbesitzer=1,
                           tuev_bis="11/2028", verkaeuferart="haendler", servicehistorie="vollstaendig_angegeben"))
sg = sichtbar(rg)
check("E7 Golf: Ölservice 61.000 km bleibt konkret (Frage)",
      "Was umfasste die im Inserat genannte Wartung bei rund 61.000 km (Ölservice)?" in sg["Verkäuferfragen"])
check("E8 Golf: Parkrempler-Reparatur wörtlich, Rechnung und Fotos gezielt verlangt",
      "Ein Parkrempler hinten wurde 2025 in einer Werkstatt repariert, Rechnung und Fotos sind vorhanden."
      in sg["Verkäuferfragen"] and "(Rechnung und Fotos)" in sg["Unterlagen"])
check("E9 Golf: allgemeine Frage „Welcher Schaden lag vor …“ ersetzt",
      "Welcher Schaden lag vor, und wie und wo wurde er repariert?" not in sg["Verkäuferfragen"])

rdu = sichtbar(rd)
check("E10 Duster: Öl-/Filterwechsel 81.000 km mit Rechnung in Frage", "bei rund 81.000 km (Öl- und Filterwechsel)"
      in rdu["Verkäuferfragen"] and "Laut Inserat liegt eine Rechnung dazu vor" in rdu["Verkäuferfragen"])
check("E11 Duster: Zahnriemen-Durchführung offen, keine Fälligkeit",
      "Ob und wann der Wechsel durchgeführt wurde, ist damit offen" in rdu["Bericht"]
      and not re.search(r"(?i)überfällig|ist fällig|fällig bei|fällig ab", rdu["Bericht"] + rdu["Verkäuferfragen"]))
check("E12 Duster: „kleiner Kratzer“ ohne Reparatur ist keine Schadensangabe",
      "Laut Inserat: „An der Beifahrertür" not in alle_texte(rd))
so = sichtbar(ro)
check("E13 Octavia: Inspektion bleibt als Art erhalten", "bei rund 116.000 km im 09/2026 (Inspektion)" in alle_texte(ro))
check("E14 Octavia: Ladekratzer ohne Reparatur erzeugen keine Reparaturangabe",
      "Schaden und Reparatur laut Inserat" not in so["Bericht"])
from app.wartungsangabe import extrahiere  # noqa: E402
lx = extrahiere("Lexus RC F, 5.0 V8. Letzte Inspektion bei 78.000 km.")   # Lexus-Wortlaut nicht dokumentiert
check("E15 Inspektion (Lexus-Form, rekonstruiert) bleibt als Art erhalten",
      lx is not None and lx.anzeige_mit_art() == "bei rund 78.000 km (Inspektion)")
check("E16 unbekannt: allgemeines „Wartung“ bleibt ohne erfundene Art",
      extrahiere("Letzte Wartung laut Verkäufer bei ca. 72.000 km durchgeführt.").art is None)
check("E17 unbekannt: kein Wartungssatz -> keine Angabe", extrahiere("Regelmäßig gewartet, scheckheftgepflegt.") is None)

PASSAT_TEXT = (
    "Rost siehe Fotos\nZahnriemen und Wasserpumpe wurden bei 178.000 km gewechselt\n\n"
    "Sonderausstattung:\nAudiosystem RCD 310 (Radio/CD-Player), Klimaautomatik, LM-Felgen 7,5x17 (Le Mans), "
    "Metallic-Lackierung, Multifunktionsanzeige Plus, Schutztuch Stoßfänger hinten\n\n"
    "Weitere Ausstattung:\nMotor 2,0 Ltr. - 103 kW TDI, Nichtraucher-Paket, Regensensor\n\n"
    "Fahrzeughistorie laut Inserat: Erstzulassung 04/2009, Fahrzeughalter 2, Scheckheftgepflegt: Ja, "
    "Nichtraucherfahrzeug: Ja, HU 07/2026, Länderversion Deutsche Ausführung.")


def passat(**kw):
    base = dict(marke="Volkswagen", modell="Passat", baujahr=2009, kilometerstand=235000,
                motor="2.0 TDI 140 PS", kraftstoff="diesel", leistung_ps=140, getriebe="manuell",
                preis_eur=2500, beschreibung=PASSAT_TEXT, unfallfrei="unbekannt",
                tuev_bis="07/2026", verkaeuferart="haendler", servicehistorie="vollstaendig_angegeben")
    base.update(kw)
    return KaufCheckRequest(**base)


rp = lauf(passat())
karte = [w for w in rp.laufleistungskontext.wartungshinweise if "Zahnriemen" in w.bauteil]
h = karte[0].handlung if karte else ""
check("E18 Passat-Hauptkarte (handlung) nennt die Inseratangabe 178.000 km als Angabe",
      "Laut Inserat Zahnriemen und Wasserpumpe bei rund 178.000 km gewechselt" in h and "kein geprüfter Nachweis" in h,
      h)
check("E19 Passat-Hauptkarte: nicht mehr „Ob die Arbeit gemacht wurde, ist unbekannt.“",
      "Ob die Arbeit gemacht wurde, ist unbekannt" not in h)
check("E20 Passat-Hauptkarte verlangt gezielt den Beleg", "Beleg verlangen: Rechnung oder Serviceheft-Eintrag" in h)
check("E21 Passat-Hauptkarte: Kurzzeile/Intervall unverändert vorhanden", bool(karte and (karte[0].intervall_kurz or karte[0].kurz)))
rp_ohne = lauf(passat(beschreibung=PASSAT_TEXT.replace("Zahnriemen und Wasserpumpe wurden bei 178.000 km gewechselt\n", "")))
k2 = [w for w in rp_ohne.laufleistungskontext.wartungshinweise if "Zahnriemen" in w.bauteil]
check("E22 Gegenprobe ohne Angabe: Hauptkarte bleibt „Ob die Arbeit gemacht wurde, ist unbekannt.“",
      bool(k2) and "Ob die Arbeit gemacht wurde, ist unbekannt" in (k2[0].handlung or ""))
check("E23 Passat: keine pauschale Motor-Entwarnung in den sichtbaren Texten (KCR-03)",
      not re.search(r"(?i)(?:keine|ohne) (?:schweren )?(?:bekannten )?(?:Motor)?(?:probleme|schwächen)|motor (?:ist )?"
                    r"(?:problemlos|unauffällig)", " ".join(sichtbar(rp).values())))
# KCR-03: geprüft ist nur dieser Offline-Wortlaut, einschließlich der kanonischen Formulierung aus
# app/key_findings.py ("Keine schweren bekannten Motorprobleme gefunden"). Der Live-Wortlaut der damaligen
# Motorentwarnung ist nicht gespeichert -- Beleglücke.

# ══ F) KCR-12 B1-B3: Belegstatus und Reparaturstatus bis zur Ausgabe ═════════
print("\n== F: KCR-12 — verneinte, getrennt stehende und mehrdeutige Beleg-/Reparaturangaben ==")
from app.bekannte_fakten import schadensangabe, schadens_status  # noqa: E402


def wege(res) -> dict[str, str]:
    """Fragen, Unterlagen (jeweils Titel + Text) und Bericht als reiner Text."""
    text = lambda b: " ".join(f"{a.titel} {a.aktion}" for a in aktionen(res, b))
    return {"fragen": text("verkaeuferfragen"), "unterlagen": text("dokumente"), "bericht": res.bericht or ""}


def wartung(satz: str) -> dict[str, str]:
    return wege(lauf(astra(beschreibung=satz, unfallfrei="ja")))


BELEG_DA = ("Laut Inserat liegt eine Rechnung dazu vor", "laut Inserat mit vorliegender Rechnung",
            "Rechnung laut Inserat vorhanden")
BASIS = "Letzter Ölservice bei 61.000 km"
for nr, satz in enumerate((f"{BASIS}, Rechnung ist nicht mehr vorhanden.",
                           f"{BASIS}. Rechnungen liegen nicht mehr vor.",
                           f"{BASIS}, Rechnungen liegen nicht mehr vor.",
                           f"{BASIS}, keine Rechnung vorhanden."), 1):
    w_ = wartung(satz)
    ges = " ".join(w_.values())
    check(f"F1.{nr} fehlender Beleg: Frage, Unterlagen, Bericht sagen „fehlt“: {satz}",
          "Laut Inserat fehlt ein Beleg dazu" in w_["fragen"] and "laut Inserat fehlt ein Beleg dazu" in w_["unterlagen"]
          and "Beleg laut Inserat fehlt" in w_["bericht"])
    check(f"F2.{nr} … und behaupten keine vorhandene Rechnung", not any(x in ges for x in BELEG_DA)
          and "wird im Inserat nicht genannt" not in ges)

for nr, satz in enumerate((f"{BASIS}, Rechnung liegt vor.", f"{BASIS}. Die Rechnung ist vorhanden.",
                           f"{BASIS}. Die Rechnungen dazu liegen vor."), 1):
    w_ = wartung(satz)
    check(f"F3.{nr} bejahter Beleg (Inseratangabe): {satz}",
          BELEG_DA[0] in w_["fragen"] and BELEG_DA[1] in w_["unterlagen"] and BELEG_DA[2] in w_["bericht"]
          and "kein geprüfter Nachweis" in w_["fragen"])

for nr, satz in enumerate((f"{BASIS}. Zahnriemen bei 70.000 km gewechselt. Die Rechnung ist vorhanden.",
                           f"{BASIS}, Zahnriemen bei 70.000 km, Rechnung vorhanden.",
                           f"{BASIS}. Die Rechnung für die Bremsen liegt vor.",
                           f"{BASIS} und neue Bremsen. Die Rechnung ist vorhanden.",
                           f"{BASIS}. Die Rechnungen liegen vor."), 1):
    w_ = wartung(satz)
    check(f"F4.{nr} nicht eindeutig zugeordnet -> weder „vorhanden“ noch „nicht genannt“: {satz}",
          "ordnet dieser Wartung aber keinen Beleg eindeutig zu" in w_["fragen"]
          and not any(x in " ".join(w_.values()) for x in BELEG_DA)
          and "wird im Inserat nicht genannt" not in w_["fragen"])
w_ = wartung(f"{BASIS}.")
check("F5 unbekannt: ohne Belegwort „wird im Inserat nicht genannt“", "wird im Inserat nicht genannt" in w_["fragen"])
w_ = wartung(f"{BASIS}, Rechnung liegt vor. Zahnriemen bei 70.000 km gewechselt, keine Rechnung vorhanden.")
check("F6 zwei Angaben: Beleg gehört nur zum Ölservice", BELEG_DA[0] in w_["fragen"]
      and "Laut Inserat fehlt ein Beleg dazu" not in w_["fragen"])

# B2
B2 = "Parkschaden instand gesetzt, keine Rechnung vorhanden."
w_ = wege(lauf(astra(beschreibung=B2)))
for weg, text in w_.items():
    check(f"F7 B2 {weg}: angegebene Reparatur bleibt, keine Rechnung als vorhanden angefordert",
          "Parkschaden instand gesetzt, keine Rechnung vorhanden." in text
          and "Die genannten Unterlagen (Rechnung)" not in text)
check("F8 B2 Unterlagen und Fragen nennen das Fehlen ausdrücklich",
      all("Laut Inserat ist dazu nicht vorhanden: Rechnung" in w_[k] for k in ("fragen", "unterlagen")))

# B3
VORAUSSETZUNG = ("genannte Reparatur", "Unfallreparatur dokumentieren", "wurde er repariert",
                 "Schaden und Reparatur laut Inserat", "Reparaturbelege klären", "in welchem Umfang repariert wurde")
for nr, satz in enumerate(("Unfallschaden vorne, noch nicht repariert.", "Unfallschaden vorne. Noch nicht repariert.",
                           "Unfallschaden vorne, unrepariert."), 1):
    res = lauf(astra(beschreibung=satz))
    w_ = wege(res)
    for weg, text in w_.items():
        check(f"F9.{nr} B3 {weg}: offener Schaden bleibt, keine Reparatur vorausgesetzt: {satz}",
              "Unfallschaden vorne" in text and not any(x in text for x in VORAUSSETZUNG),
              str([x for x in VORAUSSETZUNG if x in text]))
    check(f"F10.{nr} B3 Status offen und als offener Schaden bezeichnet",
          schadens_status(schadensangabe(astra(beschreibung=satz))) == "offen"
          and "Offenen Schaden dokumentieren lassen" in w_["unterlagen"]
          and "Offener Schaden laut Inserat" in w_["bericht"])

w_ = wege(lauf(astra(beschreibung="Parkschaden hinten repariert, Rechnung vorhanden. Unfallschaden vorne noch "
                                  "nicht repariert.")))
check("F11 zwei Schäden: beide bleiben, Reparaturstand unklar, Beleg nicht beiden zugeschrieben",
      all("Parkschaden hinten repariert" in t_ and "Unfallschaden vorne noch nicht repariert" in t_
          for t_ in w_.values())
      and "Schaden und Reparaturstand dokumentieren lassen" in w_["unterlagen"]
      and "Zu „Parkschaden hinten“ die genannten Unterlagen (Rechnung) zeigen lassen." in w_["unterlagen"])
w_ = wege(lauf(astra(beschreibung="Parkschaden repariert, Zahnriemen neu mit Rechnung.")))
check("F12 Rechnung eines anderen Bauteils wird nicht als Schadensbeleg angefordert",
      "Die genannten Unterlagen (Rechnung)" not in w_["unterlagen"]
      and "ordnet sie dem Schaden aber nicht eindeutig zu" in w_["unterlagen"])
w_ = wege(lauf(astra(beschreibung="Parkschaden instand gesetzt. Die Rechnung ist vorhanden.")))
check("F13 getrennt stehender bejahter Belegsatz beim Schaden bleibt",
      "Die Rechnung ist vorhanden." in w_["fragen"] and "Die genannten Unterlagen (Rechnung) zeigen lassen"
      in w_["unterlagen"])

# ══ G) KCR-12: Empfehlungsgrund und Standardfrage folgen dem Reparaturstatus ═
print("\n== G: KCR-12 — Empfehlungsgrund, Frage, Bericht ==")


def grund(res) -> str:
    return " ".join(g for g in res.empfehlung_gruende if g.startswith("Unfall/Schaden"))


def unfallfrage(res) -> str:
    return " ".join(f"{a.titel} {a.aktion}" for a in aktionen(res, "verkaeuferfragen")
                    if "chaden" in a.titel or "genannte Reparatur" in a.titel)


for name, satz, soll_grund, soll_frage in (
        ("offen", "Unfallschaden vorne, noch nicht repariert.", "Umfang und Reparaturbedarf klären.",
         "offene Schaden"),
        ("unbekannt", "Unfallschaden vorne.", "ob überhaupt repariert wurde", "wurde er überhaupt repariert?"),
        ("ausgeführt", B2, "Umfang der Reparatur klären.", "genannte Reparatur")):
    res = lauf(astra(beschreibung=satz, unfallfrei="nein"))
    g_, f_, b_ = grund(res), unfallfrage(res), res.bericht or ""
    print(f"   [{name}] GRUND: {g_}\n   [{name}] FRAGE: {f_}")
    print("\n".join(f"   [{name}] BERICHT: {z}" for z in b_.splitlines() if "Schaden" in z))
    check(f"G1 {name}: Empfehlungsgrund", soll_grund in g_, g_)
    check(f"G2 {name}: Frage", soll_frage in f_, f_)
    check(f"G3 {name}: Bericht übernimmt den Empfehlungsgrund", bool(g_) and g_ in b_)
    if name != "ausgeführt":
        check(f"G4 {name}: Grund, Frage, Bericht-Grund setzen keine Reparatur/Belege voraus",
              not any(x in g_ + f_ for x in ("Reparaturbelege", "genannte Reparatur", "wie und wo")))
    else:
        check("G5 ausgeführt: fehlende Rechnung bleibt fehlend",
              "Laut Inserat ist dazu nicht vorhanden: Rechnung" in g_ and "Reparaturbelege" not in g_)

# ══ H) KCR-12: vier Fälle über alle Ausgaben, inkl. Unterlagenliste ══════════
print("\n== H: KCR-12 — Grund, Frage, Unterlagen, Bericht ==")
GEMISCHT = "Parkschaden hinten repariert, Rechnung vorhanden. Unfallschaden vorne noch nicht repariert."


def unterlage(res) -> str:
    return " ".join(f"{a.titel} {a.aktion}" for a in aktionen(res, "dokumente")
                    if "Schaden" in a.titel or "Unfallreparatur" in a.titel)


for name, satz in (("unbekannt", "Unfallschaden vorne."), ("offen", "Unfallschaden vorne, noch nicht repariert."),
                   ("ohne Rechnung", B2), ("gemischt", GEMISCHT)):
    res = lauf(astra(beschreibung=satz, unfallfrei="nein"))
    g_, f_, u_, b_ = grund(res), unfallfrage(res), unterlage(res), res.bericht or ""
    print(f"   [{name}] GRUND: {g_}\n   [{name}] FRAGE: {f_}\n   [{name}] UNTERLAGE: {u_}")
    check(f"H1 {name}: alle vier Ausgaben vorhanden, Bericht übernimmt Grund und Unterlage",
          bool(g_ and f_ and u_) and g_ in b_ and all(a.aktion in b_ for a in aktionen(res, "dokumente")
                                                      if a.titel in u_))
    alle = " ".join((g_, f_, u_))
    if name == "unbekannt":
        check("H2 unbekannt: Reparaturrechnung nur bedingt, keine Reparatur vorausgesetzt",
              "Unterlagen zum Schaden zeigen lassen" in u_
              and "Falls tatsächlich repariert wurde, auch die Reparaturrechnung." in u_
              and "Unfallreparatur dokumentieren" not in b_ and "Reparaturbelege" not in b_)
    elif name == "offen":
        check("H3 offen: keine ausgeführte Reparatur vorausgesetzt",
              "Offenen Schaden dokumentieren lassen" in u_ and not any(x in alle for x in VORAUSSETZUNG))
    elif name == "ohne Rechnung":
        check("H4 ausgeführt ohne Rechnung: Fehlen in Grund, Frage, Unterlage",
              all("Laut Inserat ist dazu nicht vorhanden: Rechnung" in x for x in (g_, f_, u_)))
    else:
        check("H5 gemischt: Reparaturstand bleibt je Schaden wörtlich zugeordnet",
              all("Parkschaden hinten repariert, Rechnung vorhanden. Unfallschaden vorne noch nicht repariert."
                  in x for x in (f_, u_, b_)))
        heck = ("„Parkschaden hinten“: laut Inserat repariert. Rechnung dazu laut Inserat vorhanden "
                "(ungeprüfte Angabe).")
        front = "„Unfallschaden vorne“: laut Inserat nicht repariert."
        for weg, x in (("Grund", g_), ("Frage", f_), ("Unterlage", u_), ("Bericht", b_)):
            check(f"H6 gemischt {weg}: erzeugter Text ordnet je Schaden zu",
                  f"{heck} {front}" in x and not any(y in x for y in (
                      "je Schaden klären, welche", "was ist noch offen", "Reparaturstand unklar")), x)
        check("H7 gemischt: Fragen klären Heckumfang und Reparaturbedarf vorne", all(
            "as umfasste die Reparatur bei „Parkschaden hinten“, und welchen Reparaturbedarf gibt es bei "
            "„Unfallschaden vorne“?" in x for x in (g_, f_)))
        print("\n".join(f"   [{name}] BERICHT: {z}" for z in b_.splitlines() if "Schaden" in z or "schaden" in z))


# ══ I) Zuordnung bleibt offen bzw. folgt dem jeweiligen Satz ═════════════════
from app.bekannte_fakten import je_schaden  # noqa: E402
check("I1 zwei Schadenswörter in einem Satzteil -> nicht getrennt",
      je_schaden("Parkschaden hinten repariert und Unfallschaden vorne nicht repariert.") is None)
check("I2 „der Schaden“ nach zwei Schäden -> nicht zugeordnet",
      je_schaden("Parkschaden hinten repariert. Unfallschaden vorne. Der Schaden ist nicht repariert.") is None)
x = je_schaden("Parkschaden hinten repariert, Zahnriemen neu, Rechnung vorhanden. Unfallschaden vorne nicht repariert.")
check("I3 Rechnung nach fremdem Satzteil hängt an keinem Schaden",
      "dazu laut Inserat vorhanden" not in x["angaben"] and "keinem Schaden eindeutig zugeordnet" in x["angaben"])
x = je_schaden("Unfallschaden vorne noch nicht repariert. Parkschaden hinten repariert, keine Rechnung vorhanden.")
check("I4 umgekehrte Reihenfolge, fehlende Rechnung nur am Parkschaden",
      "„Unfallschaden vorne“: laut Inserat nicht repariert. „Parkschaden hinten“: laut Inserat repariert. "
      "Laut Inserat dazu nicht vorhanden: Rechnung." == x["angaben"], x["angaben"])

# ══ J) Schaden ohne Reparaturangabe neben einem reparierten bleibt erhalten ══
print("\n== J: KCR-12 — zweiter Schaden ohne Reparaturstand ==")
for nr, satz in enumerate(("Parkschaden hinten repariert, Rechnung vorhanden. Unfallschaden vorne.",
                           "Unfallschaden vorne. Parkschaden hinten repariert, Rechnung vorhanden.",
                           "Parkschaden hinten repariert, Rechnung vorhanden, Unfallschaden vorne."), 1):
    res = lauf(astra(beschreibung=satz, unfallfrei="nein"))
    ausgaben = {"Grund": grund(res), "Frage": unfallfrage(res), "Unterlage": unterlage(res),
                "Bericht": res.bericht or ""}
    heck = ("„Parkschaden hinten“: laut Inserat repariert. Rechnung dazu laut Inserat vorhanden "
            "(ungeprüfte Angabe).")
    front = "„Unfallschaden vorne“: Reparaturstand laut Inserat nicht genannt."
    for weg, x in ausgaben.items():
        if nr == 1 and weg != "Bericht":
            print(f"   [J {weg}] {x}")
        check(f"J1.{nr} {weg}: Frontschaden unbekannt, Heckschaden repariert mit Rechnung: {satz}",
              heck in x and front in x, x[:400])
        check(f"J2.{nr} {weg}: keine Reparatur und kein Beleg für vorne",
              "Zu „Unfallschaden vorne“ die genannten" not in x
              and "Reparatur bei „Unfallschaden vorne“" not in x)
    check(f"J3.{nr} Frage klärt, ob vorne überhaupt repariert wurde", all(
        "Unfallschaden vorne“ überhaupt repariert" in ausgaben[k] for k in ("Grund", "Frage")))
    check(f"J4.{nr} Status des Gesamtzitats ist nicht „ausgeführt“",
          schadens_status(schadensangabe(astra(beschreibung=satz)) or "") == "unklar"
          and "Unfallreparatur dokumentieren" not in ausgaben["Unterlage"])
for satz in ("Parkschaden repariert. Keine weiteren Schäden.", "Parkschaden repariert. Ansonsten schadenfrei.",
             "Parkschaden repariert. Ein Schadensgutachten liegt vor.",
             "Parkschaden repariert, keine weiteren Schäden bekannt.",
             "Parkschaden repariert. Nie in einen Unfall verwickelt."):
    z = schadensangabe(astra(beschreibung=satz)) or ""
    check(f"J5 kein zweiter Schaden aus Verneinung/Unterlage: {satz}",
          je_schaden(z) is None and schadens_status(z) == "ausgefuehrt", z)


# ══ K) KCR-12: Kürzungsgrenze, zwei Schäden ohne Reparaturangabe, „Unfallwagen“ ══
print("\n== K: KCR-12 — vier Ausgaben für die drei offenen Fälle ==")
from app.bekannte_fakten import _MAX_ZITAT  # noqa: E402
LANG = ("Parkschaden hinten links wurde 2024 in einer Fachwerkstatt fachgerecht repariert und dabei wurden der "
        "Stoßfänger hinten samt Halterung und Parksensor sowie die Seitenwand-Verkleidung und die Rückleuchte "
        "links und die Abdeckung der Anhängerkupplung erneuert und anschließend in Wagenfarbe nachlackiert und "
        "poliert, Rechnung vorhanden. Unfallschaden vorne noch nicht repariert.")
check("K0 Ausgangslage: der Frontschaden steht hinter der Zitatgrenze", LANG.index("Unfallschaden") > _MAX_ZITAT)


def k_ausgaben(satz):
    res = lauf(astra(beschreibung=satz, unfallfrei="nein"))
    return {"Grund": grund(res), "Frage": unfallfrage(res), "Unterlage": unterlage(res), "Bericht": res.bericht or ""}


heck_l = ("„Parkschaden hinten links“: laut Inserat repariert. Rechnung dazu laut Inserat vorhanden "
          "(ungeprüfte Angabe).")
front_o = "„Unfallschaden vorne“: laut Inserat nicht repariert."
a_ = k_ausgaben(LANG)
for weg, x in a_.items():
    print(f"   [LANG {weg}] {x[:700] if weg != 'Bericht' else ''}")
    check(f"K1 lang {weg}: Frontschaden trotz Kürzung erhalten, Rechnung nur beim Parkschaden",
          heck_l in x and front_o in x and "Zu „Unfallschaden vorne“ die genannten" not in x, x[:300])
check("K2 lang: sichtbares Zitat gekürzt, Frage klärt Heckumfang und Reparaturbedarf vorne",
      "…“" in a_["Frage"] and "Was umfasste die Reparatur bei „Parkschaden hinten links“, und welchen "
      "Reparaturbedarf gibt es bei „Unfallschaden vorne“?" in a_["Frage"])

a_ = k_ausgaben("Unfallschaden vorne. Parkschaden hinten.")
for weg, x in a_.items():
    print(f"   [ZWEI {weg}] {x[:500] if weg != 'Bericht' else ''}")
    check(f"K3 zwei Schäden ohne Reparaturangabe {weg}: beide erhalten, Status je Schaden nicht genannt",
          "„Unfallschaden vorne“: Reparaturstand laut Inserat nicht genannt." in x
          and "„Parkschaden hinten“: Reparaturstand laut Inserat nicht genannt." in x
          and "Reparatur bei" not in x and "Rechnung dazu laut Inserat vorhanden" not in x, x[:300])
check("K4 zwei Schäden: Frage klärt je Schaden, ob repariert wurde; Unterlage setzt keine Reparatur voraus",
      "Wurde „Unfallschaden vorne“ überhaupt repariert, und wurde „Parkschaden hinten“ überhaupt repariert?"
      in a_["Frage"] and a_["Unterlage"].startswith("Unterlagen zum Schaden zeigen lassen")
      and "Unfallreparatur dokumentieren" not in a_["Unterlage"])

a_ = k_ausgaben("Unfallwagen. Parkschaden hinten repariert, Rechnung vorhanden.")
for weg, x in a_.items():
    print(f"   [UNFALLWAGEN {weg}] {x[:400] if weg != 'Bericht' else ''}")
    check(f"K5 „Unfallwagen“ neben konkretem Parkschaden {weg}: kein eigener Einzelschaden",
          "„Unfallwagen“" not in x and "überhaupt repariert" not in x, x[:300])
check("K6 „Unfallwagen“: Parkschaden als reparierte Angabe mit ungeprüfter Rechnung",
      "Was umfasste die im Inserat genannte Reparatur" in a_["Frage"]
      and "Die genannten Unterlagen (Rechnung) zeigen lassen" in a_["Unterlage"]
      and "Schaden und Reparatur laut Inserat" in a_["Bericht"] and "Umfang der Reparatur klären." in a_["Grund"])
z_ = schadensangabe(astra(beschreibung="Unfallwagen, Frontschaden repariert. Parkschaden hinten nicht repariert."))
x_ = je_schaden(z_ or "")
check("K7 allgemeine Angabe im selben Satz bildet keine Gruppe: Front repariert, Heck offen",
      bool(x_) and x_["angaben"] == "„Frontschaden“: laut Inserat repariert. „Parkschaden hinten“: laut Inserat "
                                    "nicht repariert.", repr(x_ and x_["angaben"]))
check("K8 Gegenprobe: „Unfallwagen.“ allein -> allgemeine Texte zum unbekannten Reparaturstand",
      schadensangabe(astra(beschreibung="Unfallwagen.")) is None)

print(f"\nERGEBNIS: {'ALLE OK' if not FAILS else f'{len(FAILS)} FEHLER: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
