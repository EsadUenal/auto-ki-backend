"""
KCR-10: Getriebeart aus dem Inseratstext — nur aus echten Getriebeworten.

Befund aus der bezahlten Runde vom 06.12.2026 (Passat, echtes Inserat): Die Sonder-
ausstattung "Klimaautomatik" im Inseratstext galt als Automatik-Angabe und erzeugte
gegen die Auswahl "manuell" einen Getriebewiderspruch. Ursache: app/getriebe.py
verglich per Teilwort ("automatik" in "klimaautomatik", "wandler" in
"spannungswandler", "schalter" in "lichtschalter").

Geprüft wird:
  A  Texterkennung: Teilwörter, Bindestrich-Zusammensetzungen, echte Angaben,
     unveränderte Klassifikation aller Getriebe-Optionen im Seed.
  B  Regulärer run_kaufcheck, Passat mit dem Originalinserat:
     B1 Auswahl manuell  -> kein Widerspruch, Schaltgetriebe-Prüftexte.
     B2 Feld leer        -> keine Automatik/DSG abgeleitet (Kontext, Bericht,
                            Verkäuferfragen, Besichtigung/Probefahrt).
  C  Spannungswandler im Text, Feld leer -> keine Automatik.
  D  Echte Angaben bleiben: DSG im Text gegen Auswahl manuell -> Widerspruch;
     DSG im Text bei leerem Feld -> Automatik-Prüftexte.
  E  "manuelle Klimaanlage" gegen Auswahl Automatik -> kein Widerspruch.

Externe Grenzen sind gestubbt (Gemini, Tavily/Markt, technischer Webprovider).

    python scripts/test_isolated.py test_kcr10_getriebe.py
"""
import asyncio
import datetime as dt
import json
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

# Originalinserat (Passat, bezahlte Runde 06.12.2026; Kontaktdaten entfernt).
PASSAT_TEXT = (
    "Rost siehe Fotos\nZahnriemen und Wasserpumpe wurden bei 178.000 km gewechselt\n\n"
    "Sonderausstattung:\nAudiosystem RCD 310 (Radio/CD-Player), Klimaautomatik, LM-Felgen 7,5x17 (Le Mans), "
    "Metallic-Lackierung, Multifunktionsanzeige Plus, Schutztuch Stoßfänger hinten\n\n"
    "Weitere Ausstattung:\nMotor 2,0 Ltr. - 103 kW TDI, Nichtraucher-Paket, Regensensor\n\n"
    "Fahrzeughistorie laut Inserat: Erstzulassung 04/2009, Fahrzeughalter 2, Scheckheftgepflegt: Ja, "
    "Nichtraucherfahrzeug: Ja, HU 07/2026, Länderversion Deutsche Ausführung.")

print("\n=== A  Texterkennung ===")
from app.getriebe import aus_text, aus_db, normalisiere  # noqa: E402

FAELLE = [
    ("Ausstattung: Klimaautomatik, Tempomat", None),
    ("2-Zonen-Klima-Automatik", None),
    ("Fahrlicht-Automatik, Lichtautomatik", None),
    ("Spannungswandler wurde getauscht", None),
    ("Lichtschalter neu, Einschaltung der Heizung", None),
    ("manuelle Klimaanlage", None),
    (PASSAT_TEXT, None),
    ("Automatikgetriebe", "automatik"),
    ("8-Gang-Automatik", "automatik"),
    ("7-Gang-DSG", "automatik"),
    ("DSG-Getriebe", "automatik"),
    ("Wandlerautomatik", "automatik"),
    ("Doppelkupplungsgetriebe", "automatik"),
    ("8-Gang-M-Steptronic", "automatik"),
    ("S tronic", "automatik"),
    ("Schaltgetriebe", "manuell"),
    ("6-Gang-Schaltgetriebe", "manuell"),
    ("6-Gang Handschaltung", "manuell"),
    ("manuelles Getriebe", "manuell"),
    ("Getriebe: manuell", "manuell"),
    ("Automatik und Handschalter", None),          # widersprüchlicher Text bleibt None
    ("Klimaautomatik, 6-Gang Schaltgetriebe", "manuell"),
    ("Klimaautomatik, 7-Gang DSG", "automatik"),
]
for text, soll in FAELLE:
    ist = aus_text(text)
    check(f"A {text[:45]!r} -> {soll}", ist == soll, f"ist {ist}")
check("A strukturiertes Feld 'Automatik' / 'Manuell'",
      normalisiere("Automatik") == "automatik" and normalisiere("Manuell") == "manuell")


def _seed_optionen() -> set[str]:
    from pathlib import Path
    t = Path("db/seed_fahrzeugdaten.sql").read_text(encoding="utf-8")
    werte: set[str] = set()
    for m in re.finditer(r"'(\[[^\]']*\])'", t):
        try:
            arr = json.loads(m.group(1))
        except ValueError:
            continue
        if arr and all(isinstance(x, str) for x in arr) and any(
                re.search(r"(?i)gang|automat|dsg|tronic|cvt|manuell|schalt|getriebe", x) for x in arr):
            werte.update(arr)
    return werte


# Die Getriebe-Optionen sind ausschließlich Getriebeangaben: jede, die vorher eine
# Art bekam, muss sie behalten (Stichprobe der gemessenen Vorher-Klassifikation).
_seed = _seed_optionen()
_erwartet = {"6-Gang Manuell": "manuell", "7-Gang DSG": "automatik", "8-Gang-M-Steptronic": "automatik",
             "8-Stufen-Automatik": "automatik", "CVT": "automatik", "Multitronic": "automatik"}
check("A Seed: 141 Getriebe-Optionen gelesen", len(_seed) >= 100, str(len(_seed)))
check("A Seed: Stichprobe unverändert klassifiziert",
      all(normalisiere(k) == v for k, v in _erwartet.items() if k in _seed),
      str({k: normalisiere(k) for k in _erwartet if k in _seed}))
check("A aus_db: gemischte Optionen bleiben None",
      aus_db({"getriebe": ["6-Gang Manuell", "6-Gang DSG"]}) is None)


def req(**kw):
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


def bereich_texte(res, bereich: str) -> list[str]:
    ka = (res.kaufaktionen or {})
    b = ka.get(bereich) if isinstance(ka, dict) else getattr(ka, bereich, None)
    b = b.model_dump() if hasattr(b, "model_dump") else (b or {})
    out = []
    for gruppe in ("basis", "fahrzeugspezifisch", "punkte", "items"):
        for p in b.get(gruppe) or []:
            out.append(" ".join(str(p.get(k) or "") for k in ("titel", "aktion", "hinweis")))
    return out


def widerspruch(res) -> list[str]:
    return [k.titel for k in res.key_findings or [] if "Getriebe" in (k.titel or "")]


AUTO_PROBE = "Automatikgetriebe soll ohne"
SCHALT_PROBE = "auf Rupfen sowie den Greifpunkt der Kupplung"   # nur im Schaltgetriebe-Zweig
NEUTRAL_PROBE = "bei Handschaltung auf Rupfen"                  # neutraler Katalogtext


def alle_texte(res) -> str:
    teile = [res.bericht or "", json.dumps(res.fahrzeugkontext.model_dump() if res.fahrzeugkontext else {}, ensure_ascii=False),
             " ".join(res.empfehlung_gruende or [])]
    for bereich in ("besichtigung", "probefahrt", "verkaeuferfragen", "dokumente"):
        teile.extend(bereich_texte(res, bereich))
    return "\n".join(teile)


def getriebe_zeilen(res) -> list[str]:
    return [z for z in (res.bericht or "").splitlines() if "etriebe" in z]


print("\n=== B  Passat, Originalinserat ===")
r1 = asyncio.run(lauf(req()))
vi1 = r1.vehicle_identity or {}
check("B1.1 Auswahl manuell: kein Getriebewiderspruch", not widerspruch(r1), str(widerspruch(r1)))
check("B1.2 Getriebe manuell in der Identität", vi1.get("transmission") == "manuell", str(vi1.get("transmission")))
_p1 = " ".join(bereich_texte(r1, "probefahrt"))
check("B1.3 Probefahrt: Schaltgetriebe-Prüftext, kein Automatik-Prüftext",
      SCHALT_PROBE in _p1 and AUTO_PROBE not in _p1)
check("B1.4 Bericht ohne Widerspruchszeile zum Getriebe",
      "widerspricht dem Inseratstext" not in (r1.bericht or ""), str(getriebe_zeilen(r1)))

r2 = asyncio.run(lauf(req(getriebe=None)))
vi2 = r2.vehicle_identity or {}
fe2 = (vi2.get("field_evidence") or {}).get("transmission") or {}
check("B2.1 Feld leer: Identität leitet keine Automatik ab",
      vi2.get("transmission") != "automatik" and fe2.get("value") != "automatik", json.dumps(fe2, ensure_ascii=False)[:300])
_p2 = " ".join(bereich_texte(r2, "probefahrt"))
check("B2.2 Probefahrt: neutraler Text, weder Automatik- noch Schaltgetriebe-Zweig",
      NEUTRAL_PROBE in _p2 and AUTO_PROBE not in _p2 and SCHALT_PROBE not in _p2)
# Gemeldete DSG-Punkte der Baureihe bleiben, aber nur als Bedingung ("Falls DSG-Getriebe
# verbaut"): sie behaupten keine Getriebeart dieses Fahrzeugs.
def unbedingt_automatik(texte: list[str]) -> list[str]:
    return [x for x in texte if re.search(r"(?i)automatikgetriebe|\bdsg\b", x)
            and not re.search(r"(?i)falls[^.]{0,20}(dsg|automatik)", x)]


_t2_zeilen = (r2.bericht or "").splitlines() + [x for b in ("verkaeuferfragen", "besichtigung", "dokumente")
                                                for x in bereich_texte(r2, b)]
check("B2.3 Bericht: 'Getriebe: nicht sicher bekannt', kein Getriebewiderspruch",
      "- Getriebe: nicht sicher bekannt." in (r2.bericht or "") and not widerspruch(r2), str(getriebe_zeilen(r2)))
check("B2.4 Bericht/Fragen/Besichtigung/Unterlagen nennen DSG/Automatik nur als Bedingung",
      not unbedingt_automatik(_t2_zeilen), str(unbedingt_automatik(_t2_zeilen))[:400])
check("B2.5 Fahrzeugkontext nennt kein Getriebe des Fahrzeugs",
      not re.search(r"(?i)automatik|\bdsg\b", json.dumps(r2.fahrzeugkontext.model_dump() if r2.fahrzeugkontext
                                                          else {}, ensure_ascii=False)))

print("\n=== C  Spannungswandler ===")
r3 = asyncio.run(lauf(req(getriebe=None, ausstattung=[], beschreibung="Spannungswandler wurde 2025 getauscht. "
                                                                    "Lichtschalter neu.")))
vi3 = r3.vehicle_identity or {}
_p3 = " ".join(bereich_texte(r3, "probefahrt"))
check("C1 keine Automatik, kein Schaltgetriebe aus Teilwörtern",
      vi3.get("transmission") is None and AUTO_PROBE not in _p3 and SCHALT_PROBE not in _p3,
      str(vi3.get("transmission")))

print("\n=== D  Echte Angaben bleiben erkannt ===")
r4 = asyncio.run(lauf(req(beschreibung=PASSAT_TEXT + "\nGetriebe: 6-Gang DSG.")))
check("D1 DSG im Text gegen Auswahl manuell: Widerspruch bleibt",
      "Getriebe-Angabe widerspricht dem Inseratstext" in widerspruch(r4), str(widerspruch(r4)))
r5 = asyncio.run(lauf(req(getriebe=None, beschreibung=PASSAT_TEXT + "\nGetriebe: 6-Gang DSG.")))
_p5 = " ".join(bereich_texte(r5, "probefahrt"))
check("D2 DSG im Text bei leerem Feld: Automatik-Prüftexte", AUTO_PROBE in _p5 and SCHALT_PROBE not in _p5)
r6 = asyncio.run(lauf(req(getriebe=None, beschreibung=PASSAT_TEXT + "\n6-Gang-Schaltgetriebe.")))
_p6 = " ".join(bereich_texte(r6, "probefahrt"))
check("D3 Schaltgetriebe im Text bei leerem Feld: Schaltgetriebe-Prüftexte",
      SCHALT_PROBE in _p6 and AUTO_PROBE not in _p6)

print("\n=== E  Ausstattungsadjektiv ===")
r7 = asyncio.run(lauf(req(getriebe="automatik", ausstattung=[],
                          beschreibung="Manuelle Klimaanlage, Klima-Automatik defekt.")))
check("E1 'manuelle Klimaanlage' gegen Auswahl Automatik: kein Widerspruch", not widerspruch(r7),
      str(widerspruch(r7)))

print()
if _FEHLER:
    print(f"{len(_FEHLER)} FEHLER: {_FEHLER}")
    sys.exit(1)
print("Alle KCR-10-Checks bestanden.")
