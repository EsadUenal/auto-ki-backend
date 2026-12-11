"""
KCR-02 / KCR-08 Nacharbeit: Bauteilangaben aus dem Inseratstext (Zahnriemen).

Befund aus der bezahlten Runde vom 06.12.2026:
  Passat (echtes Inserat): "Zahnriemen und Wasserpumpe wurden bei 178.000 km gewechselt".
    Der Bericht fragte trotzdem "Wurde die Wartung zu ‚Zahnriemen' bereits durchgeführt,
    und wenn ja, wann und bei welchem Kilometerstand?" — Tätigkeit und km gingen verloren.
  Duster (Testinserat): "Ein Nachweis zum Zahnriemenwechsel liegt nicht vor."
    Kam in keiner Ausgabe an.
Ursache: app/wartungsangabe.py erfasst nur die letzte Wartung allgemein; für Angaben zu
einem bestimmten Bauteil gab es keinen Erkennungspfad. Neu: app/bauteil_angabe.py, über
Bericht, Verkäuferfragen, Unterlagen und Modellprompt ausgegeben.

Geprüft wird:
  A  Erkennung: Passat, Duster, Gegenfälle (keine Angabe, nur erwähnt, nur geprüft,
     verneint, Zukunft, fremder Satzteil, Anhängerkupplung).
  B  Regulärer run_kaufcheck, Passat (Originalinserat): Tätigkeit + km bleiben als
     Inseratangabe stehen; der DB-Wartungspunkt wird geschärft, nicht verdoppelt; der
     DB-Bezug bleibt sichtbar; keine Fälligkeit.
  C  Regulärer run_kaufcheck, Duster (Testinserat): fehlender Nachweis bleibt sichtbar,
     Durchführung offen; keine Fälligkeit, kein "unterlassen".
  D  Gegenfälle im regulären Lauf: keine Angabe / nur erwähnt / nur geprüft -> keine
     Inserat-Zahnriemenaussage; Passat ohne Angabe -> DB-Frage unverändert.

Externe Grenzen sind gestubbt (Gemini, Tavily/Markt, technischer Webprovider).

    python scripts/test_isolated.py test_kcr_zahnriemen_angabe.py
"""
import asyncio
import datetime as dt
import os
import re
import socket
import sys

_FEHLER: list[str] = []


def check(name: str, bedingung: bool, info: str = "") -> None:
    print(f"[{'OK  ' if bedingung else 'FAIL'}] {name}" + (f"   {info}" if info and not bedingung else ""))
    if not bedingung:
        _FEHLER.append(name)


try:
    socket.create_connection(("93.184.216.34", 443), timeout=2)
    _netz_gesperrt = False
except Exception:
    _netz_gesperrt = True
check("0.1 Netzsperre aktiv", _netz_gesperrt)
check("0.2 temporäre DB", "enfal_offline_" in os.environ.get("AUTO_KI_DB_PATH", ""))
if _FEHLER:
    sys.exit(1)

# Originalinserat Passat (bezahlte Runde 06.12.2026; Kontaktdaten entfernt; Wortlaut
# ausserhalb dieser Passage nicht vollständig dokumentiert -> teilweise rekonstruiert).
PASSAT_TEXT = (
    "Rost siehe Fotos\nZahnriemen und Wasserpumpe wurden bei 178.000 km gewechselt\n\n"
    "Sonderausstattung:\nAudiosystem RCD 310 (Radio/CD-Player), Klimaautomatik, LM-Felgen 7,5x17 (Le Mans), "
    "Metallic-Lackierung, Multifunktionsanzeige Plus, Schutztuch Stoßfänger hinten\n\n"
    "Weitere Ausstattung:\nMotor 2,0 Ltr. - 103 kW TDI, Nichtraucher-Paket, Regensensor\n\n"
    "Fahrzeughistorie laut Inserat: Erstzulassung 04/2009, Fahrzeughalter 2, Scheckheftgepflegt: Ja, "
    "Nichtraucherfahrzeug: Ja, HU 07/2026, Länderversion Deutsche Ausführung.")
PASSAT_OHNE = PASSAT_TEXT.replace("Zahnriemen und Wasserpumpe wurden bei 178.000 km gewechselt\n", "")

# Testinserat Duster (Auftrag 06.12.2026, wörtlich).
DUSTER_TEXT = ("Dacia Duster, 1.5 dCi mit 115 PS und Schaltgetriebe, 85.000 km. Ein Vorbesitzer, laut "
               "Inserat unfallfrei. Öl- und Filterwechsel bei 81.000 km sind per Rechnung belegt. Für "
               "frühere Wartungen liegen nur einzelne Belege vor. Ein Nachweis zum Zahnriemenwechsel "
               "liegt nicht vor. An der Beifahrertür ist ein kleiner Kratzer. HU bis Mai 2028.")
DUSTER_SATZ = "Ein Nachweis zum Zahnriemenwechsel liegt nicht vor. "
DUSTER_OHNE = DUSTER_TEXT.replace(DUSTER_SATZ, "")

# Behauptungen, die aus einer Angabe NIE folgen dürfen (der Duster-Satz "daraus folgt weder eine
# Fälligkeit noch ..." ist die ausdrückliche Verneinung und wird vorher entfernt).
VERBOTEN = re.compile(r"(?i)überfällig|versäumt|unterlassen|ist fällig|wird fällig|fällig bei|fällig ab"
                      r"|nicht durchgeführt worden|wurde nicht gewechselt|nie gewechselt")

print("\n=== A  Erkennung ===")
from app.bauteil_angabe import extrahiere, gruppen, satz  # noqa: E402

a = extrahiere(PASSAT_TEXT)
check("A1 Passat: Zahnriemen + Wasserpumpe als Wechsel bei 178.000 km",
      [(x.bauteil, x.wechsel, x.km) for x in a] == [("Zahnriemen", True, 178000), ("Wasserpumpe", True, 178000)],
      repr(a))
check("A1 Passat: eine gemeinsame Gruppe (ein Satz)", len(gruppen(a)) == 1)
a = extrahiere(DUSTER_TEXT)
check("A2 Duster: Zahnriemen, kein Wechsel, Nachweis fehlt",
      [(x.bauteil, x.wechsel, x.km, x.nachweis) for x in a] == [("Zahnriemen", False, None, "fehlt")], repr(a))
check("A2 Duster: Öl-/Filterwechsel ist keine Bauteilangabe", all(x.bauteil == "Zahnriemen" for x in a))
GEGEN = [
    ("keine Angabe", DUSTER_OHNE),
    ("nur erwähnt", "Der Zahnriemen ist ein Verschleißteil."),
    ("nur geprüft", "Zahnriemen geprüft."),
    ("nur kontrolliert mit km", "Der Zahnriemen wurde bei 90.000 km kontrolliert."),
    ("verneint", "Zahnriemen wurde noch nicht gewechselt."),
    ("Zukunft", "Nächster Zahnriemenwechsel bei 210.000 km."),
    ("fällig", "Zahnriemenwechsel fällig."),
    ("fremder Satzteil", "Bremsen neu, Zahnriemen bei 180.000 km."),
    ("Anhängerkupplung", "Anhängerkupplung neu montiert."),
    ("Steuerkette statt Zahnriemen", "Fahrzeug ohne Zahnriemen, mit Steuerkette."),
]
for name, text in GEGEN:
    check(f"A3 Gegenfall {name}: keine Angabe", extrahiere(text) == [], repr(extrahiere(text)))
ECHT = [
    ("Zahnriemenwechsel bei 120.000 km, Rechnung liegt vor.", ("Zahnriemen", True, 120000, None, "vorhanden")),
    ("Zahnriemen neu (03/2024).", ("Zahnriemen", True, None, "03/2024", None)),
    ("Zahnriemen gewechselt, aber kein Nachweis vorhanden.", ("Zahnriemen", True, None, None, "fehlt")),
    ("Inspektion neu, Zahnriemen und Wasserpumpe bei 178.000 km gewechselt.", ("Zahnriemen", True, 178000, None, None)),
]
for text, soll in ECHT:
    x = extrahiere(text)
    check(f"A4 echt: {text[:45]}", bool(x) and (x[0].bauteil, x[0].wechsel, x[0].km, x[0].datum, x[0].nachweis) == soll,
          repr(x))
for g in gruppen(extrahiere(PASSAT_TEXT)) + gruppen(extrahiere(DUSTER_TEXT)):
    s = satz(g).replace("daraus folgt weder eine Fälligkeit noch, dass er unterblieben ist", "")
    check(f"A5 Satz ohne Fälligkeit/Unterlassung: {s[:40]}", not VERBOTEN.search(s), s)


def passat(**kw):
    from app.models import KaufCheckRequest
    base = dict(marke="Volkswagen", modell="Passat", baujahr=2009, kilometerstand=235000,
                motor="2.0 TDI 140 PS", kraftstoff="diesel", leistung_ps=140, getriebe="manuell",
                ausstattung=["Klimaautomatik", "LM-Felgen 7,5x17", "Anhängerkupplung", "Tempomat",
                             "Audiosystem RCD 310 (Radio/CD)", "Nebelscheinwerfer", "Regensensor",
                             "Lichtsensor", "Armlehne", "Nichtraucher-Paket"],
                preis_eur=2500, beschreibung=PASSAT_TEXT, unfallfrei="unbekannt",
                tuev_bis="07/2026", verkaeuferart="haendler", servicehistorie="vollstaendig_angegeben")
    base.update(kw)
    return KaufCheckRequest(**base)


def duster(**kw):
    from app.models import KaufCheckRequest
    base = dict(marke="Dacia", modell="Duster", baujahr=2018, kilometerstand=85000,
                motor="1.5 dCi 115 PS, Frontantrieb", kraftstoff="diesel", leistung_ps=115, getriebe="manuell",
                ausstattung=["Klimaanlage", "Navigation", "Rückfahrkamera", "Tempomat", "Bluetooth"],
                preis_eur=11900, beschreibung=DUSTER_TEXT, unfallfrei="ja", vorbesitzer=1,
                tuev_bis="05/2028", verkaeuferart="privat", servicehistorie="teilweise")
    base.update(kw)
    return KaufCheckRequest(**base)


async def lauf(r):
    from app import kaufcheck as kc
    from app.models import KaufCheckResponse
    from app.technical_research import FixtureTechnicalResearchProvider, recherchiere_technisch

    orig = (kc.call_gemini_json, kc.recherchiere_technisch, kc.tavily_search_with_fallback,
            kc.marktpreis_recherche_moeglich, kc.vertiefe_marktrecherche, kc._heute)
    prov = FixtureTechnicalResearchProvider({})

    async def gemini(system, user):
        return {"risiko_evidence_ids": []}

    async def verboten(*a, **k):
        raise AssertionError("Marktprovider darf nicht laufen")

    async def technik(rq, br, info, brg, mm, provider=None):
        return await recherchiere_technisch(rq, br, info, brg, mm, provider=prov)

    kc.call_gemini_json, kc.recherchiere_technisch = gemini, technik
    kc.tavily_search_with_fallback, kc.vertiefe_marktrecherche = verboten, verboten
    kc.marktpreis_recherche_moeglich = lambda *a: False
    kc._heute = lambda: dt.date(2026, 12, 6)
    try:
        return KaufCheckResponse(**await kc.run_kaufcheck(r))
    finally:
        (kc.call_gemini_json, kc.recherchiere_technisch, kc.tavily_search_with_fallback,
         kc.marktpreis_recherche_moeglich, kc.vertiefe_marktrecherche, kc._heute) = orig


def texte(res, bereich: str) -> list[str]:
    b = (res.kaufaktionen.model_dump() if res.kaufaktionen else {}).get(bereich) or {}
    return [" ".join(str(p.get(k) or "") for k in ("titel", "aktion", "hinweis"))
            for g in ("basis", "fahrzeugspezifisch") for p in b.get(g) or []]


def zr(zeilen) -> list[str]:
    return [z for z in zeilen if re.search(r"(?i)zahnriemen", z)]


def ohne_verneinung(z: str) -> str:
    return z.replace("daraus folgt weder eine Fälligkeit noch, dass er unterblieben ist", "")


from app.kaufcheck import _format_inserat  # noqa: E402

print("\n=== B  Passat, regulärer KaufCheck ===")
res = asyncio.run(lauf(passat()))
bericht = res.bericht or ""
fragen, doks = zr(texte(res, "verkaeuferfragen")), zr(texte(res, "dokumente"))
ANGABE = "Laut Inserat Zahnriemen und Wasserpumpe bei rund 178.000 km gewechselt"
check("B1 Bericht nennt Tätigkeit und km als Inseratangabe", ANGABE in bericht)
check("B1 Bericht kennzeichnet sie als ungeprüft", "Angabe des Inserats, kein geprüfter Nachweis" in bericht)
check("B2 alte Frage 'Wurde die Wartung … bereits durchgeführt' ist weg",
      "Wurde die Wartung zu „Zahnriemen“ bereits durchgeführt" not in bericht
      and not any("bereits durchgeführt" in f for f in fragen), str(fragen))
check("B3 genau eine Zahnriemen-Verkäuferfrage", len(fragen) == 1, str(fragen))
check("B3 Frage verlangt den Beleg zur Angabe bei 178.000 km",
      bool(fragen) and "Rechnung zum laut Inserat bei rund 178.000 km angegebenen Wechsel" in fragen[0], str(fragen))
check("B4 genau eine Zahnriemen-Unterlage", len(doks) == 1, str(doks))
check("B4 Unterlage: Beleg zum angegebenen Wechsel, Angabe allein belegt nichts",
      bool(doks) and "Beleg zum angegebenen Wechsel" in doks[0] and "belegt nicht" in doks[0], str(doks))
check("B5 DB-Bezug bleibt (alternative Angaben, ungeprüft, nicht ausgewählt)",
      bool(fragen) and "120.000 km (PD) / 180.000 km (CR)" in fragen[0] and "ungeprüft" in fragen[0])
check("B6 keine Fälligkeit/Unterlassung in Zahnriemen-Ausgaben",
      not any(VERBOTEN.search(z) for z in zr(bericht.splitlines()) + fragen + doks))
check("B7 Modellprompt trägt die Bauteilangabe als Angabe",
      "Bauteilangabe laut Inserat: " + ANGABE in _format_inserat(passat()))

lk = res.laufleistungskontext.model_dump()
zh = [w for w in lk["wartungshinweise"] if "Zahnriemen" in w["bauteil"]]
check("B8 Laufleistungskontext: genau ein Zahnriemen-Wartungspunkt (kein zweiter)", len(zh) == 1, str(zh)[:200])
hw = zh[0]["hinweis"] if zh else ""
check("B8 Hinweis trägt die Inseratangabe inkl. Wasserpumpe, als Angabe ohne Nachweis",
      ANGABE in hw and "kein geprüfter Nachweis" in hw, hw[-300:])
check("B8 alter Satz 'ob die Arbeit bereits erledigt ist, geht … nicht hervor' steht nicht mehr neben der Angabe",
      "ob die Arbeit bereits erledigt ist" not in hw)
check("B8 DB-Bezug im Hinweis bleibt unbewertet (keine Auswahl, keine Fälligkeit)",
      "120.000 km (PD) / 180.000 km (CR)" in hw and "keine wird ausgewählt" in hw and not VERBOTEN.search(hw))
from app.laufleistung import prompt_block  # noqa: E402
check("B9 Modellkontext (Laufleistungs-Block) trägt dieselbe Angabe",
      ANGABE in prompt_block(res.laufleistungskontext))

print("\n=== C  Duster, regulärer KaufCheck ===")
res = asyncio.run(lauf(duster()))
bericht = res.bericht or ""
fragen, doks = zr(texte(res, "verkaeuferfragen")), zr(texte(res, "dokumente"))
check("C1 Bericht: kein Nachweis zum Zahnriemenwechsel laut Inserat",
      "Laut Inserat liegt kein Nachweis zum Zahnriemenwechsel vor" in bericht)
check("C1 Bericht: Durchführung offen", "Ob und wann der Wechsel durchgeführt wurde, ist damit offen" in bericht)
check("C2 eine Verkäuferfrage zum Zahnriemen", len(fragen) == 1
      and "Wurde der Zahnriemen schon gewechselt" in fragen[0], str(fragen))
check("C3 eine Unterlage: Nachweis laut Inserat nicht vorhanden", len(doks) == 1
      and "Nachweis zum Zahnriemenwechsel: laut Inserat nicht vorhanden" in doks[0], str(doks))
check("C4 keine Fälligkeit/Unterlassung abgeleitet",
      not any(VERBOTEN.search(ohne_verneinung(z)) for z in zr(bericht.splitlines()) + fragen + doks),
      str([z for z in zr(bericht.splitlines()) + fragen + doks if VERBOTEN.search(ohne_verneinung(z))]))
check("C6 Duster: kein Zahnriemen-Wartungspunkt im Laufleistungskontext (kein zweiter Punkt)",
      not any("Zahnriemen" in w["bauteil"] for w in res.laufleistungskontext.model_dump()["wartungshinweise"])
      if res.laufleistungskontext else True)
check("C5 letzte Wartung (Ölwechsel 81.000 km) bleibt unverändert erkannt",
      "Letzte Wartung laut Inserat bei rund 81.000 km" in bericht)

print("\n=== D  Gegenfälle im regulären Lauf ===")
for name, text in (("keine Angabe", DUSTER_OHNE),
                   ("nur erwähnt", DUSTER_OHNE + " Der Zahnriemen ist ein Verschleißteil."),
                   ("nur geprüft", DUSTER_OHNE + " Zahnriemen bei 80.000 km geprüft.")):
    res = asyncio.run(lauf(duster(beschreibung=text)))
    alle = zr((res.bericht or "").splitlines()) + zr(texte(res, "verkaeuferfragen")) + zr(texte(res, "dokumente"))
    check(f"D1 Duster {name}: keine Inserat-Zahnriemenaussage",
          not any("Laut Inserat" in z and "ahnriemen" in z for z in alle), str(alle)[:300])
    check(f"D1 Duster {name}: kein angeblicher Wechsel/fehlender Nachweis",
          not any(re.search(r"gewechselt\.|kein Nachweis zum Zahnriemen", z) for z in alle), str(alle)[:300])
res = asyncio.run(lauf(passat(beschreibung=PASSAT_OHNE)))
fragen = zr(texte(res, "verkaeuferfragen"))
check("D2 Passat ohne Angabe: DB-Frage unverändert",
      len(fragen) == 1 and "Wurde die Wartung zu „Zahnriemen“ bereits durchgeführt" in fragen[0], str(fragen))
check("D2 Passat ohne Angabe: keine Inseratangabe erfunden", "Laut Inserat Zahnriemen" not in (res.bericht or ""))

print(f"\n{'ALLE OK' if not _FEHLER else f'{len(_FEHLER)} FEHLER'}")
sys.exit(1 if _FEHLER else 0)
