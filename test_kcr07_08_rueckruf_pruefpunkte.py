"""
KCR-07 / KCR-08 (Live-Runde 13.12.2026), mitgeprüft KCR-13 und UI-03.

  KCR-07 Golf VII 2017   Web-Rückruf „VW Golf 8: Rückruf für Software-Update“ mit „Das Baujahr 2017 liegt im genannten
                         Produktionszeitraum“ (Quelle: nur Golf 8, Auslieferung bis 11/2021, freiwillige Serviceaktion).
                         Bremspedal-Rückruf „aus dem Modelljahr 2020“ ohne Geltungsprüfung.
  KCR-07 Duster 2018 2WD Schaltgetriebe-Rückruf 15066R (Quelle: nur Duster 4x4, gebaut 19.06.–03.09.2024) samt zwei
                         Rückblick-Sätzen derselben Seite, je mit wortgleicher FIN-Frage.
  KCR-08 Duster          Zahnriemenfrage und -unterlage fehlen, weil die sechs fahrzeugbezogenen Plätze voll sind.
  KCR-08 Golf            DSG- und Ölservice-Frage nur unter „Allgemeine Prüfpunkte“.
  UI-03  Passat          Inseratangabe Zahnriemen/Wasserpumpe am DB-Wartungspunkt -> Kennzeichen `inseratangabe`.

Quellentexte:
  * ÖFFENTLICH  = Artikeltext der Seite, am 13.12.2026 im Browser gelesen (adac.de, auto-motor-und-sport.de). Der
                  tatsächliche Provider-Ausschnitt der Live-Läufe ist nicht gespeichert; geprüft wird die Regel am
                  vollständigen Artikeltext.
  * SYNTHETISCH = erfunden, belegt nur die Regel, keine Fahrzeugfakten.

    python scripts/test_isolated.py test_kcr07_08_rueckruf_pruefpunkte.py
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
check("0.4 noch kein App-Modul geladen", not any(m == "app" or m.startswith("app.") for m in sys.modules))
if FAILS:
    sys.exit(1)

from app import kaufcheck as kc  # noqa: E402
from app.models import KaufCheckRequest, KaufCheckResponse  # noqa: E402
from app.technical_research import FixtureTechnicalResearchProvider, recherchiere_technisch  # noqa: E402
from app import technical_research as tr  # noqa: E402


def t(url, titel, inhalt):
    return {"url": url, "title": titel, "content": inhalt}


ABGELEHNT: list[dict] = []
_orig_phase_fakten = tr.phase_fakten


def _phase_fakten_mit_protokoll(roh, ziel, identitaet, kategorien, abgelehnt, **kw):
    out = _orig_phase_fakten(roh, ziel, identitaet, kategorien, abgelehnt, **kw)
    ABGELEHNT.extend(abgelehnt)
    return out


tr.phase_fakten = _phase_fakten_mit_protokoll


async def _lauf(req, fixture=None, heute=dt.date(2026, 12, 13)):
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
    ABGELEHNT.clear()
    return asyncio.run(_lauf(req, fixture))


def _j(o) -> str:
    return json.dumps(o, ensure_ascii=False, default=lambda x: sorted(x) if isinstance(x, (set, frozenset)) else str(x))


def sichtbar(res) -> dict[str, str]:
    ka = res.kaufaktionen.model_dump() if res.kaufaktionen else {}
    return {
        "Risiken": _j([i.model_dump() for i in res.insights]),
        "Key Findings": _j([f.model_dump() for f in res.key_findings]),
        "Verkäuferfragen": _j(ka.get("verkaeuferfragen")),
        "Unterlagen": _j(ka.get("dokumente")),
        "Bericht": res.bericht or "",
    }


def liste(res, bereich: str, typ: str | None = None) -> list:
    b = getattr(res.kaufaktionen, bereich)
    if typ == "spezifisch":
        return list(b.fahrzeugspezifisch)
    if typ == "basis":
        return list(b.basis)
    return list(b.fahrzeugspezifisch) + list(b.basis)


def nirgends(res, muster: str) -> list[str]:
    """Ausgabepfade, in denen `muster` (Regex) vorkommt -- leer = nirgends."""
    return [k for k, v in sichtbar(res).items() if re.search(muster, v)]


def gruende(muster: str) -> set[str]:
    return {a.get("grund") for a in ABGELEHNT if re.search(muster, _j(a))}


# ── Quellen ──────────────────────────────────────────────────────────────────
# ÖFFENTLICH: https://www.adac.de/news/rueckruf-vw-golf/ (16.12.2021), Artikeltext
GOLF8_SERVICE = t(
    "https://www.adac.de/news/rueckruf-vw-golf/", "VW Golf 8: Rückruf für Software-Update | ADAC",
    "Rückruf VW Golf 8: Freiwilliges Software-Update. VW ruft in Deutschland rund 220.000 Fahrzeuge der Golf-8-Reihe "
    "in die Werkstätten. Der Grund sind Probleme bei den Software- und Elektronik-Features. Ein freiwilliges Update soll "
    "Abhilfe schaffen. VW bittet das neueste Modell seiner Golf-Baureihe zum Software-Update in die Werkstätten. Weil "
    "die künftig produzierten Fahrzeuge des Golf 8 neue Hardware- und Software-Elemente erhielten, sollten auch die "
    "bisher schon verkauften Exemplare die verbesserte Software bekommen, so ein VW-Sprecher. Rückruf ist freiwillige "
    "Serviceleistung. Dabei handelt es sich aber nicht um einen angeordneten Rückruf des Kraftfahrt-Bundesamts, sondern "
    "um eine freiwillige Servicemaßnahme. Die Kunden werden voraussichtlich Anfang 2022 angeschrieben. Laut "
    "Informationen des Fachmagazins \"Auto Motor und Sport\" sind in Deutschland rund 220.000 Fahrzeuge betroffen, die "
    "bis November 2021 ausgeliefert wurden. Golf 8: Probleme mit der Software. Der Golf 8 war im Jahr 2019 an den "
    "Start gegangen und hatte von Anfang an Probleme mit den gegenüber der Vorgängerversion deutlich ausgebauten "
    "Software- und Elektronik-Features.")
# ÖFFENTLICH: https://www.adac.de/news/vw-rueckruf-golf-tiguan-touran-t-roc/ (16.12.2020), Artikeltext
GOLF_BREMSPEDAL = t(
    "https://www.adac.de/news/vw-rueckruf-golf-tiguan-touran-t-roc/",
    "VW-Rückruf für Golf, Tiguan, Touran & T-Roc | ADAC",
    "Der deutsche Autohersteller VW muss wegen eines Problems an den Bremspedalen bundesweit knapp 17.600 Exemplare "
    "des Golf, Tiguan, Touran und T-Roc aus dem Modelljahr 2020 zurückrufen. Bisher keine Schäden oder Unfälle "
    "bekannt. Betroffen sind nur Automatikfahrzeuge. Die Platte des Bremspedals kann sich lösen. Der Grund für den "
    "Rückruf: Bei den Fahrzeugen Golf, Tiguan, Touran und T-Roc kann sich laut Kraftfahrt-Bundesamt (KBA) die Platte "
    "des Bremspedals unter bestimmten Umständen verformen und sogar lösen. Eine fehlerhafte Schweißverbindung sei die "
    "Ursache dafür. Gegebenenfalls muss das komplette Bremspedal ausgetauscht werden. Hiervon betroffen sind nur "
    "Automatikfahrzeuge.")
# ÖFFENTLICH: https://www.auto-motor-und-sport.de/verkehr/dacia-duster-rueckruf-abs-und-esp-systeme-koennten-ausfallen/
DUSTER_4X4 = t(
    "https://www.auto-motor-und-sport.de/verkehr/dacia-duster-rueckruf-abs-und-esp-systeme-koennten-ausfallen/",
    "Dacia Duster Rückruf: ABS- und ESP-Systeme könnten ausfallen",
    "Dacia ruft weltweit mehrere tausend Duster zurück in die Werkstatt, weil das ABS-System versagen könnte. "
    "Besonders die Allradversion des Duster 4x4 erfreut sich großer Beliebtheit. Doch nun muss der Hersteller Dacia "
    "einen Rückruf für rund 3.000 Fahrzeuge der Modellreihe Duster 4x4 veranlassen. Der Grund: Ein technisches "
    "Problem, das zu Ausfällen der sicherheitsrelevanten ABS- und ESP-Systeme führen kann. Betroffen sind Dacia "
    "Duster 4x4-Modelle, die zwischen dem 19. Juni und dem 3. September 2024 mit Schaltgetriebe (TL8, 6 Gänge) "
    "produziert wurden. Es geht um den hinteren ABS-Kabelstrang, der an der Reifenflanke scheuern kann. Dacia wird "
    "nun in autorisierten Werkstätten überprüfen, ob der ABS-Kabelstrang korrekt befestigt ist. Dieser Rückruf "
    "betrifft ausschließlich Fahrzeuge mit dem 6-Gang-Schaltgetriebe und ist mit dem Referenzcode 15066R beim "
    "Kraftfahrt-Bundesamt (KBA) gemeldet. Betroffene Fahrzeuge: Dacia Duster 4x4 mit Schaltgetriebe, Bauzeitraum "
    "19. Juni und dem 3. September 2024 (weltweit 3.000 Fahrzeuge, in Deutschland 1.250 Autos). Der Dacia Duster hat "
    "in der Vergangenheit bereits mit anderen Rückrufen von sich reden gemacht. So gab es etwa im Jahr 2022 eine "
    "Rückrufaktion, bei der Probleme mit der Elektrik und der Bremsanlage behoben wurden. Auch kleinere Mängel an der "
    "Fahrzeugbeleuchtung und fehlerhafte Airbag-Sensoren führten in der Vergangenheit zu Beeinträchtigungen und "
    "Rückrufen.")

# SYNTHETISCH: Identitätsquellen (wie in test_kcr_live_befunde_1112.py)
GOLF_ID = [
    t("https://www.autozeitung.de/vw-golf-7-gebrauchtwagen", "VW Golf 7 Gebrauchtwagen-Check",
      "Der VW Golf 7 mit 1.4 TSI und 125 PS ist ein Benziner. Der VW Golf 1.4 TSI leistet 125 PS."),
    t("https://www.auto-motor-und-sport.de/vw-golf-vii-1-4-tsi", "VW Golf VII 1.4 TSI im Test",
      "Der VW Golf VII 1.4 TSI mit 125 PS fährt mit Benzin. Der VW Golf 1.4 TSI hat 125 PS."),
]
GOLF8_ID = [
    t("https://www.autozeitung.de/vw-golf-8-test", "VW Golf 8 1.5 TSI im Test",
      "Der VW Golf 8 mit 1.5 TSI und 130 PS ist ein Benziner. Der VW Golf 1.5 TSI leistet 130 PS."),
    t("https://www.auto-motor-und-sport.de/vw-golf-viii-1-5-tsi", "VW Golf VIII 1.5 TSI im Test",
      "Der VW Golf VIII 1.5 TSI mit 130 PS fährt mit Benzin. Der VW Golf 1.5 TSI hat 130 PS."),
]
DUSTER_ID = [
    t(f"https://{d}/dacia-duster-1-5-dci", "Dacia Duster 1.5 dCi im Test",
      "Der Dacia Duster 1.5 dCi 115 PS Diesel: der Dacia Duster 1.5 dCi leistet 115 PS.")
    for d in ("www.auto-data.net", "www.autozeitung.de", "www.auto-motor-und-sport.de")
]
DUSTER24_ID = [
    t(f"https://{d}/dacia-duster-tce-130-4x4", "Dacia Duster TCe 130 4x4 im Test",
      "Der Dacia Duster TCe 130 mit 130 PS ist ein Benziner. Der Dacia Duster TCe 130 leistet 130 PS.")
    for d in ("www.auto-data.net", "www.autozeitung.de", "www.auto-motor-und-sport.de")
]

GOLF_TEXT = ("VW Golf VII mit 1.4 TSI, 125 PS und DSG, 63.500 km. Ein Vorbesitzer. Ein Parkrempler hinten wurde 2025 in "
             "einer Werkstatt repariert, Rechnung und Fotos sind vorhanden. Serviceheft und Wartungsrechnungen sind "
             "vollständig. Letzter Ölservice bei 61.000 km. HU bis November 2028.")
DUSTER_TEXT = ("Dacia Duster, 1.5 dCi mit 115 PS und Schaltgetriebe, 85.000 km. Ein Vorbesitzer, laut Inserat "
               "unfallfrei. Öl- und Filterwechsel bei 81.000 km sind per Rechnung belegt. Für frühere Wartungen liegen "
               "nur einzelne Belege vor. Ein Nachweis zum Zahnriemenwechsel liegt nicht vor. An der Beifahrertür ist "
               "ein kleiner Kratzer. HU bis Mai 2028.")


def golf(**kw):
    base = dict(marke="Volkswagen", modell="Golf", baujahr=2017, kilometerstand=63500,
                motor="1.4 TSI, Frontantrieb", kraftstoff="benzin", leistung_ps=125, getriebe="automatik",
                ausstattung=["Sitzheizung", "Einparkhilfe vorn und hinten", "Klimaautomatik", "Bluetooth", "Tempomat"],
                preis_eur=12550, beschreibung=GOLF_TEXT, unfallfrei="nein", vorbesitzer=1,
                tuev_bis="11/2028", verkaeuferart="haendler", servicehistorie="vollstaendig_angegeben")
    base.update(kw)
    return KaufCheckRequest(**base)


def duster(**kw):
    base = dict(marke="Dacia", modell="Duster", baujahr=2018, kilometerstand=85000,
                motor="1.5 dCi 115 PS, Frontantrieb", kraftstoff="diesel", leistung_ps=115, getriebe="manuell",
                ausstattung=["Klimaanlage", "Navigation", "Rückfahrkamera", "Tempomat", "Bluetooth"],
                preis_eur=11900, beschreibung=DUSTER_TEXT, unfallfrei="ja", vorbesitzer=1,
                tuev_bis="05/2028", verkaeuferart="privat", servicehistorie="teilweise")
    base.update(kw)
    return KaufCheckRequest(**base)


def web_rueckrufe(res) -> list:
    return [i for i in res.insights if i.kategorie == "web_rueckruf"]


# ══ A) KCR-07 Golf VII 2017 ══════════════════════════════════════════════════
print("\n== A: KCR-07 Golf VII 2017 — Golf-8-Serviceaktion und Bremspedal Modelljahr 2020 ==")
rg = lauf(golf(), {"identitaet": GOLF_ID, "rueckruf": [GOLF8_SERVICE, GOLF_BREMSPEDAL]})
check("A1 Golf-8-Aktion erscheint in keinem Ausgabepfad (Risiken, Key Findings, Fragen, Unterlagen, Bericht)",
      not nirgends(rg, r"Golf 8|Software-Update"), str(nirgends(rg, r"Golf 8|Software-Update")))
check("A2 Kein „liegt im genannten Produktionszeitraum“ für Baujahr 2017",
      not nirgends(rg, r"liegt im genannten Produktionszeitraum"))
check("A3 Grund der Ablehnung: andere Generation (Titel „Golf 8“ gegen Golf VII)",
      "andere_generation" in gruende(r"rueckruf-vw-golf/"), str(gruende(r"rueckruf-vw-golf/")))
check("A4 Bremspedal-Aktion Modelljahr 2020 erscheint in keinem Ausgabepfad",
      not nirgends(rg, r"Bremspedalen|Platte des Bremspedals|17\.600"), str(nirgends(rg, r"Bremspedalen|Platte des Bremspedals|17\.600")))
check("A5 Grund der Ablehnung: Baujahr außerhalb des Modelljahrs",
      bool(gruende(r"vw-rueckruf-golf-tiguan") & {"baujahr_ausserhalb_modelljahr"}),
      str(gruende(r"vw-rueckruf-golf-tiguan")))
check("A6 Keine Web-Rückrufzeile im Golf-Lauf", not web_rueckrufe(rg), str([i.titel for i in web_rueckrufe(rg)]))
spez_vf = " ".join(a.titel for a in liste(rg, "verkaeuferfragen", "spezifisch"))
check("A7 KCR-08 Golf: DSG-Frage steht bei den fahrzeugbezogenen Verkäuferfragen", "DSG" in spez_vf, spez_vf)
check("A8 KCR-08 Golf: Ölservice-Frage 61.000 km steht bei den fahrzeugbezogenen Verkäuferfragen",
      "61.000 km (Ölservice)" in spez_vf, spez_vf)

print("\n== A-G: Gegenproben Golf ==")
# Golf VIII 2021 (2020 liegt in der DB noch im Golf-VII-Zeitraum 2012–2020): dieselbe Seite passt zur Generation -> sichtbar, als freiwillige Serviceaktion gekennzeichnet.
rg8 = lauf(golf(baujahr=2021, motor="1.5 TSI, Frontantrieb", leistung_ps=130, getriebe="manuell",
                beschreibung="VW Golf 8 mit 1.5 TSI, 130 PS, Schaltgetriebe, 40.000 km."),
           {"identitaet": GOLF8_ID, "rueckruf": [GOLF8_SERVICE]})
w8 = [i for i in web_rueckrufe(rg8) if "Software" in (i.titel + i.beschreibung)]
s8 = sichtbar(rg8)
check("AG1 Golf VIII 2021: Golf-8-Aktion bleibt sichtbar", len(w8) == 1, str([i.titel for i in web_rueckrufe(rg8)]))
check("AG2 … als freiwillige Serviceaktion gekennzeichnet (Titel und Beschreibung)",
      bool(w8) and w8[0].titel.startswith("Serviceaktion") and "kein behördlich angeordneter Rückruf" in w8[0].beschreibung,
      w8[0].titel + " | " + w8[0].beschreibung if w8 else "")
check("AG3 … Verkäuferfrage nennt die Serviceaktion, nicht „Rückrufaktion“",
      "freiwilligen Serviceaktion" in s8["Verkäuferfragen"] and "gemeldeten Rückrufaktion betroffen" not in s8["Verkäuferfragen"])
check("AG4 … Auslieferungszeitraum wird nicht als Produktionszeitraum ausgegeben",
      "Produktionszeitraum" not in s8["Risiken"] + s8["Verkäuferfragen"] + s8["Bericht"])
check("AG5 … FIN-Betroffenheit offen, Durchführung nur „falls betroffen“",
      "Ob dieses Fahrzeug betroffen ist, ist offen" in s8["Verkäuferfragen"] and "falls betroffen" in s8["Verkäuferfragen"])
# Golf 2019 mit Automatik: Modelljahr 2020 kann 2019 gebaut sein -> offen, nicht ausgeschlossen, nicht bestätigt.
rg19 = lauf(golf(baujahr=2019), {"identitaet": GOLF_ID, "rueckruf": [GOLF_BREMSPEDAL]})
w19 = [i for i in web_rueckrufe(rg19) if "Bremspedal" in i.titel + i.beschreibung]
check("AG6 Golf 2019 Automatik: Bremspedal-Aktion sichtbar, Zugehörigkeit zum Modelljahr 2020 offen",
      len(w19) == 1 and "Modelljahr 2020" in w19[0].beschreibung and "nicht belegt" in w19[0].beschreibung
      and w19[0].applicability != "vehicle_possible",
      w19[0].beschreibung if w19 else str([i.titel for i in web_rueckrufe(rg19)]))
rg20 = lauf(golf(baujahr=2020), {"identitaet": GOLF_ID, "rueckruf": [GOLF_BREMSPEDAL]})
w20 = [i for i in web_rueckrufe(rg20) if "Bremspedal" in i.titel + i.beschreibung]
check("AG7 Golf 2020 Automatik: sichtbar, Baujahr ist kein Modelljahr -> Zugehörigkeit offen, FIN-Prüfung",
      len(w20) == 1 and "nicht belegt" in w20[0].beschreibung
      and "Ob dieses Fahrzeug betroffen ist, ist offen" in sichtbar(rg20)["Verkäuferfragen"],
      w20[0].beschreibung if w20 else "")

# ══ B) KCR-07 Duster 2018 2WD ════════════════════════════════════════════════
print("\n== B: KCR-07 Duster 2018 Frontantrieb — 4x4-Aktion aus 2024 ==")
rd = lauf(duster(), {"identitaet": DUSTER_ID, "rueckruf": [DUSTER_4X4]})
check("B1 15066R / Schaltgetriebe-Aktion erscheint in keinem Ausgabepfad",
      not nirgends(rd, r"15066R|Gang-Schaltgetriebe"), str(nirgends(rd, r"15066R|Gang-Schaltgetriebe")))
check("B2 Rückblick-Sätze derselben Seite (Bremsanlage, Airbag-Sensoren) erscheinen nicht als Rückruf",
      not nirgends(rd, r"Webrecherche \((?:Bremsanlage|Airbag-Sensoren)\)"))
check("B3 Grund: Produktionszeitraum des Artikels (2024) schließt Baujahr 2018 aus",
      "baujahr_ausserhalb_artikel" in gruende(r"dacia-duster-rueckruf"), str(gruende(r"dacia-duster-rueckruf")))
check("B4 Keine Web-Rückrufzeile im Duster-Lauf", not web_rueckrufe(rd), str([i.titel for i in web_rueckrufe(rd)]))
sd = sichtbar(rd)
check("B5 KCR-08: Zahnriemenfrage in den Verkäuferfragen", "Wurde der Zahnriemen schon gewechselt" in sd["Verkäuferfragen"])
check("B6 KCR-08: Zahnriemen-Unterlage in den Unterlagen", "Zahnriemen" in sd["Unterlagen"])

print("\n== B-G: Gegenproben Duster ==")
rd24 = lauf(duster(baujahr=2024, motor="TCe 130, Allrad 4x4", kraftstoff="benzin", leistung_ps=130,
                   kilometerstand=20000, beschreibung="Dacia Duster TCe 130 4x4, Schaltgetriebe, 20.000 km."),
            {"identitaet": DUSTER24_ID, "rueckruf": [DUSTER_4X4]})
w24 = [i for i in web_rueckrufe(rd24) if "15066R" in i.beschreibung]
s24 = sichtbar(rd24)
check("BG1 Duster 2024 4x4 Schaltgetriebe: 15066R sichtbar", len(w24) == 1, str([i.titel for i in web_rueckrufe(rd24)]))
check("BG2 … FIN-Betroffenheit offen, Durchführung nur „falls betroffen“, kein „betrifft dieses Fahrzeug“",
      "Ob dieses Fahrzeug betroffen ist, ist offen" in s24["Verkäuferfragen"] and "falls betroffen" in s24["Verkäuferfragen"]
      and not re.search(r"(?i)dieses Fahrzeug ist betroffen", s24["Verkäuferfragen"] + s24["Bericht"]))
DUSTER24_FRONT = dict(baujahr=2024, motor="TCe 130, Frontantrieb", kraftstoff="benzin", leistung_ps=130,
                      kilometerstand=20000, beschreibung="Dacia Duster TCe 130, Frontantrieb, Schaltgetriebe.")
rd24f = lauf(duster(**DUSTER24_FRONT), {"identitaet": DUSTER24_ID, "rueckruf": [DUSTER_4X4]})
w24f = [i for i in web_rueckrufe(rd24f) if "15066R" in i.beschreibung]
s24f = sichtbar(rd24f)
check("BG3 Duster 2024, Frontantrieb NUR laut Inserat/Formular: 4x4-Aktion bleibt sichtbar, Anwendbarkeit offen",
      len(w24f) == 1 and w24f[0].applicability == "unclear" and bool(getattr(w24f[0], "variantenkonflikt", None)),
      str([(i.titel, i.applicability, getattr(i, "variantenkonflikt", None)) for i in web_rueckrufe(rd24f)]))
check("BG3b … Konflikt ist in Risiko, Frage und Unterlage benannt",
      bool(w24f) and "widerspricht der Angabe" in w24f[0].beschreibung
      and "widerspricht der Angabe" in s24f["Verkäuferfragen"] and "widerspricht der Angabe" in s24f["Unterlagen"]
      and "Allradantrieb" in getattr(w24f[0], "variantenkonflikt", None),
      str({"beschreibung": w24f[0].beschreibung[-260:] if w24f else "", "konflikt": getattr(w24f[0], "variantenkonflikt", None) if w24f else "",
           "frage": "widerspricht der Angabe" in s24f["Verkäuferfragen"],
           "unterlage": "widerspricht der Angabe" in s24f["Unterlagen"]}))
check("BG3c … Geltungsbereich, FIN-Betroffenheit und Durchführung bleiben getrennt",
      "Ob dieses Fahrzeug betroffen ist, ist offen" in s24f["Verkäuferfragen"] and "falls betroffen" in s24f["Verkäuferfragen"]
      and "Zuerst die verbaute Variante klären" in s24f["Verkäuferfragen"])

# SIMULIERT (internes Merkmal, heute über kein Eingabefeld erreichbar): Antrieb am Fahrzeug belegt (FIN).
from app.vehicle_identity import VehicleIdentity  # noqa: E402
_orig_apply = VehicleIdentity.apply_web_evidence


def _mit_fin_antrieb(self, web):
    out = _orig_apply(self, web)
    fe = (self.field_evidence or {}).setdefault("drivetrain", {})
    fe["confirmed_by"] = list(fe.get("confirmed_by") or []) + ["fin"]
    return out


VehicleIdentity.apply_web_evidence = _mit_fin_antrieb
try:
    rd24b = lauf(duster(**DUSTER24_FRONT), {"identitaet": DUSTER24_ID, "rueckruf": [DUSTER_4X4]})
finally:
    VehicleIdentity.apply_web_evidence = _orig_apply
check("BG3d Frontantrieb am Fahrzeug belegt (FIN, simuliert): 4x4-Aktion entfällt endgültig",
      not [i for i in web_rueckrufe(rd24b) if "15066R" in i.beschreibung]
      and not nirgends(rd24b, r"15066R"), str([i.titel for i in web_rueckrufe(rd24b)]))
rd24u = lauf(duster(baujahr=2024, motor="TCe 130", kraftstoff="benzin", leistung_ps=130, kilometerstand=20000,
                    beschreibung="Dacia Duster TCe 130, Schaltgetriebe."),
             {"identitaet": DUSTER24_ID, "rueckruf": [DUSTER_4X4]})
w24u = [i for i in web_rueckrufe(rd24u) if "15066R" in i.beschreibung]
check("BG4 Duster 2024 ohne Antriebsangabe: Aktion sichtbar, kein Konflikt behauptet",
      len(w24u) == 1 and not getattr(w24u[0], "variantenkonflikt", None), str([(i.titel, getattr(i, "variantenkonflikt", None)) for i in web_rueckrufe(rd24u)]))
rd18u = lauf(duster(motor="1.5 dCi 115 PS", beschreibung=DUSTER_TEXT), {"identitaet": DUSTER_ID, "rueckruf": [DUSTER_4X4]})
check("BG5 Datumswiderspruch separat: Duster 2018 ohne Antriebsangabe -> 2024er-Aktion entfällt (Produktionsfenster)",
      not nirgends(rd18u, r"15066R|Gang-Schaltgetriebe") and "baujahr_ausserhalb_artikel" in gruende(r"dacia-duster-rueckruf"),
      str(gruende(r"dacia-duster-rueckruf")))

# ══ B2) Zwei Aktionen und ein Rückblick in EINEM Artikel ═════════════════════
print("\n== B2: Geltung je Aktion — zwei Aktionen mit eigenem Fenster und ein bloßer Rückblick ==")
# SYNTHETISCH
ZWEI = t("https://www.auto-motor-und-sport.de/verkehr/dacia-duster-zwei-rueckrufe", "Dacia Duster: zwei Rückrufe",
         "Der Rückruf für den Dacia Duster betrifft die Kraftstoffleitung, Referenzcode 31111R: betroffen sind Fahrzeuge "
         "der Baujahre 2017 bis 2019. Ein zweiter Rückruf für den Dacia Duster betrifft das Lenkgetriebe, Referenzcode "
         "32222R. Betroffen sind hier Fahrzeuge der Baujahre 2021 bis 2023. In der Vergangenheit gab es bereits einen "
         "Rückruf wegen der Airbag-Sensoren.")
for bj, sichtbar_ref, weg_ref in ((2018, "31111R", "32222R"), (2022, "32222R", "31111R")):
    rz = lauf(duster(baujahr=bj), {"identitaet": DUSTER_ID, "rueckruf": [ZWEI]})
    wz = web_rueckrufe(rz)
    da = [i for i in wz if sichtbar_ref in i.beschreibung]
    check(f"B2.{bj}a Aktion {sichtbar_ref} (eigenes Fenster deckt {bj}) sichtbar, Fenster genannt",
          len(da) == 1 and da[0].applicability == "vehicle_possible", str([(i.titel, i.applicability) for i in wz]))
    check(f"B2.{bj}b Aktion {weg_ref} (eigenes Fenster schließt {bj} aus) entfällt -- kein fremdes Fenster bestätigt sie",
          not [i for i in wz if weg_ref in i.beschreibung] and not nirgends(rz, weg_ref), str([i.titel for i in wz]))
    check(f"B2.{bj}c Rückblick (Airbag-Sensoren) erzeugt keinen Rückrufpunkt",
          not nirgends(rz, r"Airbag-Sensoren") and "rueckruf_rueckblick_ohne_aktionsbeleg" in gruende(r"zwei-rueckrufe"),
          str(gruende(r"zwei-rueckrufe")))

# ══ C) Duplikate und getrennte Kampagnen ═════════════════════════════════════
print("\n== C: echte Duplikate zusammenführen, getrennte Kampagnen getrennt halten ==")
# SYNTHETISCH: dieselbe Kampagne auf zwei Seiten, eine zweite Kampagne zum selben Bauteil.
def _rr(url, titel, bauteil, ref, von, bis):
    return t(url, titel, f"Der Rückruf für den Dacia Duster betrifft die {bauteil}, Referenzcode {ref}: betroffen sind "
                         f"Fahrzeuge der Baujahre {von} bis {bis}.")


K1_A = _rr("https://www.adac.de/news/rueckruf-dacia-duster-kraftstoffleitung", "Dacia Duster: Rückruf Kraftstoffleitung",
           "Kraftstoffleitung", "11111R", 2017, 2019)
K1_B = _rr("https://www.auto-motor-und-sport.de/verkehr/dacia-duster-rueckruf-kraftstoffleitung", "Dacia Duster Meldung",
           "Kraftstoffleitung", "11111R", 2017, 2019)
K2 = _rr("https://www.autobild.de/artikel/dacia-duster-rueckruf-kraftstoffleitung-halter", "Dacia Duster: zweiter Rückruf",
         "Kraftstoffleitung", "22222R", 2018, 2020)
rc = lauf(duster(), {"identitaet": DUSTER_ID, "rueckruf": [K1_A, K1_B, K2]})
wc = web_rueckrufe(rc)
k1 = [i for i in wc if "11111R" in i.beschreibung]
k2 = [i for i in wc if "22222R" in i.beschreibung]
check("C1 Dieselbe Kampagne (11111R) von zwei Seiten -> EIN Eintrag mit beiden Belegen",
      len(k1) == 1 and len({q.url for q in k1[0].quellen}) == 2, str([(i.titel, [q.url for q in i.quellen]) for i in wc]))
check("C2 Zweite Kampagne (22222R) zum selben Bauteil bleibt ein eigener Eintrag", len(k2) == 1 and k1 != k2,
      str([i.titel for i in wc]))
fragen_c = [a for a in liste(rc, "verkaeuferfragen") if a.kategorie == "web_rueckruf"]
titel_c = [a.titel for a in fragen_c]
check("C3 Je Kampagne eine eigene Verkäuferfrage, Titel unterscheidbar", len(fragen_c) == 2 and len(set(titel_c)) == 2,
      str(titel_c))
check("C4 Jede Frage trägt genau ihren Beleg", sorted(len(a.evidence_ids) for a in fragen_c) == [1, 1]
      and {a.evidence_ids[0] for a in fragen_c} == {i.id for i in k1 + k2}, str([a.evidence_ids for a in fragen_c]))

# ══ D) KCR-08 volle Liste mit passenden Rückrufen ════════════════════════════
print("\n== D: KCR-08 Duster — Zahnriemen bei voller Liste mit passenden Rückrufen ==")
# SYNTHETISCH: sechs passende Kampagnen (Baujahr 2018 im Fenster, eigene Referenz, eigenes Bauteil).
_BAUTEILE = ["Kraftstoffleitung", "Lenkgetriebe", "Bremsleitung", "Sicherheitsgurt", "Scheinwerfer", "Kabelbaum",
             "Wasserpumpe", "Gurtstraffer", "Türschloss", "Motorhaube", "Lenksäule"]
VOLL = [_rr(f"https://www.adac.de/news/rueckruf-dacia-duster-{n}", f"Dacia Duster Rückruf {b}", b, f"{n}0000R", 2017, 2019)
        for n, b in enumerate(_BAUTEILE, start=3)]
# Die Webrecherche liefert höchstens MAX_FAKTEN_JE_KATEGORIE Rückrufe; ein Web-Schwachstellenpunkt (Rang über der
# Inseratangabe) füllt den sechsten Platz. SYNTHETISCH.
SCHWACH = [t(f"https://{d}/dacia-duster-gebrauchtwagen-schwachstellen", f"Dacia Duster Gebrauchtwagen: Schwachstellen {d}",
             "Beim Dacia Duster ist die Kupplung ein bekannter Schwachpunkt: bei vielen Fahrzeugen verschleißt die "
             "Kupplung auffällig früh.") for d in ("www.adac.de", "www.autobild.de")]
rv = lauf(duster(), {"identitaet": DUSTER_ID, "rueckruf": VOLL, "schwachstelle": SCHWACH})
wv = web_rueckrufe(rv)
vf_alle = liste(rv, "verkaeuferfragen")
dok_alle = liste(rv, "dokumente")
spez_v = liste(rv, "verkaeuferfragen", "spezifisch")
check("D0 Ausgangslage: fünf passende Rückrufe, alle sechs Einzelplätze belegt, Zahnriemen nicht darunter",
      len(wv) >= 5 and len(spez_v) == 6 and not any("Zahnriemen" in a.titel for a in spez_v),
      f"{len(wv)} / {[a.kategorie for a in spez_v]}")
zr_f = [a for a in vf_alle if "Zahnriemen" in a.titel]
zr_d = [a for a in dok_alle if "Zahnriemen" in a.titel + a.aktion]
check("D1 Zahnriemenfrage bleibt erreichbar (Verkäuferfragen)", len(zr_f) == 1, str([a.titel for a in vf_alle][:12]))
check("D2 Zahnriemen-Unterlage bleibt erreichbar (Unterlagen)", len(zr_d) >= 1)
check("D3 … als fahrzeugbezogener Punkt erkennbar (kein allgemeiner Katalogpunkt)",
      bool(zr_f) and zr_f[0].kategorie == "inserat" and bool(zr_d) and zr_d[0].kategorie == "inserat",
      str([(a.typ, a.kategorie) for a in zr_f + zr_d]))
check("D4 Durchführung und Fälligkeit bleiben offen",
      bool(zr_f) and not re.search(r"(?i)überfällig|ist fällig|fällig bei|fällig ab", zr_f[0].titel + zr_f[0].aktion))
ids_vf = {e for a in vf_alle for e in a.evidence_ids}
ids_dok = {e for a in dok_alle for e in a.evidence_ids}
check("D5 Jeder passende Rückruf bleibt in den Verkäuferfragen erreichbar", all(i.id in ids_vf for i in wv),
      str([i.id for i in wv if i.id not in ids_vf]))
check("D6 Jeder passende Rückruf bleibt in den Unterlagen erreichbar", all(i.id in ids_dok for i in wv),
      str([i.id for i in wv if i.id not in ids_dok]))
check("D7 Sechserlimit der Einzelaktionen unverändert",
      len(liste(rv, "verkaeuferfragen", "spezifisch")) <= 6 and len(liste(rv, "dokumente", "spezifisch")) <= 6)

# ══ E) UI-03 Passat: Inseratangabe am DB-Wartungspunkt ═══════════════════════
print("\n== E: UI-03 Passat — Inseratangabe am DB-Wartungspunkt gekennzeichnet ==")
PASSAT_TEXT = (
    "Rost siehe Fotos\nZahnriemen und Wasserpumpe wurden bei 178.000 km gewechselt\n\n"
    "Sonderausstattung:\nAudiosystem RCD 310 (Radio/CD-Player), Klimaautomatik, LM-Felgen 7,5x17 (Le Mans), "
    "Metallic-Lackierung, Multifunktionsanzeige Plus, Schutztuch Stoßfänger hinten\n\n"
    "Weitere Ausstattung:\nMotor 2,0 Ltr. - 103 kW TDI, Nichtraucher-Paket, Regensensor\n\n"
    "Fahrzeughistorie laut Inserat: Erstzulassung 04/2009, Fahrzeughalter 2, Scheckheftgepflegt: Ja, "
    "Nichtraucherfahrzeug: Ja, HU 07/2026, Länderversion Deutsche Ausführung.")
rp = lauf(KaufCheckRequest(marke="Volkswagen", modell="Passat", baujahr=2009, kilometerstand=235000,
                           motor="2.0 TDI 140 PS", kraftstoff="diesel", leistung_ps=140, getriebe="manuell",
                           preis_eur=2500, beschreibung=PASSAT_TEXT, unfallfrei="unbekannt",
                           tuev_bis="07/2026", verkaeuferart="haendler", servicehistorie="vollstaendig_angegeben"))
zr = [a for a in liste(rp, "verkaeuferfragen") + liste(rp, "dokumente") if "178.000 km" in a.titel + a.aktion
      and "Zahnriemen" in a.titel + a.aktion and a.typ == "fahrzeugspezifisch"]
check("E1 Passat: Zahnriemen-Angabe 178.000 km als fahrzeugbezogener Punkt vorhanden", bool(zr))
check("E2 … Punkte mit Inseratangabe tragen das Kennzeichen `inseratangabe`",
      bool(zr) and all(getattr(a, "inseratangabe", False) for a in zr), str([(a.id, a.kategorie) for a in zr]))
andere = [a for a in liste(rp, "verkaeuferfragen", "spezifisch") if "178.000" not in a.titel + a.aktion
          and a.kategorie != "inserat"]
check("E3 … reine Datenbankpunkte ohne Inseratangabe bleiben ohne Kennzeichen",
      all(not getattr(a, "inseratangabe", False) for a in andere), str([a.id for a in andere]))

# ══ F) Serviceaktion vs. Sicherheitsrückruf: Wirkung auf Empfehlung ══════════
print("\n== F: freiwillige Serviceaktion allein verschärft nichts; Sicherheitsrückruf bleibt Rückruf ==")
G8 = dict(baujahr=2021, motor="1.5 TSI, Frontantrieb", leistung_ps=130, getriebe="manuell",
          beschreibung="VW Golf 8 mit 1.5 TSI, 130 PS, Schaltgetriebe, 40.000 km.")
# SYNTHETISCH: echter Sicherheitsrückruf mit Kennung und passendem Produktionsfenster
G8_SICHERHEIT = t("https://www.adac.de/news/rueckruf-vw-golf-8-airbag", "VW Golf 8: Rückruf wegen Airbag",
                  "Der Rückruf für den VW Golf betrifft den Fahrerairbag, Referenzcode 77777R: betroffen sind "
                  "Fahrzeuge der Baujahre 2020 bis 2022.")
r_ohne = lauf(golf(**G8), {"identitaet": GOLF8_ID, "rueckruf": []})
r_serv = lauf(golf(**G8), {"identitaet": GOLF8_ID, "rueckruf": [GOLF8_SERVICE]})
r_sich = lauf(golf(**G8), {"identitaet": GOLF8_ID, "rueckruf": [G8_SICHERHEIT]})
kf = lambda r: [(k.stufe, k.titel) for k in r.key_findings if k.kategorie == "rueckruf"]  # noqa: E731
print("  Empfehlung ohne/Service/Sicherheit:", r_ohne.empfehlung, "/", r_serv.empfehlung, "/", r_sich.empfehlung)
print("  Key Findings Service:", kf(r_serv), " Sicherheit:", kf(r_sich))
check("F1 Serviceaktion allein ändert die Empfehlung nicht (gleich wie ohne Web-Aktion)",
      r_serv.empfehlung == r_ohne.empfehlung, f"{r_ohne.empfehlung} -> {r_serv.empfehlung}")
sid = [i.id for i in web_rueckrufe(r_serv) if getattr(i, "aktionsart", None) == "serviceaktion"]
rid = [i.id for i in web_rueckrufe(r_sich) if "77777R" in i.beschreibung]
warn = lambda r: {e for k in r.key_findings if k.kategorie == "rueckruf" and k.stufe == "warnung" for e in k.evidence_ids}  # noqa: E731
info = lambda r: [k for k in r.key_findings if k.kategorie == "rueckruf" and k.stufe != "warnung"]  # noqa: E731
check("F2 Serviceaktion zählt nicht unter „Rückrufe zu prüfen“ (Warnstufe), eigener Hinweis",
      len(sid) == 1 and sid[0] not in warn(r_serv)
      and any(sid[0] in k.evidence_ids and "freiwillige Serviceaktion" in k.titel for k in info(r_serv)), str(kf(r_serv)))
check("F3 Sicherheitsrückruf zählt unter „Rückrufe zu prüfen“ (Warnstufe)",
      len(rid) == 1 and rid[0] in warn(r_sich), str(kf(r_sich)))
sv = [a for a in liste(r_serv, "verkaeuferfragen") if "Serviceaktion" in a.titel]
sr = [a for a in liste(r_sich, "verkaeuferfragen") if "77777R" in a.titel]
check("F4 Serviceaktion: eigene Kategorie und niedrigerer Rang als ein Sicherheitsrückruf",
      len(sv) == 1 and len(sr) == 1 and sv[0].kategorie == "web_serviceaktion" and sr[0].kategorie == "web_rueckruf"
      and sv[0].rang < sr[0].rang, str([(a.kategorie, a.rang) for a in sv + sr]))
check("F5 Web-Belege heben die Empfehlung deterministisch nicht (Floor nur für KBA-Rückrufe): Sicherheitsfall wie ohne",
      r_sich.empfehlung == r_ohne.empfehlung, f"{r_ohne.empfehlung} -> {r_sich.empfehlung}")

# ══ G) Titelzeile und konkrete Aktion desselben Artikels zählen einmal ════════
print("\n== G: Schlagzeile fasst die konkrete Aktion zusammen ==")
# SYNTHETISCH
_KERN = ("Der Rückruf für den VW Golf betrifft den Fahrerairbag, Referenzcode 77777R: betroffen sind Fahrzeuge der "
         "Baujahre 2020 bis 2022.")


def g8(titel, inhalt=_KERN, **kw):
    r = lauf(golf(**{**G8, **kw}), {"identitaet": GOLF8_ID, "rueckruf": [t(G8_SICHERHEIT["url"], titel, inhalt)]})
    return r, web_rueckrufe(r)


rg1, w1 = g8("VW Golf 8: Rückruf wegen Airbag")
vf = [a for a in liste(rg1, "verkaeuferfragen") if a.kategorie == "web_rueckruf"]
dk = [a for a in liste(rg1, "dokumente") if a.kategorie == "web_rueckruf"]
check("G1 eine Aktion mit Kennung, Geltung und Beleg", len(w1) == 1 and "77777R" in w1[0].beschreibung
      and w1[0].applicability == "vehicle_possible" and [q.url for q in w1[0].quellen] == [G8_SICHERHEIT["url"]],
      str([(i.titel, i.applicability) for i in w1]))
check("G2 Frage und Unterlage erscheinen einmal", len(vf) == 1 and len(dk) == 1, str([a.titel for a in vf + dk]))
_, w2 = g8("VW Golf 8: Rückruf wegen Airbag", _KERN + " Ein zweiter Rückruf für den VW Golf betrifft den "
           "Beifahrerairbag, Referenzcode 88888R: betroffen sind Fahrzeuge der Baujahre 2020 bis 2022.")
check("G3 zwei getrennte Aktionen zum selben Bauteil bleiben getrennt",
      all(sum(ref in i.beschreibung for i in w2) == 1 for ref in ("77777R", "88888R")),
      str([i.titel for i in w2]))
_, w3 = g8("VW Golf 8: Rückruf wegen Bremsleitung")
check("G4 eigenständiger Titelhinweis zu anderem Bauteil (ohne Kennung) bleibt",
      len(w3) == 2 and any("Bremsleitung" in i.titel for i in w3), str([i.titel for i in w3]))
_, w4 = g8("VW Golf 8: Meldung vom ADAC", _KERN + " Außerdem gibt es einen Rückruf für den VW Golf wegen der "
           "Kraftstoffleitung, die undicht werden kann.")
check("G5 eigenständiger Hinweis ohne Kennung im Artikeltext bleibt",
      len(w4) == 2 and any("Kraftstoffleitung" in i.beschreibung for i in w4), str([i.titel for i in w4]))
_, w5 = g8("VW Golf 8: Rückruf wegen Airbag nach Softwarefehler")
check("G6 Titel mit eigenem Zusatzinhalt wird nicht zusammengeführt", len(w5) == 2, str([i.titel for i in w5]))
_, w6 = g8("VW Golf 8: Rückruf wegen Airbag", baujahr=2024)
check("G7 konkrete Aktion ausgeschlossen (Baujahr) -> ihre Titelzeile erzeugt keinen Ersatzpunkt",
      not w6, str([i.titel for i in w6]))

print()
if FAILS:
    print(f"EXIT 1 — {len(FAILS)} FAIL: {FAILS}")
    sys.exit(1)
print("EXIT 0 — alle Prüfungen grün")
