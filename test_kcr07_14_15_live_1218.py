"""
KCR-07 / KCR-14 / KCR-15 (Live-Abnahme 18.12.2026).

  KCR-07 Golf VII 2017   DB-Generation VII, Web-Identität bestätigt abweichend „R“ (Herstellerseite, Golf R). Der
                         Rückruf-/Serviceaktionsfilter prüfte gegen „R“: der Vergleich „Golf 8“ (arabisch) gegen eine
                         römische Generation lief nicht, die Golf-8-Serviceaktion blieb am Golf VII.
  KCR-14 Golf            Dieselbe Serviceaktion aus EINER Quelle zweimal (Titelzeile + Artikelsatz): doppelte
                         Aktion, Verkäuferfrage, Unterlage, „Weitere Punkte“.
  KCR-15 Duster 2018     Identität nicht belegt (alle Treffer von einer Domain): KBA-Modellrückrufe und Technik fehlen.

Quellentexte:
  * PARAPHRASE  = eigene Sätze nach dem öffentlichen Artikel (auto-motor-und-sport.de, 16.12.2021), Titel wörtlich.
  * SYNTHETISCH = erfunden, belegt nur die Regel, keine Fahrzeugfakten.

    python scripts/test_isolated.py test_kcr07_14_15_live_1218.py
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
# PARAPHRASE: https://www.auto-motor-und-sport.de/verkehr/vw-golf-8-serviceaktion-rueckruf-software-update-werkstatt/
GOLF8_AMS = t(
    "https://www.auto-motor-und-sport.de/verkehr/vw-golf-8-serviceaktion-rueckruf-software-update-werkstatt/",
    "Rückruf für den VW Golf 8: Neue Software in der Werkstatt",
    "Serviceaktion für den VW Golf 8. Volkswagen holt europaweit rund 150.000 Golf 8 für ein Software-Update in die "
    "Werkstätten. Der Golf der achten Generation wird seit Dezember 2019 verkauft und hatte von Beginn an Probleme mit "
    "der Software. Fahrzeuge, die vor Kalenderwoche 48 des Jahres 2020 produziert wurden, bekommen beim Händler die "
    "neueste Software. Volkswagen betont, dass es sich beim Update der Software nicht um einen vom Kraftfahrt-Bundesamt "
    "angeordneten Rückruf handelt, sondern um eine freiwillige Serviceaktion. Die Kunden werden vom Servicepartner "
    "angeschrieben.")
# SYNTHETISCH: Identität -- zwei unabhängige Fachseiten (1.4 TSI, 125 PS, Benzin) + Herstellerseite zum Golf R mit
# Rollenwort (bestätigt real die Web-Generation „R“, Live-Log 18.12.: „bestaetigt code=R weg=herstelleridentifikation“).
GOLF_ID = [
    t("https://www.autozeitung.de/vw-golf-7-gebrauchtwagen", "VW Golf 7 Gebrauchtwagen-Check",
      "Der VW Golf 7 mit 1.4 TSI und 125 PS ist ein Benziner. Der VW Golf 1.4 TSI leistet 125 PS."),
    t("https://www.auto-motor-und-sport.de/vw-golf-vii-1-4-tsi", "VW Golf VII 1.4 TSI im Test",
      "Der VW Golf VII 1.4 TSI mit 125 PS fährt mit Benzin. Der VW Golf 1.4 TSI hat 125 PS."),
]
GOLF_R_NEWSROOM = t("https://www.volkswagen-newsroom.com/de/modelle/golf-r", "Volkswagen Golf R",
                    "Baureihe Golf R: Der Volkswagen Golf R ist das Topmodell. Der Golf R leistet 300 PS.")
GOLF_AU_ADAC = t("https://www.adac.de/rund-ums-fahrzeug/autokatalog/marken-modelle/vw/golf/vii-facelift/",
                 "VW Golf VII Facelift 1.4 TSI",
                 "Baureihe Golf (AU) ab 2017. Der VW Golf 1.4 TSI hat 125 PS und fährt mit Benzin.")

GOLF_TEXT = ("VW Golf VII mit 1.4 TSI, 125 PS und DSG, 63.500 km. Ein Vorbesitzer. Ein Parkrempler hinten wurde 2025 in "
             "einer Werkstatt repariert, Rechnung und Fotos sind vorhanden. Serviceheft und Wartungsrechnungen sind "
             "vollständig. Letzter Ölservice bei 61.000 km. HU bis November 2028.")


def golf(**kw):
    base = dict(marke="Volkswagen", modell="Golf", baujahr=2017, kilometerstand=63500,
                motor="1.4 TSI, Frontantrieb", kraftstoff="benzin", leistung_ps=125, getriebe="automatik",
                ausstattung=["Sitzheizung", "Einparkhilfe vorn und hinten", "Klimaautomatik", "Bluetooth", "Tempomat"],
                preis_eur=12550, beschreibung=GOLF_TEXT, unfallfrei="nein", vorbesitzer=1,
                tuev_bis="11/2028", verkaeuferart="privat", servicehistorie="vollstaendig_angegeben")
    base.update(kw)
    return KaufCheckRequest(**base)


def web_aktionen(res) -> list:
    return [i for i in res.insights if i.kategorie in ("web_rueckruf", "web_serviceaktion")]


G8_ID = [
    t("https://www.autozeitung.de/vw-golf-8-test", "VW Golf 8 1.5 TSI im Test",
      "Der VW Golf 8 mit 1.5 TSI und 130 PS ist ein Benziner. Der VW Golf 1.5 TSI leistet 130 PS."),
    t("https://www.auto-motor-und-sport.de/vw-golf-viii-1-5-tsi", "VW Golf VIII 1.5 TSI im Test",
      "Der VW Golf VIII 1.5 TSI mit 130 PS fährt mit Benzin. Der VW Golf 1.5 TSI hat 130 PS."),
]
G8 = dict(baujahr=2021, motor="1.5 TSI", leistung_ps=130, getriebe="manuell", kilometerstand=40000,
          beschreibung="VW Golf 8 mit 1.5 TSI, 130 PS, Schaltgetriebe, 40.000 km.")
_G8_MUSTER = r"Golf 8|Neue Software in der Werkstatt|Serviceaktion zu „Software“|Update der Software"


# ══ A) KCR-07: DB-Generation VII, Web-Generation R, Golf-8-Serviceaktion ═════
print("\n== A: KCR-07 Golf VII 2017 (DB „VII“, Web „R“) ==")
rg = lauf(golf(), {"identitaet": GOLF_ID + [GOLF_R_NEWSROOM, GOLF_AU_ADAC], "rueckruf": [GOLF8_AMS]})
gen_zeile = next((l for l in (rg.bericht or "").splitlines() if "Generation:" in l), "")
check("A1 Live-Konstellation hergestellt: Generation VII aus der DB, Web nennt abweichend „R“",
      "VII" in gen_zeile and "abweichend „R“" in gen_zeile, gen_zeile)
check("A2 Golf-8-Serviceaktion erscheint in keinem Ausgabepfad (Risiken, Key Findings, Fragen, Unterlagen, Bericht)",
      not nirgends(rg, _G8_MUSTER), str(nirgends(rg, _G8_MUSTER)))
check("A3 Ablehnungsgrund: andere Generation", "andere_generation" in gruende(r"golf-8-serviceaktion"),
      str(gruende(r"golf-8-serviceaktion")))
check("A4 keine Web-Aktion im Golf-VII-Lauf", not web_aktionen(rg), str([i.titel for i in web_aktionen(rg)]))
spez_vf = " ".join(a.titel for a in liste(rg, "verkaeuferfragen", "spezifisch"))
check("A5 Regression KCR-08: DSG- und Ölservice-Frage bleiben fahrzeugbezogen",
      "DSG" in spez_vf and "61.000 km (Ölservice)" in spez_vf, spez_vf)
z_db = {"generation": "VII"}
z_web = {}


class _Id:
    generation, generation_cluster = "R", ["R"]


check("A6 Referenzgeneration: DB-Generation hat Vorrang, abweichende Web-Kennung zählt nicht mit",
      tr._referenz_generation(z_db, _Id()) == ("VII", ["VII"]), str(tr._referenz_generation(z_db, _Id())))
check("A7 ohne DB-Generation unverändert die Web-Identität",
      tr._referenz_generation(z_web, _Id()) == ("R", ["R"]), str(tr._referenz_generation(z_web, _Id())))
# Gegenprobe ohne Web-Abweichung (Stand 13.12.): bleibt ausgeschlossen
rg0 = lauf(golf(), {"identitaet": GOLF_ID, "rueckruf": [GOLF8_AMS]})
check("A8 Gegenprobe ohne abweichende Web-Generation: ebenfalls ausgeschlossen", not nirgends(rg0, _G8_MUSTER),
      str(nirgends(rg0, _G8_MUSTER)))

# ══ B) Positivfall Golf 8 + KCR-14 Dubletten ═══════════════════════════════
print("\n== B: Golf 8 2021 — passende Serviceaktion bleibt, genau einmal (KCR-14) ==")
r8 = lauf(golf(**G8), {"identitaet": G8_ID + [GOLF_R_NEWSROOM], "rueckruf": [GOLF8_AMS]})
w8 = web_aktionen(r8)
vf8 = [a for a in liste(r8, "verkaeuferfragen") if "Serviceaktion" in a.titel]
dk8 = [a for a in liste(r8, "dokumente") if "Serviceaktion" in a.titel]
check("B1 Golf 8: die passende Serviceaktion bleibt erhalten (keine Überkorrektur)", len(w8) >= 1,
      str([i.titel for i in w8]))
check("B2 KCR-14: genau EINE Aktion aus Titelzeile + Artikelsatz derselben Maßnahme", len(w8) == 1,
      str([(i.titel, i.beschreibung[:60]) for i in w8]))
check("B3 KCR-14: genau eine Verkäuferfrage und eine Unterlage zur Serviceaktion", len(vf8) == 1 and len(dk8) == 1,
      str([a.titel for a in vf8 + dk8]))
check("B4 Quelle der zusammengeführten Aktion bleibt erhalten",
      bool(w8) and [q.url for q in w8[0].quellen] == [GOLF8_AMS["url"]], str([q.url for q in w8[0].quellen] if w8 else []))
check("B5 freiwillige Serviceaktion bleibt als solche gekennzeichnet, Betroffenheit offen",
      bool(w8) and w8[0].aktionsart == "serviceaktion" and w8[0].applicability != "confirmed_by_vin",
      str([(i.aktionsart, i.applicability) for i in w8]))
kf8 = _j([f.model_dump() for f in r8.key_findings])
check("B6 KCR-14: Zusammenfassung zählt nicht doppelt", "2 freiwillige Serviceaktionen" not in kf8, kf8[:300])
check("B7 Titelzeile als zusammengeführt protokolliert", "rueckruf_schlagzeile_zur_aktion" in gruende(r"golf-8-serviceaktion"),
      str(gruende(r"golf-8-serviceaktion")))
# Gegenprobe: zwei verschiedene Maßnahmen derselben Quelle bleiben getrennt (zweite Maßnahme mit eigener Kennung).
# Bekannte, vorbestehende Grenze (auf 83cba6e identisch, kein Live-Befund): eine zweite Maßnahme OHNE Kennung und ohne
# eigenes Bauteilvokabular neben einer Titel-Serviceaktion wird mit der Titelzeile gebündelt.
ZWEI = t("https://www.auto-motor-und-sport.de/verkehr/golf-8-zwei-aktionen/", GOLF8_AMS["title"],
         GOLF8_AMS["content"] + " Daneben gibt es einen Rückruf für den VW Golf 8 wegen der Bremsleitung, "
         "Referenzcode 12345R: betroffen sind Fahrzeuge der Baujahre 2020 bis 2022.")
rz = lauf(golf(**G8), {"identitaet": G8_ID, "rueckruf": [ZWEI]})
wz = web_aktionen(rz)
check("B8 Gegenprobe: Serviceaktion und Rückruf 12345R aus derselben Quelle bleiben getrennt, Rückruf ohne "
      "Serviceaktions-Kennzeichen",
      len([i for i in wz if "12345R" in (i.beschreibung or "")]) == 1
      and all(i.aktionsart != "serviceaktion" for i in wz if "12345R" in (i.beschreibung or ""))
      and any("Software" in i.titel for i in wz if "12345R" not in (i.beschreibung or "")),
      str([(i.titel, i.aktionsart) for i in wz]))
# Gegenprobe: Titel nennt ein weiteres Bauteil -> nicht zusammengeführt
_KERN = ("Der Rückruf für den VW Golf betrifft den Fahrerairbag, Referenzcode 77777R: betroffen sind Fahrzeuge der "
         "Baujahre 2020 bis 2022.")
ra = lauf(golf(**G8), {"identitaet": G8_ID, "rueckruf": [
    t("https://www.adac.de/news/rueckruf-vw-golf-8-airbag", "VW Golf 8: Rückruf wegen Airbag nach Softwarefehler", _KERN)]})
check("B9 Gegenprobe: Titel mit weiterem Bauteil (Softwarefehler) bleibt eigener Eintrag", len(web_aktionen(ra)) == 2,
      str([i.titel for i in web_aktionen(ra)]))


# ══ C) KCR-15: Duster-Identität über den echten Tavily-Rechercheweg ═══════════
print("\n== C: KCR-15 Dacia Duster 2018 — Identität bei Trefferstreuung ==")
from app import web_search as ws  # noqa: E402
from app.technical_research import TavilyTechnicalResearchProvider  # noqa: E402

DUSTER_TEXT = ("Dacia Duster, 1.5 dCi mit 115 PS und Schaltgetriebe, 85.000 km. Ein Vorbesitzer, laut Inserat "
               "unfallfrei. Öl- und Filterwechsel bei 81.000 km sind per Rechnung belegt. Für frühere Wartungen liegen "
               "nur einzelne Belege vor. Ein Nachweis zum Zahnriemenwechsel liegt nicht vor. An der Beifahrertür ist "
               "ein kleiner Kratzer. HU bis Mai 2028.")


def duster(**kw):
    base = dict(marke="Dacia", modell="Duster", baujahr=2018, kilometerstand=85000,
                motor="1.5 dCi 115 PS, Frontantrieb", kraftstoff="diesel", leistung_ps=115, getriebe="manuell",
                ausstattung=["Klimaanlage", "Navigation", "Rückfahrkamera", "Tempomat", "Bluetooth"],
                preis_eur=11900, beschreibung=DUSTER_TEXT, unfallfrei="ja", vorbesitzer=1,
                tuev_bis="05/2028", verkaeuferart="privat", servicehistorie="teilweise")
    base.update(kw)
    return KaufCheckRequest(**base)


# SYNTHETISCH: Runde 1 wie live (16 ausgerichtete Treffer, nur EINE vertrauenswürdige Domain), Nachsuche auf
# Fachdomains mit zwei unabhängigen Seiten.
RUNDE1 = [t("https://www.adac.de/rund-ums-fahrzeug/autokatalog/marken-modelle/dacia/duster/",
            "Dacia Duster 1.5 dCi 115 im Test", "Der Dacia Duster 1.5 dCi 115 PS ist ein Diesel mit Frontantrieb.")] + [
    t(f"https://www.duster-fan-{i}.example/duster-1-5-dci", "Dacia Duster 1.5 dCi Erfahrungen",
      "Der Dacia Duster 1.5 dCi mit 115 PS fährt mit Diesel.") for i in range(15)]
NACH = [t("https://www.auto-motor-und-sport.de/marken-modelle/dacia/duster/", "Dacia Duster 1.5 dCi 115 technische Daten",
          "Dacia Duster 1.5 dCi mit 115 PS, Diesel, Frontantrieb, Schaltgetriebe."),
        t("https://www.autobild.de/marken-modelle/dacia/duster/", "Dacia Duster Blue dCi 115 im Test",
          "Der Dacia Duster 1.5 dCi leistet 115 PS und ist ein Diesel.")]


class FakeTavily:
    def __init__(self, runde1, nach):
        self.runde1, self.nach, self.calls = runde1, nach, []

    async def search(self, query, *, count=8, exclude_domains=None, include_domains=None, **_kw):
        self.calls.append((query, tuple(include_domains or ())))
        if "technische Daten" in query or "Generation Baureihe" in query:
            if include_domains and "autobild.de" in include_domains:
                return list(self.nach)
            if not include_domains:
                return list(self.runde1) if "technische Daten" in query else []
        return []

    async def extract(self, urls):
        return {}, {"angefragt": len(urls), "aus_cache": 0, "extract_calls": 0, "extract_urls": 0, "erfolge": 0,
                    "fehler": len(urls)}


def recherche_duster(fake, **ziel_kw):
    ws.tavily_search = tr.tavily_search = fake.search
    tr.hole_raw_content = fake.extract
    prov = TavilyTechnicalResearchProvider()
    return asyncio.run(prov.recherchiere(marke="Dacia", modell="Duster", baujahr=2018,
                                         motor="1.5 dCi 115 PS, Frontantrieb", ausgeloest_durch="db_miss",
                                         ziel={"leistung_ps": 115, **ziel_kw}))


f1 = FakeTavily(RUNDE1, NACH)
res1 = recherche_duster(f1)
nach_calls = [c for c in f1.calls if c[1] and "technische Daten" in c[0]]
check("C1 Runde 1 allein belegt die Identität nicht (eine Domain) -> genau EINE gezielte Nachsuche auf Fachdomains",
      len(nach_calls) == 1 and set(nach_calls[0][1]) == {"adac.de", "auto-motor-und-sport.de", "autobild.de"},
      str(f1.calls))
check("C2 Identität nach der Nachsuche belegt (zwei unabhängige Domains), Rückruf-/Technikphase läuft",
      res1.identitaet.belegt and res1.identitaet.belegende_domains >= 2 and "rueckruf" in res1.phasen,
      f"belegt={res1.identitaet.belegt} domains={res1.identitaet.belegende_domains} phasen={res1.phasen}")
f2 = FakeTavily(RUNDE1, [t("https://www.adac.de/rund-ums-fahrzeug/autokatalog/marken-modelle/dacia/duster/2018/",
                            "Dacia Duster 1.5 dCi technische Daten", "Dacia Duster 1.5 dCi mit 115 PS, Diesel.")])
res2 = recherche_duster(f2)
check("C3 Gegenprobe: Nachsuche bringt nur dieselbe Domain erneut -> Identität bleibt unbelegt (Schwelle unverändert)",
      not res2.identitaet.belegt and "rueckruf" not in res2.phasen,
      f"belegt={res2.identitaet.belegt} domains={res2.identitaet.belegende_domains}")
f3 = FakeTavily([t("https://www.irgendwas.example/x", "Kochrezepte", "Nichts zum Auto.")], NACH)
res3 = recherche_duster(f3)
check("C4 Gegenprobe: kein Treffer nennt Marke und Modell -> keine Nachsuche (keine Zusatzkosten)",
      not [c for c in f3.calls if c[1] and "technische Daten" in c[0]] and not res3.identitaet.belegt, str(f3.calls))
f4 = FakeTavily(RUNDE1 + NACH, [])
res4 = recherche_duster(f4)
check("C5 Gegenprobe: Runde 1 belegt bereits -> keine Nachsuche",
      res4.identitaet.belegt and not [c for c in f4.calls if c[1] and "technische Daten" in c[0]], str(f4.calls))


async def _lauf_tavily(req, fake):
    """Voller KaufCheck über den ECHTEN Tavily-Rechercheweg (nur `tavily_search` gestubbt)."""
    ws.tavily_search = tr.tavily_search = fake.search
    tr.hole_raw_content = fake.extract
    orig = (kc.call_gemini_json, kc.tavily_search_with_fallback, kc.marktpreis_recherche_moeglich,
            kc.vertiefe_marktrecherche, kc._heute)

    async def gemini(system, user):
        return {"risiko_evidence_ids": []}

    async def verboten(*a, **k):
        raise AssertionError("Marktprovider darf nicht laufen")

    kc.call_gemini_json, kc.tavily_search_with_fallback, kc.vertiefe_marktrecherche = gemini, verboten, verboten
    kc.marktpreis_recherche_moeglich = lambda *a: False
    kc._heute = lambda: dt.date(2026, 12, 18)
    try:
        return KaufCheckResponse(**await kc.run_kaufcheck(req))
    finally:
        (kc.call_gemini_json, kc.tavily_search_with_fallback, kc.marktpreis_recherche_moeglich,
         kc.vertiefe_marktrecherche, kc._heute) = orig


# Die amtlichen Duster-Zeilen (KBA 10549/9683, live am 13.12. sichtbar) liegen nur in der Produktions-DB, nicht im
# Offline-Seed. Der ECHTE Vertrauensgate-Aufruf läuft unverändert; nur die DB-Leseschicht liefert eine
# SYNTHETISCHE canonical-Zeile, damit der sichtbare Pfad bis in Risiken/Fragen geprüft werden kann.
from app import kba_canonical_lookup as kcl  # noqa: E402
from app import database as db_mod  # noqa: E402
KBA_ZEILE = {"id": 99001, "datum": "2021-03-24", "betroffene_baujahre": "2017-2019",
             "mangel": "SYNTHETISCH: Überhitzung eines Bauteils kann zum Fahrzeugbrand führen.",
             "abhilfe": "Austausch des Bauteils.", "kba_referenz": "99999", "_trust": "verified",
             "canonical_make": "DACIA", "canonical_nameplate": "DUSTER"}
VERTRAUEN: list[str] = []
_orig_kba = kc.get_rueckrufe_fuer_identity


def _kba_mit_protokoll(identity):
    db_mod.get_rueckrufe_canonical_fuer_identity = lambda make, kandidaten, jahr: (
        [dict(KBA_ZEILE)] if make == "DACIA" and "DUSTER" in kandidaten else [])
    zeilen, vertrauen = _orig_kba(identity)
    VERTRAUEN.append(vertrauen)
    return zeilen, vertrauen


kc.get_rueckrufe_fuer_identity = _kba_mit_protokoll
rd_vorher = asyncio.run(_lauf_tavily(duster(), FakeTavily(RUNDE1, [])))
rd = asyncio.run(_lauf_tavily(duster(), FakeTavily(RUNDE1, NACH)))
kc.get_rueckrufe_fuer_identity = _orig_kba
kba_v = [i for i in rd_vorher.insights if i.kategorie == "rueckruf"]
kba_n = [i for i in rd.insights if i.kategorie == "rueckruf"]
check("C6 Live-Bild ohne Nachsuche reproduziert: Identität nicht bestätigt, KBA-Gate lässt nichts durch",
      "Fahrzeugidentität nicht bestätigt" in (rd_vorher.empfehlung_anzeige or "") and not kba_v
      and VERTRAUEN[0] != "allowed", f"{rd_vorher.empfehlung_anzeige} {VERTRAUEN}")
check("C7 mit Nachsuche: Marke/Modell bestätigt, Webrecherche in der Datenbasis",
      "Fahrzeugidentität nicht bestätigt" not in (rd.empfehlung_anzeige or "") and "Webrecherche" in rd.datenbasis,
      f"{rd.empfehlung_anzeige} {rd.datenbasis}")
check("C8 KBA-Modellrückruf wieder sichtbar, als Modell (keine Baureihe) und mit FIN-Prüfung",
      len(kba_n) == 1 and "Modell" in _j(kba_n[0].model_dump()) and kba_n[0].rueckruf_baureihe_bekannt is False
      and any("FIN" in a.titel and "Rückrufaktion" in a.titel for a in liste(rd, "verkaeuferfragen")),
      str([(i.titel, i.rueckruf_baureihe_bekannt) for i in kba_n]))
spez_d = " ".join(a.titel for a in liste(rd, "verkaeuferfragen", "spezifisch"))
dok_d = " ".join(a.titel for a in liste(rd, "dokumente", "spezifisch"))
check("C9 Regression KCR-08/12: Zahnriemenfrage und Unterlage, Öl- und Filterwechsel 81.000 km bleiben erhalten",
      "Zahnriemen" in spez_d and "Zahnriemen" in dok_d and "81.000 km" in spez_d, spez_d + " || " + dok_d)
check("C10 KCR-13: kein Mild-Hybrid für den 1.5 dCi aus Modellpalettenseiten", not nirgends(rd, r"Mild-?Hybrid|MHEV"),
      str(nirgends(rd, r"Mild-?Hybrid|MHEV")))


# ══ D) KCR-13: Elektrifizierung nur gebunden an die angegebene Motorisierung ══
print("\n== D: KCR-13 Mild-Hybrid nur mit Motorbezug ==")
from app.technical_research import werte_identitaet_aus  # noqa: E402
PALETTE = [t("https://www.dacia.at/modelle/duster.html", "Dacia Duster – Modelle und Motoren",
             "Der Dacia Duster ist als Diesel 1.5 dCi mit 115 PS erhältlich. Der TCe 130 ist ein Mild-Hybrid mit "
             "48-Volt-Technik."),
           t("https://www.dacia.co.uk/duster.html", "Dacia Duster range",
             "Dacia Duster: 1.5 dCi 115 PS diesel. Der Benziner TCe 130 als Mild-Hybrid.")]
zd = tr._ziel("Dacia", "Duster", 2018, "1.5 dCi 115 PS, Frontantrieb", {"leistung_ps": 115})
idd, _ = werte_identitaet_aus(PALETTE, zd)
check("D1 Modellpalette mit fremdem Mild-Hybrid-Motor: kein Mild-Hybrid für den 1.5 dCi", idd.powertrain is None,
      str(idd.powertrain))
GEBUNDEN = [t("https://www.adac.de/vw-golf-8-etsi", "VW Golf 1.5 eTSI im Test",
              "Der VW Golf 1.5 eTSI mit 150 PS ist ein Mild-Hybrid."),
            t("https://www.auto-motor-und-sport.de/vw-golf-etsi", "VW Golf eTSI Daten",
              "VW Golf 1.5 eTSI, 150 PS: Mild-Hybrid mit 48-Volt-Bordnetz.")]
ide, _ = werte_identitaet_aus(GEBUNDEN, tr._ziel("Volkswagen", "Golf", 2021, "1.5 eTSI", {"leistung_ps": 150}))
check("D2 Positivprobe: Mild-Hybrid im Satz der angegebenen Motorisierung -> MHEV", ide.powertrain == "MHEV",
      str(ide.powertrain))
idt, _ = werte_identitaet_aus([t(r["url"], r["title"], r["content"].replace("150 PS", "130 PS")) for r in GEBUNDEN],
                              tr._ziel("Volkswagen", "Golf", 2021, "1.5 TSI", {"leistung_ps": 130}))
check("D3 Gegenprobe: „1.5 eTSI Mild-Hybrid“ gilt nicht für einen „1.5 TSI“", idt.powertrain is None,
      str(idt.powertrain))
idx, _ = werte_identitaet_aus(GEBUNDEN, tr._ziel("Volkswagen", "Golf", 2021, None, {}))
check("D4 ohne Motorangabe unverändert die Seitenauswertung", idx.powertrain == "MHEV", str(idx.powertrain))


# ══ E) KCR-16: Wartungsintervall nur bei eindeutiger Arbeit ═════════════════
print("\n== E: KCR-16 Wartungsintervall-Zuordnung ==")
# ÖFFENTLICH (Satz wörtlich aus der Live-Ausgabe 18.12., Quelle auto-motor-und-sport.de)
WARTUNG_AMS = t("https://www.auto-motor-und-sport.de/verkehr/vw-wartungsintervalle-zwei-jahre/",
                "VW-Wartungsintervalle: Mit dem Golf kommt ein neues Konzept",
                "Bisher sieht das VW-Wartungskonzept neben dem oben genannten Ölwechselservice einen Intervall-Service "
                "nach Intervallanzeige (spätestens nach zwei Jahren oder 30.000 km), einen Inspektions-Service nach drei "
                "respektive später nach 2 Jahren oder alle 60.000 km sowie einen Bremsflüssigkeitswechsel nach drei "
                "(später alle zwei Jahre) vor.")
re1 = lauf(golf(), {"identitaet": GOLF_ID, "wartung": [WARTUNG_AMS]})
ww = [i for i in re1.insights if i.kategorie == "web_wartung"]
check("E1 kein Wartungspunkt mit falsch zugeordnetem Intervall (Ölwechselservice/Bremsflüssigkeit 30.000 km)",
      not ww and not nirgends(re1, r"Ölwechselservice|Erstintervall 30\.000"), str([i.titel for i in ww]))
check("E2 Grund protokolliert: Zuordnung mehrdeutig", "wartung_zuordnung_mehrdeutig" in gruende(r"wartungsintervalle"),
      str(gruende(r"wartungsintervalle")))
check("E3 Regression KCR-08: Ölservice-Frage 61.000 km bleibt",
      "61.000 km (Ölservice)" in " ".join(a.titel for a in liste(re1, "verkaeuferfragen")))
check("E4 Nebenbezug bestimmt die Arbeit nicht",
      tr._ohne_nebenbezug("Neben dem Ölwechsel sollte der Zahnriemen alle 120.000 km gewechselt werden.").find("Ölwechsel") < 0)
check("E5 ein Satz mit einer Arbeit und einem Intervall ist nicht mehrdeutig",
      not tr._wartung_zuordnung_mehrdeutig("Der Zahnriemen sollte alle 120.000 km oder nach 6 Jahren gewechselt werden.",
                                           tr._wartung_vokabular()))
check("E6 zwei Arbeiten mit verschiedenen Kilometerintervallen sind mehrdeutig",
      tr._wartung_zuordnung_mehrdeutig(WARTUNG_AMS["content"], tr._wartung_vokabular()))

# ══ F) KCR-17: Überschrift + Datenblatt-Tabelle ergeben keinen Rückruf ═══════
print("\n== F: KCR-17 Schein-Rückruf aus Tabellenzeile ==")
ADAC_TABELLE = t("https://www.adac.de/rund-ums-fahrzeug/autokatalog/marken-modelle/dacia/duster/ii/300000/",
                 "Dacia Duster Blue dCi 115 (01/18 - 12/21): Technische Daten | ADAC",
                 "Gesamtgewicht | 1750 kg | | Zuladung | 470 kg | | Anhängelast gebremst 12% | 1100 kg | | "
                 "Anhängelast ungebremst | 640 kg | | Gesamtzuggewicht | 2850 kg | | Stützlast | 50 kg | | Dachlast | 80 kg | "
                 "[...] # Rückrufe & Mängel des Dacia Duster")
DUSTER_ID_X = [t(f"https://{d}/dacia-duster-1-5-dci", "Dacia Duster 1.5 dCi im Test",
                 "Der Dacia Duster 1.5 dCi 115 PS Diesel: der Dacia Duster 1.5 dCi leistet 115 PS.")
               for d in ("www.autobild.de", "www.autozeitung.de", "www.auto-motor-und-sport.de")]
rf = lauf(duster(), {"identitaet": DUSTER_ID_X, "rueckruf": [ADAC_TABELLE]})
check("F1 kein Rückruf „Gebremst“ aus der Datenblatt-Tabelle", not web_aktionen(rf) and not nirgends(rf, r"Gebremst"),
      str([i.titel for i in web_aktionen(rf)]))
check("F2 Überschrift und Auslassung sind Satzgrenzen",
      not any("Anhängelast" in x and "Rückrufe" in x for x in tr._saetze(ADAC_TABELLE["content"])),
      str(tr._saetze(ADAC_TABELLE["content"])))
ECHT = t(ADAC_TABELLE["url"], ADAC_TABELLE["title"], ADAC_TABELLE["content"] + " Der Rückruf für den Dacia Duster betrifft "
         "den Fahrerairbag, Referenzcode 54321R: betroffen sind Fahrzeuge der Baujahre 2018 bis 2019.")
rf2 = lauf(duster(), {"identitaet": DUSTER_ID_X, "rueckruf": [ECHT]})
check("F3 Gegenprobe: ein echter Rückrufsatz nach der Überschrift bleibt erhalten",
      any("54321R" in (i.beschreibung or "") for i in web_aktionen(rf2)), str([i.titel for i in web_aktionen(rf2)]))

# ══ G) KCR-18: Katalogseite einer anderen Ausführung (Titelzeitfenster) ══════
print("\n== G: KCR-18 Titelzeitfenster der Rückrufquelle ==")
ADAC_ALT = t("https://www.adac.de/rund-ums-fahrzeug/autokatalog/marken-modelle/dacia/duster/i/200000/",
             "Dacia Duster 1.6 16V LPG 105 Ice 4x2 (Benzinbetrieb) (07/13 - 11/13): Technische Daten, Bilder, Preise | ADAC",
             "Der Rückruf für den Dacia Duster betrifft den Fahrerairbag, der Fahrerairbag öffnet eventuell nicht.")
rg18 = lauf(duster(), {"identitaet": DUSTER_ID_X, "rueckruf": [ADAC_ALT]})
check("G1 Seite einer Ausführung 07/13–11/13 liefert keinen Rückruf für Baujahr 2018",
      not web_aktionen(rg18) and "titel_zeitfenster_ausserhalb" in gruende(r"duster/i/200000"),
      f"{[i.titel for i in web_aktionen(rg18)]} {gruende(r'duster/i/200000')}")
rg18b = lauf(duster(baujahr=2013, beschreibung=DUSTER_TEXT), {"identitaet": DUSTER_ID_X, "rueckruf": [ADAC_ALT]})
check("G2 Gegenprobe: dieselbe Seite für Baujahr 2013 bleibt Rückrufquelle",
      "titel_zeitfenster_ausserhalb" not in gruende(r"duster/i/200000"), str(gruende(r"duster/i/200000")))

# ══ H) KCR-07 live: Geltung am Artikeltext, nicht am Suchauszug ══════════════
print("\n== H: KCR-07 Rückrufgeltung am Originaltext (Tavily-Pfad) ==")
AMS_4X4_URL = "https://www.auto-motor-und-sport.de/verkehr/dacia-duster-rueckruf-abs-und-esp-systeme-koennten-ausfallen/"
# Auszug wörtlich wie live 18.12.; Originaltext = SYNTHETISCHE Zusammenfassung des öffentlichen Artikels (4x4, 2024)
AUSZUG = ("Dieser Rückruf betrifft ausschließlich Fahrzeuge mit dem 6-Gang-Schaltgetriebe und ist mit dem Referenzcode "
          "15066R beim Kraftfahrt-Bundesamt (KBA) gemeldet.")
ORIGINAL = ("Dacia muss einen Rückruf für rund 3.000 Fahrzeuge der Modellreihe Duster 4x4 veranlassen. Betroffen sind "
            "Dacia Duster 4x4-Modelle, die zwischen dem 19. Juni und dem 3. September 2024 mit Schaltgetriebe produziert "
            "wurden. " + AUSZUG + " Betroffene Fahrzeuge: Dacia Duster 4x4 mit Schaltgetriebe, Bauzeitraum 19. Juni und "
            "dem 3. September 2024.")


class FakeTavilyRR(FakeTavily):
    def __init__(self, runde1, nach, rr):
        super().__init__(runde1, nach)
        self.rr = rr

    async def search(self, query, *, count=8, exclude_domains=None, include_domains=None, **kw):
        if "Rückruf" in query:
            self.calls.append((query, tuple(include_domains or ()), bool(kw.get("include_raw_content"))))
            return [dict(x) for x in self.rr]
        return await super().search(query, count=count, exclude_domains=exclude_domains,
                                    include_domains=include_domains, **kw)


f_h = FakeTavilyRR(RUNDE1 + NACH, [], [{"url": AMS_4X4_URL, "title": "Dacia Duster Rückruf: ABS- und ESP-Systeme "
                                        "könnten ausfallen", "content": AUSZUG, "raw_content": ORIGINAL}])
rh = recherche_duster(f_h)
rr_calls = [c for c in f_h.calls if len(c) == 3]
print("   H2 Ablehnungen:", sorted({a.get("grund") for a in rh.abgelehnte_fakten if "abs-und-esp" in str(a.get("url"))}))
check("H1 Rückrufsuche fordert den Originaltext an (beide Anfragen)", rr_calls and all(c[2] for c in rr_calls),
      str(rr_calls))
check("H2 Duster 2WD 2018: 15066R (4x4, Produktion 2024) wird am Originaltext ausgeschlossen",
      not [f for f in rh.fakten if f.kategorie == "rueckruf" and "15066R" in f.aussage]
      and {"baujahr_ausserhalb", "baujahr_ausserhalb_artikel"} & {a.get("grund") for a in rh.abgelehnte_fakten if "abs-und-esp" in str(a.get("url"))},
      str([(f.bauteil, f.aussage[:80]) for f in rh.fakten if f.kategorie == "rueckruf"]))
f_h2 = FakeTavilyRR(RUNDE1 + NACH, [], [{"url": AMS_4X4_URL, "title": "Dacia Duster Rückruf: ABS- und ESP-Systeme "
                                         "könnten ausfallen", "content": AUSZUG, "raw_content": None}])
rh2 = recherche_duster(f_h2)
rr2 = [f for f in rh2.fakten if f.kategorie == "rueckruf"]
print("   H3 Grenze ohne Originaltext:", [(f.bauteil, f.applicability) for f in rr2])
check("H3 Grenze dokumentiert: ohne gelieferten Originaltext bleibt die Aktion offen (FIN prüfen), nicht bestätigt",
      all(f.applicability != "confirmed_by_vin" for f in rr2), str([(f.bauteil, f.applicability) for f in rr2]))


# ══ I) KCR-19: „Bauzeitraum“ als Geltungsangabe ═══════════════════════════════
print("\n== I: KCR-19 Bauzeitraum-Satz bindet an die Aktion ==")
# PARAPHRASE nach auto-motor-und-sport.de (25.01.2024): Golf/Passat/Arteon, Bauzeitraum 2019 bis 2023, KBA 013456
HITZE = t("https://www.auto-motor-und-sport.de/verkehr/rueckruf-vw-golf-passat-arteon-hitzeschutzmatte-brandgefahr/",
          "VW-Rückruf Hitzeschutzmatte: Brandgefahr bei Golf, Passat, Arteon",
          "VW ruft Rechtslenker der Modelle Golf, Passat und Arteon zurück. Sie alle entstammen dem Bauzeitraum 2019 bis "
          "2023. Die Ursache für den Rückruf liegt KBA-Angaben zufolge in einer nicht korrekt verbauten Hitzeschutzmatte, "
          "die zwischen dem Kupplungsstutzen des Bremsflüssigkeitsbehälters und der Abgasreinigungsanlage sitzt.")
ri = lauf(golf(), {"identitaet": GOLF_ID, "rueckruf": [HITZE]})
check("I1 Golf VII 2017: Rückruf mit Bauzeitraum 2019–2023 erscheint nicht",
      not web_aktionen(ri) and not nirgends(ri, r"Hitzeschutzmatte|Bremsflüssigkeitsbehälter"),
      str([i.titel for i in web_aktionen(ri)]))
check("I2 Grund: Baujahr außerhalb des Bauzeitraums", "baujahr_ausserhalb_artikel" in gruende(r"hitzeschutzmatte"),
      str(gruende(r"hitzeschutzmatte")))
ri2 = lauf(golf(**G8), {"identitaet": G8_ID, "rueckruf": [HITZE]})
check("I3 Gegenprobe Golf 8 2021: bleibt sichtbar, Betroffenheit offen",
      len(web_aktionen(ri2)) == 1 and web_aktionen(ri2)[0].applicability != "confirmed_by_vin",
      str([(i.titel, i.applicability) for i in web_aktionen(ri2)]))

# ══ J) KCR-21: Web-Rückruf aus der reinen Überschrift ══════════════════════════
print("\n== J: KCR-21 reine Überschrift ist kein Rückrufbeleg ==")
# Titel wörtlich, Inhalt PARAPHRASE der Seitenstruktur (auto-motor-und-sport.de, 20.05.2025): Titelzeile, zweizeilige
# Schlagzeile; der Artikeltext mit dem Bauzeitraum Juli 2024 bis März 2025 fehlt in diesem Treffer.
SG_URL = "https://www.auto-motor-und-sport.de/verkehr/bmw-rueckruf-3er-4er-5er-x3-und-x5-48v-leistung-fehlerhaft-verschraubt/"
SG_TITEL = "BMW-Rückruf 3er, 4er, 5er, X3 und X5: Probleme mit dem Starter-Generator"
SG_NUR_TITEL = t(SG_URL, SG_TITEL, f"# {SG_TITEL}\n\nBMW-Rückruf : Probleme mit dem Starter-Generator")
SG_VOLL = t(SG_URL, SG_TITEL,
            f"# {SG_TITEL}\n\nBMW muss weltweit rund 37.000 Fahrzeuge aus dem Produktionszeitraum Juli 2024 bis März "
            "2025 zurückrufen. Grund ist ein möglicherweise mangelhaft gefertigter Starter-Generator. In der Werkstatt "
            "wird der Starter-Generator samt Leitung ersetzt.")


def bmw_fakten(treffer):
    ab: list[dict] = []
    f = tr._extrahiere_fakten(treffer, "rueckruf", marke="BMW", modell="3er", baujahr=2016, generation="F30",
                              generation_cluster=["F30"], abgelehnt=ab, leistung_ps=190, fuel_ziel="diesel",
                              motor="320d, Heckantrieb", kilometerstand=112000)
    return f, {a.get("grund") for a in ab}


f_j1, g_j1 = bmw_fakten([SG_NUR_TITEL])
check("J1 BMW 3er 2016: Überschrift ohne Artikeltext ergibt keinen Web-Rückruf", not f_j1,
      str([x.bauteil for x in f_j1]))
check("J2 Grund: rueckruf_ohne_substanz", "rueckruf_ohne_substanz" in g_j1, str(g_j1))
f_j3, g_j3 = bmw_fakten([SG_VOLL])
check("J3 Volltext mit Bauzeitraum 2024/2025: weiterhin verworfen (Zeitfenster)",
      not f_j3 and "baujahr_ausserhalb_artikel" in g_j3, str(g_j3))
check("J4 Schwester-Modellnamen und „Probleme“ zählen nicht als Inhalt",
      not tr._ist_substanziell(SG_TITEL, "BMW", "3er", "Starter-Generator"))
check("J5 Gegenprobe: inhaltliche Aussage bleibt substanziell",
      tr._ist_substanziell("Rückruf BMW 3er: Kraftstoffleitung kann undicht werden, Werkstatt tauscht Leitung",
                           "BMW", "3er", "Kraftstoffleitung"))
# SYNTHETISCH: Aufzählung mit Modellnamen ohne Ziffern (Regel `_aufzaehlung_mit_modell`)
VW_TITEL = "VW-Rückruf Golf, Passat, Tiguan und Touran: Ärger mit der Wasserpumpe"
rj = lauf(golf(), {"identitaet": GOLF_ID, "rueckruf": [t("https://www.auto-motor-und-sport.de/verkehr/vw-rueckruf-x/",
                                                         VW_TITEL, f"# {VW_TITEL}")]})
check("J6 Golf: Überschrift, die das Modell nur in einer Modellaufzählung nennt, ergibt keinen Web-Rückruf",
      not web_aktionen(rj) and not nirgends(rj, r"Wasserpumpe"), str([i.titel for i in web_aktionen(rj)]))
rj2 = lauf(golf(**G8), {"identitaet": G8_ID, "rueckruf": [HITZE]})
check("J7 Gegenprobe: Rückruf mit Artikeltext bleibt sichtbar (Golf 8, I3 unverändert)", len(web_aktionen(rj2)) == 1)

# Live-Nachprüfung 19.12.2026 (74d60b7): der Treffer trug neben der Schlagzeile einen Betroffenheitssatz ohne Bezug
# zum Zielfahrzeug -- er galt als Scope-Information und hob die Substanzprüfung auf (zwei Einträge, wie live).
# PARAPHRASE der Zwischenüberschrift „X5 nur in chinesischer Langversion betroffen“.
SG_X5 = t(SG_URL, SG_TITEL, f"# {SG_TITEL}\n\nBMW-Rückruf : Probleme mit dem Starter-Generator\n\n"
          "## X5 nur in chinesischer Langversion betroffen\n\nIn Deutschland ist der X5 nur als Langversion betroffen.")
f_j8, g_j8 = bmw_fakten([SG_X5])
check("J8 Betroffenheitssatz zu anderem Modell (X5) rettet die Schlagzeile nicht", not f_j8 and "rueckruf_ohne_substanz" in g_j8,
      str([x.bauteil for x in f_j8]) + str(g_j8))
f_j9, _ = bmw_fakten([t(SG_URL, SG_TITEL, f"# {SG_TITEL}\n\nWeltweit sind rund 37.000 Fahrzeuge betroffen.")])
check("J9 bloße Stückzahl „… Fahrzeuge betroffen“ ist keine Geltung", not f_j9, str([x.bauteil for x in f_j9]))
f_j10, _ = bmw_fakten([t(SG_URL, SG_TITEL, f"# {SG_TITEL}\n\nBetroffen sind 3er mit Dieselmotor.")])
check("J10 Gegenprobe: Betroffenheitssatz mit Zielmodell/Variante bleibt Geltung (Hinweis bleibt, FIN prüfen)",
      len(f_j10) == 1 and f_j10[0].applicability != "confirmed_by_vin", str([(x.bauteil, x.applicability) for x in f_j10]))

# ══ K) KCR-22: Wartungsplan eines anderen Modelljahrs ══════════════════════════
print("\n== K: KCR-22 Wartungsplan gilt nur für seine Modelljahre ==")
# Titel wörtlich (mazda.ca, Live-Treffer 19.12.2026), Inhalt SYNTHETISCH im Tabellenstil des Plans.
MZ_TITEL = "2024 | 2025 MAZDA CX-5 FACTORY-RECOMMENDED MAINTENANCE"
MZ_PLAN = t("https://www.mazda.ca/globalassets/owners/maintenance/2025-cx-5-maintenance.pdf", MZ_TITEL,
            "MAZDA CX-5 maintenance schedule. Engine oil and oil filter: replace every 12,000 KM or 12 months. "
            "Spark plugs (Skyactiv-G Non-Turbo) Every 72,000 KM or 60 months.")


def mazda_wartung(baujahr, fuel="diesel"):
    ab: list[dict] = []
    f = tr._extrahiere_fakten([MZ_PLAN], "wartung", marke="Mazda", modell="CX-5", baujahr=baujahr, abgelehnt=ab,
                              fuel_ziel=fuel)
    return f, {a.get("grund") for a in ab}


f_k1, g_k1 = mazda_wartung(2017)
check("K1 Mazda CX-5 2017: Plan für Modelljahr 2024/2025 liefert keine Wartungsangabe", not f_k1,
      str([x.bauteil for x in f_k1]))
check("K2 Grund: baujahr_ausserhalb_modelljahr", "baujahr_ausserhalb_modelljahr" in g_k1, str(g_k1))
# Umgestellt mit KCR-23: die Zündkerzenzeile des Plans gilt für einen Diesel ohnehin nicht -- die Gegenprobe prüft
# nur die Modelljahr-Regel, daher ohne Diesel-Ziel.
f_k3, _ = mazda_wartung(2025, fuel=None)
f_k4, _ = mazda_wartung(2023, fuel=None)
check("K3 Gegenprobe: Baujahr 2025 und Vorjahr 2023 (vorgezogenes Modelljahr) behalten den Plan", bool(f_k3) and bool(f_k4))
check("K4 Modelljahre nur aus Titelanfang vor der Marke bzw. MY-Marker, nicht aus beliebigen Jahreszahlen",
      tr._dokument_modelljahre("https://x/y.pdf", MZ_TITEL, "Mazda") == {2024, 2025}
      and tr._dokument_modelljahre("https://x/y", "Mazda CX-5 im Dauertest 2017", "Mazda") == set()
      and tr._dokument_modelljahre("https://x/MY21-RC-Brochure.pdf", "Broschüre", "Lexus") == {2021})


# ══ L) KCR-21 am belegten Live-Treffer, KCR-23 Zündkerzen beim Diesel ══════════
print("\n== L: KCR-21 belegte Ursache (Originaltext mit Link-Markup), KCR-23 ==")
# Struktur des Live-Treffers vom 19.12.2026 (Railway-Diagnose, Originaltext 5.139 Zeichen): Titelzeile, zweizeilige
# Schlagzeile, Betroffenheitssatz mit Modellaufzählung, Zeitraumsatz mit verlinkten Modellnamen (Link-Ziele mit
# Generationscodes), X5-Zwischenüberschrift. Sätze PARAPHRASIERT, Link-Ziele im Stil des Originals.
_AMS = "https://www.auto-motor-und-sport.de/marken-modelle/bmw"
SG_ROH = (f"# {SG_TITEL}\n\nBMW-Rückruf : Probleme mit dem Starter-Generator\n\n"
          "BMW muss den Starter-Generator samt Leitung prüfen. Betroffen sind weltweit rund 37.000 Autos der Baureihen "
          "3er, 4er, 5er, X3 und X5.\n\n"
          f"BMW ruft weltweit 37.430 Fahrzeuge der Modellreihen [3er]({_AMS}/3er/g20-g21-g80/) , [4er]({_AMS}/4er/g22/) "
          f", [5er]({_AMS}/5er/g60-g61/) , [X3]({_AMS}/x3/g01/) und [X5]({_AMS}/x5/g05/) aus dem Produktionszeitraum Juli "
          "2024 bis März 2025 zurück. Grund ist ein möglicherweise mangelhaft gefertigter Starter-Generator.\n\n"
          "## X5 nur in chinesischer Langversion betroffen\n\nFür den deutschen Markt spielt der X5 hier keine Rolle.")
SG_LIVE = {"url": SG_URL, "title": SG_TITEL, "content": "BMW-Rückruf : Probleme mit dem Starter-Generator",
           "raw_content": SG_ROH}


def sg_live(**kw):
    treffer, _ = tr._mit_originaltext([dict(SG_LIVE)])
    ab: list[dict] = []
    f = tr._extrahiere_fakten(treffer, "rueckruf", marke="BMW", modell="3er", abgelehnt=ab, **kw)
    return f, {a.get("grund") for a in ab}


f_l1, g_l1 = sg_live(baujahr=2016, generation="F30", generation_cluster=["F30"], leistung_ps=190, fuel_ziel="diesel",
                     motor="320d, Heckantrieb")
check("L1 BMW 3er F30 2016: kein Starter-Generator-Rückruf (Zeitraumsatz greift am Originaltext)", not f_l1,
      str([(x.bauteil, x.aussage[:50]) for x in f_l1]))
check("L2 Grund: baujahr_ausserhalb_artikel", "baujahr_ausserhalb_artikel" in g_l1, str(g_l1))
f_l3, _ = sg_live(baujahr=2025, generation="G20", generation_cluster=["G20"])
check("L3 Gegenprobe 3er G20 2025: genau EIN Eintrag, Fahrzeug möglich betroffen, Geltung 2024–2025",
      len(f_l3) == 1 and f_l3[0].applicability == "vehicle_possible" and "2024" in (f_l3[0].geltungsbereich or ""),
      str([(x.applicability, x.geltungsbereich, x.aussage[:40]) for x in f_l3]))
check("L4 Link-Ziele sind kein Seitentext", tr._ohne_markdown_links(f"Modelle [3er]({_AMS}/3er/g20/) , [X5]({_AMS}/x5/) und "
                                                                  "![Bild](https://x/y.jpg)mehr.")
      == "Modelle 3er, X5 und mehr.")
check("L5 Modellnennung nur in Aufzählung ist kein Zielbezug, eigene Nennung schon",
      not tr._scope_mit_zielbezug(["Betroffen sind 37.000 Autos der Baureihen 3er, 4er, 5er, X3 und X5."], "3er")
      and tr._scope_mit_zielbezug(["Betroffen sind nur 3er Limousinen."], "3er"))
MZ21 = t("https://www.mazda.ca/globalassets/owners/601399p_MazdaCX5_SchMaint2021_E_HR.pdf",
         "601399p_MazdaCX5_SchMaint2021_E_HR",
         "MAZDA CX-5 scheduled maintenance. 80,000 KM: Includes 40,000 KM service, plus: - Replace spark plugs (except "
         "CX-5 equipped with SKYACTIV-G 2.5 T with Dynamic Pressure Turbo [DPT] should be replaced every 64,000 KM).")


def mz21(fuel):
    ab: list[dict] = []
    f = tr._extrahiere_fakten([MZ21], "wartung", marke="Mazda", modell="CX-5", baujahr=2017, abgelehnt=ab,
                              fuel_ziel=fuel)
    return f, {a.get("grund") for a in ab}


f_l6, g_l6 = mz21("diesel")
check("L6 KCR-23 Diesel: Zündkerzenwechsel ergibt keine Wartungsangabe", not f_l6 and
      "wartung_kraftstoff_widerspruch" in g_l6, str([x.bauteil for x in f_l6]) + str(g_l6))
f_l7, _ = mz21("benzin")
check("L7 Gegenprobe Benziner: Angabe bleibt, Bauteil ist die Zündkerze, nicht „Turbo“",
      len(f_l7) == 1 and "spark" in (f_l7[0].bauteil or "").lower(), str([x.bauteil for x in f_l7]))


# ══ M) KCR-24: Stückzahlsatz ist kein eigener Rückruf ══════════════════════════
print("\n== M: KCR-24 Stückzahl-/Betroffenheitsangabe erzeugt keinen eigenen Rückruf ==")
# Struktur des Live-Treffers vom 19.12.2026 (auto-motor-und-sport.de, 02.03.2017, zwei Injektor-Rückrufe ohne
# Produktionszeitraum); Sätze PARAPHRASIERT, Link-Markup wie im Original.
MZ_INJ_TITEL = "Rückruf Mazda 3, 6 und CX-5: Diesel mit Injektor-Problem"
MZ_INJ = {"url": "https://www.auto-motor-und-sport.de/news/mazda-rueckruf-cx-5-3-6-diesel-injektor-kurzschluss-oelmangel/",
          "title": MZ_INJ_TITEL, "content": "Mazda ruft drei Modelle mit Dieselmotor zurück.",
          "raw_content": (
              f"# {MZ_INJ_TITEL}\n\nKurzschluss im Injektor, Ölmangel im Diesel-Motor\n\n"
              "Mazda ruft drei Modelle mit Dieselmotor zurück. Bei 3, 6 und CX-5 sind womöglich die Halterungen der "
              "Injektoren nicht korrekt verschraubt.\n\nWegen Problemen mit den Injektoren holt Mazda die Modelle 3, 6 und "
              "[CX-5](https://www.auto-motor-und-sport.de/marken-modelle/mazda/cx-5/1-generation/) in die Werkstätten "
              "zurück. Von den beiden Rückrufen sind in Deutschland insgesamt 61.061 Fahrzeuge mit Dieselmotor betroffen."
              "\n\nBei einem Teil der Fahrzeuge wurden die Injektoren mit falschem Anzugsmoment befestigt. Dieser Rückruf "
              "betrifft in Deutschland 365 Mazda 3, 4.412 Mazda 6 und 14.139 Mazda CX-5.\n\n## 42.145 Mazda 3, 6 und CX-5 "
              "betroffen\n\nDer größere Teil des Rückrufs betrifft 42.145 Fahrzeuge. Kurzschlüsse im Steuerkreis der "
              "Injektoren können das Motorsteuergerät beschädigen.")}


def mz_inj():
    treffer, _ = tr._mit_originaltext([dict(MZ_INJ)])
    ab: list[dict] = []
    f = tr._extrahiere_fakten(treffer, "rueckruf", marke="Mazda", modell="CX-5", baujahr=2017, abgelehnt=ab,
                              fuel_ziel="diesel", motor="2.2 SKYACTIV-D 150 PS, Frontantrieb", leistung_ps=150)
    return f, {a.get("grund") for a in ab}


f_m, g_m = mz_inj()
check("M1 kein Eintrag „Dieselmotor“ aus „61.061 Fahrzeuge mit Dieselmotor betroffen“",
      not any("diesel" in (x.bauteil or "").lower() and "injektor" not in (x.bauteil or "").lower() for x in f_m),
      str([x.bauteil for x in f_m]))
check("M2 Grund: rueckruf_stueckzahl_ohne_aktion", "rueckruf_stueckzahl_ohne_aktion" in g_m, str(g_m))
# Umgestellt mit KCR-25 (20.12.2026): der Artikel gliedert ZWEI Aktionen in eigene Abschnitte -- statt eines
# Schlagzeilen-Hinweises erscheinen beide Injektor-Aktionen getrennt, Betroffenheit offen.
check("M3 die Injektor-Aktionen bleiben erhalten (Befestigung und Steuerkreis getrennt, Betroffenheit offen)",
      len(f_m) == 2 and all("injektor" in (x.aussage or "").lower() for x in f_m)
      and all(x.applicability != "confirmed_by_vin" for x in f_m),
      str([(x.bauteil, x.applicability) for x in f_m]))
check("M4 Stückzahlerkennung: Zählsatz ja; Satz mit Defekt, Jahreszahlen oder Leistung nein",
      tr._ist_stueckzahlsatz("Von den beiden Rückrufen sind in Deutschland insgesamt 61.061 Fahrzeuge mit Dieselmotor betroffen.")
      and tr._ist_stueckzahlsatz("Dieser Rückruf betrifft in Deutschland 365 Mazda 3 und 14.139 Mazda CX-5.", "Mazda")
      and not tr._ist_stueckzahlsatz("Referenzcode 12345R: betroffen sind 4.000 Fahrzeuge.")
      and not tr._ist_stueckzahlsatz("Betroffen sind 5.000 Fahrzeuge, bei denen die Kraftstoffleitung undicht werden kann.")
      and not tr._ist_stueckzahlsatz("Betroffen sind Fahrzeuge der Baujahre 2020 bis 2022.")
      and not tr._ist_stueckzahlsatz("Der Rückruf betrifft Fahrzeuge mit 150 PS."))
# SYNTHETISCH: zwei verschiedene Aktionen mit Stückzahl, Defekt und eigener Kennung bleiben getrennt
_ZWEI = ("Ein Rückruf für den Mazda CX-5 betrifft 5.000 Fahrzeuge, bei denen die Kraftstoffleitung undicht werden kann"
         "{k1}. Ein zweiter Rückruf für den Mazda CX-5 betrifft 3.000 Fahrzeuge wegen einer defekten Bremsleitung{k2}.")


def zwei_aktionen(k1="", k2=""):
    ab: list[dict] = []
    return tr._extrahiere_fakten([t("https://www.adac.de/news/rueckruf-mazda-cx-5-zwei-aktionen", "Mazda CX-5: zwei Rückrufe",
                                    _ZWEI.format(k1=k1, k2=k2))], "rueckruf", marke="Mazda", modell="CX-5",
                                 baujahr=2017, abgelehnt=ab)


f_m5 = zwei_aktionen(", Referenzcode 11111R", ", Referenzcode 22222R")
check("M5 Gegenprobe: zwei Aktionen mit Stückzahl, Defekt und Kennung bleiben zwei Einträge", len(f_m5) == 2,
      str([x.bauteil for x in f_m5]))
# Umgestellt mit KCR-25: ohne Kennung wurden zwei Aktionen derselben Quelle über Allerwelts-Wörter („betrifft“,
# „Fahrzeuge“) gebündelt. Verschiedene Bauteile ohne gegenseitigen Bezug bleiben jetzt getrennt.
f_m6 = zwei_aktionen()
check("M6 ohne Kennung: Kraftstoffleitung und Bremsleitung bleiben zwei Einträge", len(f_m6) == 2
      and any("brems" in (x.bauteil or "").lower() for x in f_m6), str([x.bauteil for x in f_m6]))


# ══ N) KCR-25: Aktionen derselben Quelle ohne Kennung ══════════════════════════
print("\n== N: KCR-25 Abschnittsaktionen ohne Kennung getrennt, echte Duplikate zusammengeführt ==")
f_n1, g_n1 = mz_inj()
check("N1 Mazda-Artikel: Injektorbefestigung und Injektor-Steuerkreis als zwei Aktionen",
      any("anzugsmoment" in (x.aussage or "").lower() for x in f_n1)
      and any("kurzschl" in (x.aussage or "").lower() for x in f_n1), str([x.aussage[:50] for x in f_n1]))
check("N2 keine Sammel-Schlagzeile und kein Stückzahl-Eintrag daneben",
      not any("injektor-problem" in (x.aussage or "").lower() or "61.061" in (x.aussage or "") for x in f_n1),
      str([x.aussage[:50] for x in f_n1]))
# Echte Duplikate über Quellen: derselbe Abschnittsinhalt bei einer zweiten Quelle bündelt je Aktion.
_kopie = dict(MZ_INJ, url="https://www.example-autonews.de/mazda-injektor-rueckruf")
treffer_n3, _ = tr._mit_originaltext([dict(MZ_INJ), _kopie])
ab_n3: list[dict] = []
f_n3 = tr._extrahiere_fakten(treffer_n3, "rueckruf", marke="Mazda", modell="CX-5", baujahr=2017, abgelehnt=ab_n3,
                             fuel_ziel="diesel", motor="2.2 SKYACTIV-D 150 PS, Frontantrieb", leistung_ps=150)
check("N3 echte Duplikate (zweite Quelle mit gleichem Inhalt) werden je Aktion zusammengeführt", len(f_n3) == 2,
      str([(x.bauteil, len(x.quellen)) for x in f_n3]))
# SYNTHETISCH: dieselbe Aktion innerhalb EINER Quelle zweimal beschrieben bleibt EIN Eintrag.
EINS = t("https://www.adac.de/news/rueckruf-mazda-cx-5-kraftstoffpumpe", "Rückruf Mazda CX-5: Kraftstoffpumpe",
         "Der Rückruf für den Mazda CX-5 betrifft die Kraftstoffpumpe, deren Gehäuse undicht werden kann. Beim Rückruf "
         "wird die Kraftstoffpumpe mit dem undichten Gehäuse in der Werkstatt ausgetauscht.")
ab_n4: list[dict] = []
f_n4 = tr._extrahiere_fakten([EINS], "rueckruf", marke="Mazda", modell="CX-5", baujahr=2017, abgelehnt=ab_n4)
check("N4 Gegenprobe: dieselbe Aktion zweimal in einer Quelle bleibt EIN Eintrag", len(f_n4) == 1,
      str([x.bauteil for x in f_n4]))
ZWEI_DEF = t("https://www.adac.de/news/rueckruf-mazda-cx-5-kraftstoffpumpe-zwei", "Mazda CX-5: Rückrufe zur Kraftstoffpumpe",
             "Ein Rückruf für den Mazda CX-5 betrifft die Kraftstoffpumpe, deren Gehäuse undicht werden kann. Ein weiterer "
             "Rückruf für den Mazda CX-5 betrifft die Kraftstoffpumpe wegen eines Kabelbruchs am Stecker.")
ab_n6: list[dict] = []
f_n6 = tr._extrahiere_fakten([ZWEI_DEF], "rueckruf", marke="Mazda", modell="CX-5", baujahr=2017, abgelehnt=ab_n6)
check("N6 Gegenprobe: zwei verschiedene Defekte am selben Bauteil bleiben zwei Einträge", len(f_n6) == 2,
      str([x.aussage[:40] for x in f_n6]))
check("N5 Abschnittserkennung braucht Rückrufbezug MIT Betroffenheit: Unterzeile oder Sammelzahl sind kein Anker",
      not tr._abschnitt_aktionen("Rückruf Mazda CX-5: Kurzschluss im Injektor. Die Injektoren können ausfallen.",
                                 tr._bauteil_vokabular())
      and not tr._abschnitt_aktionen("Von den beiden Rückrufen sind 61.061 Fahrzeuge betroffen. Die Injektoren können "
                                     "ausfallen.", tr._bauteil_vokabular()))

print()
if FAILS:
    print(f"EXIT 1 — {len(FAILS)} FAIL: {FAILS}")
    sys.exit(1)
print("EXIT 0 — alle Prüfungen grün")
