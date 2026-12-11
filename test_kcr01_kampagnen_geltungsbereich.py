"""KCR-01: belegter Geltungsbereich einer Rückrufkampagne im KaufCheck.

KBA 8322 (Opel, Hauptbremszylinder, E181803130 / 18-C-120) nennt amtlich keine
Eingrenzung ("N/A"). Die Kampagnenmitteilung von Opel (Safety Gate
A12/2019/18) begrenzt sie auf Astra K 1.6 Diesel mit Schaltgetriebe,
Modelljahre 2016-2018. Ohne diese Angabe erschien die Aktion im KaufCheck eines
Astra K 1.4 Turbo Benziners (echter Lauf 06.12.2026, 12:05:48 UTC).

Lauf: python scripts/test_isolated.py test_kcr01_kampagnen_geltungsbereich.py
(Netzsperre und temporäre DB vor jedem App-Import; der Test prüft beides
zusätzlich selbst). Nur die externen Grenzen sind gestubbt (Gemini,
Tavily/Marktprovider, technischer Web-Provider). Die KBA-Zeilen sind wörtlich
aus dem KBA-Export und laufen über den normalen Importpfad.

  V   Vorher: ohne hinterlegten Geltungsbereich erscheint 8322 beim 1.4 Turbo
  1   Astra 1.4 Turbo Benzin (Originaleingaben, nur Inseratangaben): 8322 bleibt,
      Betroffenheit offen. Ausschluss nur mit Beleg am Fahrzeug (1F; im Test in die
      Identität eingesetzt, der KaufCheck erfasst heute weder FIN noch Papiere)
  2   Astra K 1.6 Diesel manuell: 8322 sichtbar, Betroffenheit ohne FIN offen
  3   unklare Variante: kein Ausschluss, keine bestätigte Betroffenheit
  4   andere Kampagne (Test-Eintrag) prüft die allgemeine Regel; unabhängige
      Kampagne ohne Einschränkung bleibt
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import socket
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_FEHLER: list[str] = []


def check(name: str, bedingung: bool, info: str = "") -> None:
    print(f"[{'OK  ' if bedingung else 'FAIL'}] {name}" + (f"  -- {info}" if info and not bedingung else ""))
    if not bedingung:
        _FEHLER.append(name)


# ── Isolation belegen (vor den App-Importen) ─────────────────────────────────
try:
    socket.create_connection(("93.184.216.34", 443), timeout=2)
    netz_gesperrt = False
except Exception:
    netz_gesperrt = True
check("I1 Netzsperre aktiv (Verbindungsversuch nach außen scheitert)", netz_gesperrt)
_db = Path(os.environ.get("AUTO_KI_DB_PATH", ""))
_live = (Path(os.environ.get("LOCALAPPDATA", "")) / "auto-ki-backend").resolve()
check("I2 temporäre DB, nicht die Live-DB",
      bool(str(_db)) and _live not in _db.resolve().parents and "enfal_offline_" in str(_db), str(_db))
if _FEHLER:
    sys.exit(1)

from app import database  # noqa: E402
from app import kaufcheck as kc  # noqa: E402
from app import rueckruf_geltungsbereich as gb  # noqa: E402
from app.kba_recall_refresh import (apply_canonical_sync, apply_sync,  # noqa: E402
                                    plane_canonical_sync, plane_sync)
from app.models import KaufCheckRequest, KaufCheckResponse  # noqa: E402
from app.technical_research import FixtureTechnicalResearchProvider, recherchiere_technisch  # noqa: E402
from app.vehicle_identity import VehicleIdentity  # noqa: E402

_HOTLINE = "Bitte kontaktieren Sie den Fahrzeughersteller oder eine Vertragswerkstatt."
# Wörtlich aus dem KBA-Gesamtexport (leere Felder weggelassen).
KBA = {
    "8322": {
        "KBA-Referenznummer": "8322", "Rückrufcode des Herstellers": "E181803130 (18-C-120)",
        "Veröffentlichungsdatum": "2018-12-11", "Marke": "OPEL", "Modell": "ASTRA",
        "Mangelbezeichnung": "Fehlerhafte Hauptbremszylinder können zu Funktionseinschränkungen der Bremse führen.",
        "Produktionszeitraum von": "2015", "Produktionszeitraum bis": "2018",
        "Hotline des Herstellers": _HOTLINE, "Rückrufseite des Herstellers": "N/A",
        "Mangelbeschreibung": "Fehlerhafte Hauptbremszylinder können zu Funktionseinschränkungen der Bremse führen.",
        "Mögliche Eingrenzung der betroffenen Modelle": "N/A",
        "Bekannte Vorfälle mit Sach- und/oder Personenschäden": "N/A",
        "Anzahl potentiell betroffene Fahrzeugteile und Fahrzeugzubehör weltweit": "179195",
        "Anzahl potentiell betroffene Fahrzeugteile und Fahrzeugzubehör deutschlandweit": "39469",
        "Überwachung der Rückrufaktion durch das KBA": "nicht überwacht"},
    "6238": {
        "KBA-Referenznummer": "6238", "Rückrufcode des Herstellers": "58D2",
        "Veröffentlichungsdatum": "2016-07-11", "Marke": "SKODA", "Modell": "OCTAVIA, CITIGO, RAPID",
        "Mangelbezeichnung": ("Bauteilfehler in mechanischer Kindersicherung kann dazu führen, dass sich die "
                              "Kindersicherung durch Erschütterungen selbstständig deaktiviert."),
        "Produktionszeitraum von": "2015", "Produktionszeitraum bis": "2016",
        "Hotline des Herstellers": "08004424246", "Rückrufseite des Herstellers": "N/A",
        "Mangelbeschreibung": ("Bauteilfehler in mechanischer Kindersicherung kann dazu führen, dass sich die "
                               "Kindersicherung durch Erschütterungen selbstständig deaktiviert."),
        "Titel der Maßnahme": "N/A",
        "Beschreibung der Maßnahme": ("Bei den betroffenen Fahrzeugen wird die Funktion der Kindersicherung "
                                      "geprüft undgegebenenfalls betroffene Türschlösser ersetzt."),
        "Mögliche Eingrenzung der betroffenen Modelle": "N/A",
        "Bekannte Vorfälle mit Sach- und/oder Personenschäden": "N/A",
        "Anzahl potentiell betroffene Fahrzeugteile und Fahrzeugzubehör weltweit": "51509",
        "Anzahl potentiell betroffene Fahrzeugteile und Fahrzeugzubehör deutschlandweit": "10000",
        "Überwachung der Rückrufaktion durch das KBA": "überwacht"},
    "16712R": {
        "KBA-Referenznummer": "16712R", "Rückrufcode des Herstellers": "69PC",
        "Veröffentlichungsdatum": "2026-09-07", "Marke": "SKODA",
        "Modell": "FABIA, RAPID, YETI, OCTAVIA, SUPERB, CITIGO, KODIAQ, ROOMSTER",
        "Mangelbezeichnung": "Takata Gasgenerator, Überdruckreaktion bei Auslösung",
        "Produktionszeitraum von": "23.05.2016", "Produktionszeitraum bis": "07.12.2017",
        "Hotline des Herstellers": "08004424244", "Rückrufseite des Herstellers": "N/A",
        "Mangelbeschreibung": ("Fehler im Gasgenerator des Fahrerairbags kann bei Airbagauslösung zu "
                               "unkontrollierter Entfaltung und zum Lösen von Metallfragmenten führen, die die "
                               "Insassen verletzen können."),
        "Titel der Maßnahme": "N/A", "Beschreibung der Maßnahme": "Austausch Fahrerairbag.",
        "Mögliche Eingrenzung der betroffenen Modelle": "N/A",
        "Bekannte Vorfälle mit Sach- und/oder Personenschäden": "N/A",
        "Anzahl potentiell betroffene Fahrzeugteile und Fahrzeugzubehör weltweit": "77360",
        "Anzahl potentiell betroffene Fahrzeugteile und Fahrzeugzubehör deutschlandweit": "7925",
        "Überwachung der Rückrufaktion durch das KBA": "in Untersuchung"},
}

zeilen = list(KBA.values())
with database.get_conn() as conn:
    apply_sync(conn, plane_sync(zeilen), heute="2026-12-06")
    apply_canonical_sync(conn, plane_canonical_sync(zeilen), heute="2026-12-06")
    conn.commit()


async def lauf(req) -> KaufCheckResponse:
    orig = (kc.call_gemini_json, kc.recherchiere_technisch, kc.tavily_search_with_fallback,
            kc.marktpreis_recherche_moeglich, kc.vertiefe_marktrecherche, kc._heute)
    prov = FixtureTechnicalResearchProvider({})

    async def gemini(system, user):
        return {"risiko_evidence_ids": []}

    async def verboten(*a, **k):
        raise AssertionError("Marktprovider darf nicht laufen")

    async def technik(r, br, info, brg, mm, provider=None):
        return await recherchiere_technisch(r, br, info, brg, mm, provider=prov)

    kc.call_gemini_json, kc.recherchiere_technisch = gemini, technik
    kc.tavily_search_with_fallback, kc.vertiefe_marktrecherche = verboten, verboten
    kc.marktpreis_recherche_moeglich = lambda *a: False
    kc._heute = lambda: dt.date(2026, 12, 6)
    try:
        return KaufCheckResponse(**await kc.run_kaufcheck(req))
    finally:
        (kc.call_gemini_json, kc.recherchiere_technisch, kc.tavily_search_with_fallback,
         kc.marktpreis_recherche_moeglich, kc.vertiefe_marktrecherche, kc._heute) = orig


def run(req) -> KaufCheckResponse:
    return asyncio.run(lauf(req))


def mit_fahrzeugbeleg(req) -> KaufCheckResponse:
    """Regulärer Lauf, bei dem Kraftstoff und Motor als am Fahrzeug belegt gelten.
    TEST-EINSATZ: es gibt derzeit keine Eingabe, die diesen Beleg erzeugt."""
    original = VehicleIdentity.from_check_context.__func__

    def belegt(cls, baureihe, motor_match, r):
        ident = original(cls, baureihe, motor_match, r)
        for feld in ("fuel", "engine_name"):
            ident.field_evidence[feld] = {**ident.field_evidence[feld], "confirmed_by": ["fin"]}
        return ident

    VehicleIdentity.from_check_context = classmethod(belegt)
    try:
        return run(req)
    finally:
        VehicleIdentity.from_check_context = classmethod(original)


def sichtbar(res: KaufCheckResponse) -> dict[str, str]:
    """Alle fahrzeugbezogenen Ausgaben als Text je Abschnitt."""
    ka = res.kaufaktionen.model_dump() if res.kaufaktionen else {}
    return {
        "Rückrufabschnitt/Insights": json.dumps([i.model_dump() for i in res.insights], ensure_ascii=False),
        "Risiken/Key Findings": json.dumps([f.model_dump() for f in res.key_findings], ensure_ascii=False),
        "Begründung": json.dumps(res.empfehlung_gruende, ensure_ascii=False) + (res.empfehlung_hinweis or ""),
        "Priorisierung/Kaufaktionen": json.dumps({k: ka.get(k) for k in ("besichtigung", "probefahrt")},
                                                 ensure_ascii=False),
        "Verkäuferfragen": json.dumps(ka.get("verkaeuferfragen"), ensure_ascii=False),
        "Unterlagen": json.dumps(ka.get("dokumente"), ensure_ascii=False),
        "Bericht": res.bericht or "",
    }


def rueckruf(res, ref: str):
    return [i for i in res.insights if i.kategorie == "rueckruf"
            and any(q.ref == ref for q in i.quellen)]


def fragen(res) -> list:
    ka = res.kaufaktionen
    return list(ka.verkaeuferfragen.fahrzeugspezifisch) + list(ka.verkaeuferfragen.basis)


def dokumente(res) -> list:
    ka = res.kaufaktionen
    return list(ka.dokumente.fahrzeugspezifisch) + list(ka.dokumente.basis)


ASTRA_TEXT = ("Opel Astra K, 1.4 Turbo mit 150 PS und Schaltgetriebe, 78.000 km. Nach einem Auffahrunfall "
              "wurde der hintere Stoßfänger 2024 in einer Werkstatt ersetzt. Die Rechnung ist vorhanden. "
              "Letzte Inspektion im März 2026 bei 74.000 km. Die Wartungsrechnungen ab 2022 liegen vor, "
              "frühere Nachweise fehlen. HU bis Februar 2028.")


def astra(**kw) -> KaufCheckRequest:
    # Eingaben des echten Laufs vom 06.12.2026, 12:05:48 UTC (Fall 3 der sechs Läufe).
    base = dict(marke="Opel", modell="Astra", baujahr=2017, kilometerstand=78000,
                motor="1.4 Turbo 150 PS, Frontantrieb", kraftstoff="benzin", leistung_ps=150,
                getriebe="manuell",
                ausstattung=["Sitzheizung", "Lenkradheizung", "Einparkhilfe hinten", "Tempomat", "Bluetooth"],
                preis_eur=11900, beschreibung=ASTRA_TEXT, unfallfrei="nein", vorbesitzer=2,
                tuev_bis="02/2028", verkaeuferart="privat", servicehistorie="teilweise")
    base.update(kw)
    return KaufCheckRequest(**base)


def octavia(**kw) -> KaufCheckRequest:
    base = dict(marke="Skoda", modell="Octavia", baujahr=2016, kilometerstand=120000,
                motor="2.0 TDI 150 PS, Frontantrieb", kraftstoff="diesel", leistung_ps=150,
                getriebe="manuell", preis_eur=12500)
    base.update(kw)
    return KaufCheckRequest(**base)


ECHT = gb.GELTUNGSBEREICHE

# ══ V) Vorher: ohne hinterlegten Geltungsbereich (Stand vor dem Fix) ═════════
print("\n--- V) Vorher: KBA 8322 ohne hinterlegten Geltungsbereich ---")
gb.GELTUNGSBEREICHE = ()
_v = run(astra())
gb.GELTUNGSBEREICHE = ECHT
_v8322 = rueckruf(_v, "8322")
check("V1 Reproduktion: 8322 erscheint beim Astra 1.4 Turbo Benziner (falsche Zuordnung)",
      len(_v8322) == 1 and _v8322[0].applicability == "series_only")
check("V2 Reproduktion: Verkäuferfrage und Unterlage zu „Hauptbremszylinder“ vorhanden",
      any("Hauptbremszylinder" in a.titel for a in fragen(_v))
      and any("Hauptbremszylinder" in a.titel for a in dokumente(_v)))

# ══ 1) Ursprünglicher Astra 1.4 Turbo Benziner ═══════════════════════════════
print("\n--- 1) Astra K 1.4 Turbo 150 PS Benzin, manuell (Originaleingaben) ---")
_r1 = run(astra())
_r1_8322 = rueckruf(_r1, "8322")
check("1a nur Inseratangaben: 8322 wird nicht ausgeschlossen", len(_r1_8322) == 1)
check("1b Betroffenheit offen (unclear), nie variant_match/confirmed_by_vin",
      bool(_r1_8322) and _r1_8322[0].applicability == "unclear")
check("1c abweichende Angaben als Inseratangabe benannt, Kampagnenumfang genannt",
      bool(_r1_8322) and "A12/2019/18" in _r1_8322[0].beschreibung
      and "Kraftstoff („benzin“ nur laut Inserat/Nutzereingabe)" in _r1_8322[0].beschreibung
      and "Hubraum („1.4 l“ nur laut Inserat/Nutzereingabe)" in _r1_8322[0].beschreibung)
check("1d Verkäuferfrage: FIN-Prüfung, Betroffenheit offen",
      any("Hauptbremszylinder" in a.titel and "Wurde anhand der FIN geprüft" in a.titel and "ist offen" in a.aktion
          for a in fragen(_r1)))
check("1e Unterlage: Betroffenheit klären, kein Durchführungsnachweis",
      any("Hauptbremszylinder" in a.titel and "Betroffenheit über die FIN klären" in a.titel for a in dokumente(_r1))
      and not any("Durchführungsnachweis" in a.titel for a in dokumente(_r1) if "Hauptbremszylinder" in a.titel))
check("1f Bericht führt den Rückruf mit offener Betroffenheit", "Hauptbremszylinder" in (_r1.bericht or "")
      and "ob sie diese Variante umfasst, ist ungeklärt" in (_r1.bericht or ""))

print("\n--- 1F) derselbe Astra, Kraftstoff und Motor am Fahrzeug belegt ---")
_r1f = mit_fahrzeugbeleg(astra())
for abschnitt, text in sichtbar(_r1f).items():
    check(f"1F 8322 nicht in {abschnitt}",
          "8322" not in text and "Hauptbremszylinder" not in text and "E181803130" not in text)
check("1F außer 8322 fällt nichts weg (alle übrigen Rückruf-Insights wie vorher)",
      [(i.titel, i.applicability) for i in _v.insights if i.kategorie == "rueckruf" and i not in _v8322]
      == [(i.titel, i.applicability) for i in _r1f.insights if i.kategorie == "rueckruf"])
check("1F Empfehlung und Stufe unverändert",
      _v.empfehlung == _r1f.empfehlung == _r1.empfehlung
      and _v.recommendation_state == _r1f.recommendation_state == _r1.recommendation_state,
      f"{_v.empfehlung}/{_r1.empfehlung}/{_r1f.empfehlung}")

# ══ 2) Passender Astra K 1.6 Diesel, manuell ═════════════════════════════════
print("\n--- 2) Astra K 1.6 CDTI 136 PS Diesel, manuell ---")
_r2 = run(astra(motor="1.6 CDTI 136 PS, Frontantrieb", kraftstoff="diesel", leistung_ps=136, beschreibung=None))
_r2_8322 = rueckruf(_r2, "8322")
check("2a 8322 bleibt sichtbar", len(_r2_8322) == 1)
_i2 = _r2_8322[0] if _r2_8322 else None
check("2b Stufe series_only: keine Variantenbestätigung aus Nutzereingaben/ohne Modelljahr",
      bool(_i2) and _i2.applicability == "series_only", _i2 and _i2.applicability)
check("2c Herkunft und Umfang im Rückruf genannt (Safety Gate A12/2019/18, 1,6 Diesel, Schaltgetriebe)",
      bool(_i2) and "A12/2019/18" in _i2.beschreibung and "1,6-l-Dieselmotor und Schaltgetriebe" in _i2.beschreibung)
check("2d passende und offene Bedingungen getrennt genannt",
      bool(_i2) and "Laut Angabe passend, am Fahrzeug nicht bestätigt: Kraftstoff, Hubraum." in _i2.beschreibung
      and " Passt:" not in _i2.beschreibung
      and "Getriebe („manuell“ nur laut Inserat/Nutzereingabe)" in _i2.beschreibung
      and "Modelljahr (nicht belegt" in _i2.beschreibung)
_f2 = [a for a in fragen(_r2) if "Hauptbremszylinder" in a.titel]
check("2e Verkäuferfrage: FIN-Prüfung, Betroffenheit offen",
      len(_f2) == 1 and "Wurde anhand der FIN geprüft" in _f2[0].titel and "ist offen" in _f2[0].aktion)
check("2f Unterlage: Betroffenheit über die FIN klären, kein Durchführungsnachweis",
      any("Hauptbremszylinder" in a.titel and "Betroffenheit über die FIN klären" in a.titel for a in dokumente(_r2))
      and not any("Hauptbremszylinder" in a.titel and "Durchführungsnachweis" in a.titel for a in dokumente(_r2)))
_kf2 = [f for f in _r2.key_findings if f.kategorie == "rueckruf"]
check("2g Key Finding „zu prüfen“ mit offener Betroffenheit",
      any("zu prüfen" in f.titel and "ob dieses Fahrzeug betroffen ist, ist offen" in f.beschreibung for f in _kf2))

# ══ 3) Unklare Variante ══════════════════════════════════════════════════════
print("\n--- 3) Unklare Variante ---")
_r3 = run(astra(motor=None, kraftstoff=None, leistung_ps=None, getriebe=None, beschreibung=None))
_r3_8322 = rueckruf(_r3, "8322")
check("3a ohne Motorisierung: 8322 nicht ausgeschlossen", len(_r3_8322) == 1)
check("3b ohne Motorisierung: unclear, nie variant_match/confirmed_by_vin",
      bool(_r3_8322) and _r3_8322[0].applicability == "unclear")
check("3c Hinweis nennt die nicht prüfbaren Bedingungen",
      bool(_r3_8322) and "Nicht belastbar prüfbar: Kraftstoff (nicht bekannt)" in _r3_8322[0].beschreibung)
check("3d Frage bleibt bei offener FIN-Betroffenheit",
      any("Hauptbremszylinder" in a.titel and "Wurde anhand der FIN geprüft" in a.titel for a in fragen(_r3)))
check("3f Kampagnenumfang wird nur zentral ausgewertet: kein Teil-Präfix „Falls Schaltgetriebe verbaut“",
      bool(_r3_8322) and not _r3_8322[0].titel.startswith("Falls ")
      and not any(a.titel.startswith("Falls ") and "Hauptbremszylinder" in a.titel
                  for a in fragen(_r3) + dokumente(_r3)), _r3_8322 and _r3_8322[0].titel)
# Abweichender Wert nur aus dem Inserat: kein Ausschluss.
_r3b = run(astra(motor="1.6 CDTI 136 PS, Frontantrieb", kraftstoff="diesel", leistung_ps=136,
                 getriebe="automatik", beschreibung=None))
_r3b_8322 = rueckruf(_r3b, "8322")
check("3e Automatik nur laut Inserat: kein unbelegter Ausschluss, Getriebe offen",
      len(_r3b_8322) == 1 and _r3b_8322[0].applicability == "series_only"
      and "Getriebe („automatik“ nur laut Inserat/Nutzereingabe)" in _r3b_8322[0].beschreibung)

# ══ 4) Allgemeine Regel an einer anderen Kampagne ════════════════════════════
print("\n--- 4) andere Kampagne mit belegter Einschränkung (Test-Eintrag), unabhängige Kampagne ---")
# TESTDATEN, nicht ausgeliefert: Einschränkung für Skoda 6238 nur in diesem Prozess.
_test_benzin = gb.Geltungsbereich(marke="SKODA", kba_referenz="6238", herstellercode="58D2",
                                  kraftstoff=frozenset({"benzin"}), zusammenfassung="TEST Benziner",
                                  quelle_kennung="TEST-Quelle")
_test_diesel_auto = gb.Geltungsbereich(marke="SKODA", kba_referenz="6238", herstellercode="58D2",
                                       kraftstoff=frozenset({"diesel"}), getriebe=frozenset({"automatik"}),
                                       zusammenfassung="TEST Diesel mit Automatik", quelle_kennung="TEST-Quelle")
_test_falscher_code = gb.Geltungsbereich(marke="SKODA", kba_referenz="6238", herstellercode="XXXX",
                                         kraftstoff=frozenset({"benzin"}), zusammenfassung="TEST",
                                         quelle_kennung="TEST-Quelle")

_o0 = run(octavia())
check("4a ohne Eintrag: 6238 und 16712R sichtbar (Ausgangslage)",
      len(rueckruf(_o0, "6238")) == 1 and len(rueckruf(_o0, "16712R")) == 1)

gb.GELTUNGSBEREICHE = ECHT + (_test_benzin,)
_o1a = run(octavia())
_o1 = mit_fahrzeugbeleg(octavia())
gb.GELTUNGSBEREICHE = ECHT
_o1a_6238 = rueckruf(_o1a, "6238")
check("4b Einschränkung Benzin, 2.0 TDI nur laut Angabe/DB-Zuordnung: 6238 bleibt, Betroffenheit offen",
      len(_o1a_6238) == 1 and _o1a_6238[0].applicability == "unclear")
_o1_text = " ".join(sichtbar(_o1).values())
check("4b' Diesel am Fahrzeug belegt: 6238 fällt aus allen Abschnitten",
      not rueckruf(_o1, "6238") and "6238" not in _o1_text and "Kindersicherung" not in _o1_text)
check("4c unabhängige Kampagne 16712R bleibt unverändert sichtbar",
      len(rueckruf(_o1, "16712R")) == 1
      and rueckruf(_o1, "16712R")[0].applicability == rueckruf(_o0, "16712R")[0].applicability
      and any("Takata" in a.titel or "Gasgenerator" in a.titel or "Airbag" in a.titel for a in fragen(_o1)))

gb.GELTUNGSBEREICHE = ECHT + (_test_diesel_auto,)
_o2 = run(octavia())
gb.GELTUNGSBEREICHE = ECHT
_o2_6238 = rueckruf(_o2, "6238")
check("4d Diesel passt laut Angabe, Getriebe nur Inserat: 6238 bleibt prüfenswert (series_only), nicht bestätigt",
      len(_o2_6238) == 1 and _o2_6238[0].applicability == "series_only"
      and "Laut Angabe passend, am Fahrzeug nicht bestätigt: Kraftstoff." in _o2_6238[0].beschreibung
      and "Offen: Getriebe" in _o2_6238[0].beschreibung)

# Zuordnung: Referenz + Hersteller; ein amtlicher Herstellercode am Datensatz muss passen.
gb.GELTUNGSBEREICHE = ECHT + (_test_falscher_code,)
_zeile = {"kba_referenz": "6238", "herstellercode_amtlich": "58D2"}
check("4e abweichender Herstellercode am Datensatz: Eintrag greift nicht",
      gb.fuer_rueckruf(_zeile, "Skoda") is None)
gb.GELTUNGSBEREICHE = ECHT + (_test_benzin,)
check("4e' passender Herstellercode bzw. ohne Code: Eintrag greift; fremde Marke nie",
      gb.fuer_rueckruf(_zeile, "Skoda") is _test_benzin
      and gb.fuer_rueckruf({"kba_referenz": "6238"}, "Skoda") is _test_benzin
      and gb.fuer_rueckruf({"kba_referenz": "6238"}, "Opel") is None
      and gb.fuer_rueckruf({"kba_referenz": "8322"}, "Skoda") is None)
gb.GELTUNGSBEREICHE = ()
_o3 = run(octavia())
gb.GELTUNGSBEREICHE = ECHT
check("4f echter 8322-Eintrag wirkt nicht auf andere Kampagnen (Skoda-Lauf mit/ohne Tabelle gleich)",
      [(i.titel, i.applicability, i.beschreibung) for i in _o0.insights if i.kategorie == "rueckruf"]
      == [(i.titel, i.applicability, i.beschreibung) for i in _o3.insights if i.kategorie == "rueckruf"])

print()
if _FEHLER:
    print(f"FEHLGESCHLAGEN: {len(_FEHLER)}")
    for f in _FEHLER:
        print("  -", f)
    sys.exit(1)
print("ALLE CHECKS GRÜN")
