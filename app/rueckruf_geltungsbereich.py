from __future__ import annotations

"""
BELEGTER GELTUNGSBEREICH EINZELNER RÜCKRUFKAMPAGNEN (KCR-01).

WARUM ES DIESE TABELLE GIBT
---------------------------
Der KBA-Export nennt pro Aktion Marke, Modell und Produktionszeitraum. Das Feld
"Mögliche Eingrenzung der betroffenen Modelle" (`rueckruf.eingrenzung_amtlich`)
ist oft leer oder "N/A", obwohl der Hersteller die Aktion in seiner
veröffentlichten Kampagnenmitteilung ausdrücklich auf eine Motorisierung, ein
Getriebe oder Modelljahre begrenzt. Ohne diese Angabe galt eine solche Aktion
für jede Variante der Baureihe; so erschien KBA 8322 (Opel-Bremsenkampagne,
nur Astra K 1.6 Diesel mit Schaltgetriebe) in einem KaufCheck für einen
Astra K 1.4 Turbo Benziner.

Die Herstellerangabe gehört NICHT in `eingrenzung_amtlich`: das Feld steht für
den amtlichen KBA-Text, und der lautet hier "N/A". Diese Tabelle hält die
Einschränkung deshalb getrennt, mit Herkunft, Originalwortlaut und dem Abgleich,
der das Dokument der KBA-Aktion zuordnet. Gleiches Muster wie
`app/kba_generation_quellen.py`: nur Angaben aus einer Primärquelle des
Herstellers bzw. einer Behörde; eine Fachquelle allein reicht nicht.

WAS EIN EINTRAG ERFÜLLEN MUSS
-----------------------------
* Die Quelle ist eine Kampagnenmitteilung des Herstellers oder eine amtliche
  Veröffentlichung (z. B. EU Safety Gate / nationale Marktaufsicht).
* Die Zuordnung zur KBA-Aktion ist über mindestens Herstellercode und eine
  weitere unabhängige Angabe (Datum, Stückzahl) belegt.
* Jede Dimension steht nur drin, wenn die Quelle sie wörtlich nennt. Was die
  Quelle nicht nennt, bleibt leer und schränkt nichts ein.

AUSWERTUNG
----------
`app/recall_filter.py::rueckruf_applicability` wertet die Dimensionen generisch
gegen die kanonische Identität aus (`pruefe`). Ein Ausschluss braucht einen Beleg
am KONKRETEN Fahrzeug (`_FAHRZEUGBELEG_QUELLEN`). Die Referenzdatenbank ordnet nur
die angegebene Variante zu, die Webrecherche beschreibt das Modell: beides
bestätigt nicht, was tatsächlich verbaut ist. Aktuell erfasst der KaufCheck weder
FIN noch Fahrzeugpapiere, deshalb löst heute keine Eingabe einen Ausschluss aus.
Ein Modelljahr wird nie aus dem Baujahr abgeleitet: ohne belegtes Modelljahr
bleibt diese Bedingung offen.
"""

from dataclasses import dataclass, field

GEPRUEFT_AM = "2026-12-06"


@dataclass(frozen=True)
class Geltungsbereich:
    marke: str                      # KBA-Herstellerschreibweise, z. B. "OPEL"
    kba_referenz: str
    herstellercode: str | None
    # Strukturierte Bedingungen (leer = von der Quelle nicht eingeschränkt).
    kraftstoff: frozenset[str] = field(default_factory=frozenset)   # "diesel" | "benzin"
    hubraum: frozenset[str] = field(default_factory=frozenset)      # "1.6"
    getriebe: frozenset[str] = field(default_factory=frozenset)     # "manuell" | "automatik"
    modelljahre: tuple[int, int] | None = None
    # Herkunft
    zusammenfassung: str = ""       # deutsche Kurzfassung für die Anzeige
    wortlaut: str = ""              # Originalwortlaut der Quelle
    quelle: str = ""
    quelle_kennung: str = ""
    url: str = ""
    abgleich: str = ""              # warum dieses Dokument zu dieser KBA-Aktion gehört
    geprueft_am: str = GEPRUEFT_AM


GELTUNGSBEREICHE: tuple[Geltungsbereich, ...] = (
    Geltungsbereich(
        marke="OPEL", kba_referenz="8322", herstellercode="E181803130 (18-C-120)",
        kraftstoff=frozenset({"diesel"}), hubraum=frozenset({"1.6"}),
        getriebe=frozenset({"manuell"}), modelljahre=(2016, 2018),
        zusammenfassung=("Astra K mit 1,6-l-Dieselmotor und Schaltgetriebe, "
                         "Modelljahre 2016 bis 2018"),
        wortlaut=("Typ: Astra K; Modelový rok 2016 až 2018 — Astra K s naftovým motorom 1,6 "
                  "s manuálnou prevodovkou"),
        quelle=("Kampagnenmitteilung der Opel Southeast Europe Kft. nach NV SR 404/2007, "
                "veröffentlicht von der slowakischen Marktaufsicht SOI"),
        quelle_kennung="Safety Gate (RAPEX) A12/2019/18",
        url="https://www.soi.sk/files/documents/motorove-vozidla/a12_2019_18_opel.pdf",
        abgleich=("Gleicher Herstellercode 18-C-120, gleiches Maßnahmendatum 11.12.2018 und "
                  "gleiche weltweite Fahrzeugzahl 179.195 wie KBA 8322; gleicher Mangel "
                  "(Hauptbremszylinder). Der KBA-Datensatz selbst nennt als Eingrenzung \"N/A\"."),
    ),
)


def _norm_ref(kba: str | None) -> str:
    return "".join((kba or "").split()).upper()


def _norm_code(code: str | None) -> str:
    return "".join((code or "").split()).upper()


def fuer_rueckruf(r: dict | None, marke: str | None) -> Geltungsbereich | None:
    """Belegter Geltungsbereich zu einem Rückrufdatensatz, sonst None.

    Schlüssel ist die KBA-Referenz plus Hersteller (eine Referenz allein kann
    markenübergreifend kollidieren). Trägt der Datensatz einen amtlichen
    Herstellercode, muss er übereinstimmen."""
    if not r:
        return None
    ref = _norm_ref(r.get("kba_referenz"))
    if not ref:
        return None
    from app.kba_reconciliation import kba_marke
    hersteller = kba_marke(marke or r.get("canonical_make") or "")
    for g in GELTUNGSBEREICHE:
        if _norm_ref(g.kba_referenz) != ref or kba_marke(g.marke) != hersteller:
            continue
        code = r.get("herstellercode_amtlich")
        if code and g.herstellercode and _norm_code(code) != _norm_code(g.herstellercode):
            return None
        return g
    return None


# ── Auswertung gegen die kanonische Identität ───────────────────────────────

# Zugeordnet: die Referenzdatenbank/Webrecherche kennt zur Angabe eine passende
# Variante. Reicht für die Einordnung "laut Angabe passend", NIE für einen Ausschluss.
_ZUGEORDNET_STATES = ("user_confirmed", "user_refined", "reference_only", "web_only")
_ZUGEORDNET_QUELLEN = {"enfal", "web"}
# Quellen, die das konkrete Fahrzeug belegen. Derzeit erzeugt keine Eingabe eine davon.
_FAHRZEUGBELEG_QUELLEN = {"fin", "fahrzeugdokument"}

PASST, WIDERSPRUCH, OFFEN = "passt", "widerspruch", "offen"


def _belegstufe(identity, feld: str) -> str | None:
    """"fahrzeug" (am Fahrzeug belegt), "zugeordnet" (Referenz zur Angabe) oder None."""
    fe = (getattr(identity, "field_evidence", None) or {}).get(feld) or {}
    quellen = set(fe.get("confirmed_by") or [])
    if (quellen | {fe.get("primary_source")}) & _FAHRZEUGBELEG_QUELLEN:
        return "fahrzeug"
    if fe.get("verification_state") in _ZUGEORDNET_STATES or quellen & _ZUGEORDNET_QUELLEN:
        return "zugeordnet"
    return None


def _wert(identity, feld: str, *, belastbar_ueber: str | None = None):
    """(Wert, Belegstufe) eines Identitätsfelds. Mehrdeutige/unbekannte Werte
    gelten als fehlend. `belastbar_ueber`: Feld, dessen Beleglage zählt (der
    Hubraum hat keinen eigenen Eintrag; er stammt aus der erkannten Motorisierung)."""
    if identity is None:
        return None, None
    fe = (getattr(identity, "field_evidence", None) or {}).get(feld) or {}
    if fe.get("verification_state") in ("ambiguous", "unknown", "conflict"):
        return None, None
    wert = getattr(identity, feld, None)
    if wert in (None, ""):
        return None, None
    return wert, _belegstufe(identity, belastbar_ueber or feld)


@dataclass
class Pruefung:
    ergebnis: dict[str, str]        # Dimension -> passt | widerspruch | offen
    details: dict[str, str]         # Dimension -> Fahrzeugwert/Begründung
    laut_angabe: list[str] = field(default_factory=list)   # offen, aber laut Angabe passend

    @property
    def widerspruch(self) -> list[str]:
        return [d for d, e in self.ergebnis.items() if e == WIDERSPRUCH]

    @property
    def passt(self) -> list[str]:
        return [d for d, e in self.ergebnis.items() if e == PASST]

    @property
    def offen(self) -> list[str]:
        return [d for d, e in self.ergebnis.items() if e == OFFEN]


def pruefe(g: Geltungsbereich, identity) -> Pruefung:
    """Jede belegte Bedingung gegen die Identität: passt / widerspruch / offen.

    "passt"/"widerspruch" gibt es nur mit Beleg am Fahrzeug. Jede andere Angabe
    lässt die Bedingung offen; passt die zugeordnete Angabe, wird sie zusätzlich in
    `laut_angabe` vermerkt (Einordnung, keine Bestätigung)."""
    from app.getriebe import normalisiere as getriebe_norm
    from app.recall_filter import _norm_kraftstoff

    ergebnis: dict[str, str] = {}
    details: dict[str, str] = {}
    laut_angabe: list[str] = []

    def werte(dim: str, soll: frozenset[str], ist, stufe: str | None, roh) -> None:
        if not soll:
            return
        if ist is None:
            ergebnis[dim], details[dim] = OFFEN, "nicht bekannt"
        elif stufe != "fahrzeug":
            ergebnis[dim], details[dim] = OFFEN, f"„{roh}“ nur laut Inserat/Nutzereingabe"
            if stufe == "zugeordnet" and ist in soll:
                laut_angabe.append(dim)
        elif ist in soll:
            ergebnis[dim], details[dim] = PASST, str(roh)
        else:
            ergebnis[dim], details[dim] = WIDERSPRUCH, str(roh)

    fuel, fuel_ok = _wert(identity, "fuel")
    werte("Kraftstoff", g.kraftstoff, _norm_kraftstoff(fuel) if fuel else None, fuel_ok, fuel)
    hub, hub_ok = _wert(identity, "displacement", belastbar_ueber="engine_name")
    werte("Hubraum", g.hubraum, str(hub).replace(",", ".") if hub else None, hub_ok,
          f"{hub} l" if hub else None)
    gtr, gtr_ok = _wert(identity, "transmission")
    werte("Getriebe", g.getriebe, getriebe_norm(gtr) if gtr else None, gtr_ok, gtr)
    if g.modelljahre:
        # Kein Modelljahr in der Identität: das Baujahr ist kein Modelljahr.
        ergebnis["Modelljahr"], details["Modelljahr"] = OFFEN, "nicht belegt; das Baujahr ist kein Modelljahr"
    return Pruefung(ergebnis, details, laut_angabe)


# Fester Satzanfang des Herkunftshinweises. `app/evidence.py::wende_praesenz_an`
# liest Rückruftext nur bis hierher: der Geltungsbereich wird an EINER Stelle
# (`recall_filter.rueckruf_applicability`) ausgewertet, nicht ein zweites Mal
# und nur teilweise über die Ausstattungspräsenz ("Falls Schaltgetriebe verbaut").
HINWEIS_ANFANG = "Kampagnenumfang laut "


def herkunft_satz(g: Geltungsbereich) -> str:
    return f"{HINWEIS_ANFANG}{g.quelle_kennung}: {g.zusammenfassung}."
