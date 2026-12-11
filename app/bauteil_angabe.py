from __future__ import annotations

"""
Bauteilbezogene Wartungsangaben aus dem Inseratstext — streng, ohne Raten.

BEFUND AUS DER BEZAHLTEN RUNDE VOM 06.12.2026 (KCR-02 / KCR-08)
----------------------------------------------------------------
Passat (echtes Inserat): "Zahnriemen und Wasserpumpe wurden bei 178.000 km
gewechselt". Der Bericht fragte trotzdem: "Wurde die Wartung zu ‚Zahnriemen'
bereits durchgeführt, und wenn ja, wann und bei welchem Kilometerstand?"

Duster (Testinserat): "Ein Nachweis zum Zahnriemenwechsel liegt nicht vor."
Die Aussage kam in keiner Ausgabe an.

Ursache: `app/wartungsangabe.py` erfasst nur die LETZTE WARTUNG allgemein
(Wartung/Inspektion/Service/Ölwechsel + Zahl). Für Aussagen zu einem bestimmten
Bauteil gab es keinen Erkennungspfad.

WAS ERKANNT WIRD — UND WAS NICHT
--------------------------------
Je Satz, der ein Bauteil aus `BAUTEILE` nennt:

  * WECHSEL laut Inserat: ein abgeschlossenes Wechselverb ("gewechselt",
    "erneuert", "getauscht", "ersetzt", "neu", "durchgeführt" …) oder das
    Substantiv "...wechsel" mit Kilometer-/Datumsangabe. Kilometer und Datum
    nur aus demselben Satz.
  * NACHWEIS laut Inserat: ausdrücklich fehlend ("kein Nachweis", "Nachweis
    liegt nicht vor", "nicht belegt") oder ausdrücklich vorhanden ("Rechnung
    liegt vor").

  Nicht erkannt (keine Angabe):
    "Zahnriemen geprüft"                         -> Prüfung ist kein Wechsel
    "Zahnriemen ist ein Verschleißteil"          -> bloße Erwähnung
    "Nächster Zahnriemenwechsel bei 210.000 km"  -> Zukunft, keine Durchführung
    "Zahnriemen wurde noch nicht gewechselt"     -> verneint; ENFAL leitet daraus
                                                    nichts ab (auch keine Fälligkeit)

CLAIM-SAFETY
------------
Eine Angabe bleibt eine ANGABE des Inserats. Ein angegebener Wechsel ist nicht
belegt; ein fehlender Nachweis heißt nur, dass die Durchführung offen ist. Keine
Fälligkeit, kein "überfällig", kein "nicht durchgeführt".
"""

import re

from app.wartungsangabe import _SATZENDE, _datum_aus, _km_aus

# Verschleiß-/Wartungsbauteile, zu denen Inserate typischerweise eine Durchführung
# angeben. Bewusst kurz: jedes Wort muss eindeutig ein Bauteil bezeichnen.
BAUTEILE = {
    "zahnriemen": "Zahnriemen",
    "steuerkette": "Steuerkette",
    "wasserpumpe": "Wasserpumpe",
    "keilrippenriemen": "Keilrippenriemen",
    "kupplung": "Kupplung",
}
# Bauteilwort am Wortanfang ("Zahnriemen", "Zahnriemenwechsel", "Zahnriemensatz"),
# nicht als Wortende ("Hinterachskupplung", "Lamellenkupplung" sind andere Bauteile).
_RX_BAUTEIL = re.compile(r"(?<![a-zäöüß])(" + "|".join(BAUTEILE) + r")([a-zäöüß]*)", re.IGNORECASE)

_WECHSEL_VERB = re.compile(
    r"(?<![a-zäöüß])(gewechselt|erneuert|getauscht|ausgetauscht|ersetzt|neu|neuer|neuem|neues"
    r"|durchgef[üu]hrt|erfolgt|gemacht)(?![a-zäöüß])", re.IGNORECASE)
_WECHSEL_NOMEN = re.compile(r"wechsel|tausch|erneuerung", re.IGNORECASE)
# Zukunft / Empfehlung: dann ist nichts durchgeführt.
_ZUKUNFT = re.compile(
    r"(?<![a-zäöüß])(f[äa]llig|steht\s+an|anstehend\w*|demn[äa]chst|bald|n[äa]chste[rnms]?|geplant"
    r"|muss|m[üu]sste|sollte|empfohlen|empfehlung|ab\s+\d)", re.IGNORECASE)
_VERNEINUNG_VOR_VERB = re.compile(r"(?<![a-zäöüß])(nicht|nie|kein\w*|noch\s+nicht)\s+(\w+\s+){0,2}$", re.IGNORECASE)

_NACHWEIS = r"(?:nachweis|beleg|rechnung|serviceheft-?eintrag)\w*"
_NACHWEIS_FEHLT = re.compile(
    rf"(?<![a-zäöüß])(?:kein\w*|ohne)\s+{_NACHWEIS}"
    rf"|{_NACHWEIS}[^.]{{0,40}}?(?:liegt|liegen)\s+(?:nicht|keine?)\s+vor"
    rf"|{_NACHWEIS}[^.]{{0,40}}?(?:fehlt|fehlen|nicht\s+vorhanden)"
    r"|nicht\s+(?:nach)?gewiesen|nicht\s+belegt|nicht\s+dokumentiert",
    re.IGNORECASE)
_NACHWEIS_VORHANDEN = re.compile(
    rf"{_NACHWEIS}[^.]{{0,40}}?(?:liegt|liegen)\s+vor|{_NACHWEIS}[^.]{{0,40}}?vorhanden"
    rf"|(?:mit|per|laut)\s+{_NACHWEIS}|belegt|nachgewiesen", re.IGNORECASE)


class BauteilAngabe:
    """Eine ausdrückliche Angabe des Inserats zu einem Bauteil."""

    __slots__ = ("bauteil", "wechsel", "km", "datum", "nachweis", "rohtext")

    def __init__(self, bauteil: str, wechsel: bool, km: int | None, datum: str | None,
                 nachweis: str | None, rohtext: str):
        self.bauteil = bauteil          # Anzeigename, z.B. "Zahnriemen"
        self.wechsel = wechsel          # Wechsel laut Inserat angegeben
        self.km = km
        self.datum = datum
        self.nachweis = nachweis        # "fehlt" | "vorhanden" | None (nicht genannt)
        self.rohtext = rohtext

    def __repr__(self):
        return (f"BauteilAngabe({self.bauteil!r}, wechsel={self.wechsel}, km={self.km}, "
                f"datum={self.datum!r}, nachweis={self.nachweis!r})")

    def zeitpunkt(self) -> str:
        teile = []
        if self.km is not None:
            teile.append(f"bei rund {self.km:,} km".replace(",", "."))
        if self.datum:
            teile.append(f"im {self.datum}")
        return " ".join(teile)


def _saetze(text: str) -> list[str]:
    out, start = [], 0
    for m in _SATZENDE.finditer(text):
        out.append(text[start:m.start()])
        start = m.end()
    out.append(text[start:])
    return [s.strip() for s in out if s.strip()]


def _satzteil(satz: str, start: int, ende: int) -> str:
    """Der Satzteil (zwischen Komma/Semikolon/Doppelpunkt) um das Bauteilwort: "Bremsen neu,
    Zahnriemen bei 180.000 km" ordnet das "neu" der Bremse zu, nicht dem Zahnriemen."""
    links = max(satz.rfind(z, 0, start) for z in ",;:")
    rechts = [i for i in (satz.find(z, ende) for z in ",;:") if i >= 0]
    return satz[links + 1:min(rechts) if rechts else len(satz)]


def _wechsel_im_satz(satz: str, rest_bauteilwort: str) -> bool:
    if _ZUKUNFT.search(satz):
        return False
    for m in _WECHSEL_VERB.finditer(satz):
        if not _VERNEINUNG_VOR_VERB.search(satz[:m.start()]):
            return True
    # "Zahnriemenwechsel bei 178.000 km" / "Wechsel des Zahnriemens 03/2024": nur mit Zeitpunkt.
    nomen = _WECHSEL_NOMEN.search(rest_bauteilwort) or re.search(
        r"(?<![a-zäöüß])(wechsel|austausch|erneuerung)(?![a-zäöüß])", satz, re.IGNORECASE)
    if nomen and (_km_aus(satz) is not None or _datum_aus(satz) is not None):
        return not re.search(r"(?<![a-zäöüß])(nicht|kein\w*)(?![a-zäöüß])", satz, re.IGNORECASE)
    return False


def extrahiere(*texte: str | None) -> list[BauteilAngabe]:
    """Alle ausdrücklichen Bauteilangaben, je Bauteil die erste."""
    gefunden: dict[str, BauteilAngabe] = {}
    for text in texte:
        for satz in _saetze(text or ""):
            for m in _RX_BAUTEIL.finditer(satz):
                name = BAUTEILE[m.group(1).lower()]
                if name in gefunden:
                    continue
                teil = _satzteil(satz, m.start(), m.end())
                wechsel = _wechsel_im_satz(teil, m.group(2))
                if _NACHWEIS_FEHLT.search(satz):
                    nachweis = "fehlt"
                elif _NACHWEIS_VORHANDEN.search(satz):
                    nachweis = "vorhanden"
                else:
                    nachweis = None
                if not wechsel and nachweis != "fehlt":
                    continue            # bloße Erwähnung / Prüfung / Zukunft: keine Angabe
                gefunden[name] = BauteilAngabe(
                    name, wechsel, _km_aus(teil) if wechsel else None,
                    _datum_aus(teil) if wechsel else None,
                    nachweis if (wechsel or nachweis == "fehlt") else None, satz)
    return list(gefunden.values())


def aus_request(req) -> list[BauteilAngabe]:
    return extrahiere(getattr(req, "beschreibung", None), getattr(req, "freitext", None))


def komponente(bauteil_name: str | None) -> str | None:
    """Das erste Bauteilwort in einem Bauteilnamen der Daten ("Zahnriemen inkl. Rollen" -> "Zahnriemen")."""
    m = _RX_BAUTEIL.search(bauteil_name or "")
    return BAUTEILE[m.group(1).lower()] if m else None


def gruppen(angaben: list[BauteilAngabe]) -> list[list[BauteilAngabe]]:
    """Angaben aus demselben Satz gehören zusammen ("Zahnriemen und Wasserpumpe … gewechselt")."""
    out: dict[str, list[BauteilAngabe]] = {}
    for a in angaben:
        out.setdefault(a.rohtext, []).append(a)
    return list(out.values())


_ARTIKEL = {"Zahnriemen": "der", "Steuerkette": "die", "Wasserpumpe": "die",
            "Keilrippenriemen": "der", "Kupplung": "die"}
_WECHSEL_WORT = {"Zahnriemen": "Zahnriemenwechsel", "Steuerkette": "Steuerkettenwechsel",
                 "Wasserpumpe": "Wasserpumpenwechsel", "Keilrippenriemen": "Keilrippenriemenwechsel",
                 "Kupplung": "Kupplungswechsel"}


def _namen(gruppe: list[BauteilAngabe]) -> str:
    n = [a.bauteil for a in gruppe]
    return n[0] if len(n) == 1 else ", ".join(n[:-1]) + " und " + n[-1]


def _zum_wechsel(gruppe: list[BauteilAngabe]) -> str:
    """"zum Zahnriemenwechsel" / "zum Wechsel von Zahnriemen und Wasserpumpe"."""
    if len(gruppe) == 1:
        return f"zum {_WECHSEL_WORT[gruppe[0].bauteil]}"
    return f"zum Wechsel von {_namen(gruppe)}"


def satz(gruppe: list[BauteilAngabe]) -> str:
    """Wiedergabe der Angabe als Angabe — die Grundlage für Bericht, Frage und Unterlage."""
    a = gruppe[0]
    namen = _namen(gruppe)
    if a.wechsel:
        wann = f" {a.zeitpunkt()}" if a.zeitpunkt() else ""
        s = f"Laut Inserat {namen}{wann} gewechselt"
        if a.nachweis == "fehlt":
            s += ", ohne Nachweis"
        elif a.nachweis == "vorhanden":
            s += ", Nachweis laut Inserat vorhanden"
        return s + ". Das ist eine Angabe des Inserats, kein geprüfter Nachweis."
    return (f"Laut Inserat liegt kein Nachweis {_zum_wechsel(gruppe)} vor. Ob und wann der Wechsel "
            f"durchgeführt wurde, ist damit offen; daraus folgt weder eine Fälligkeit noch, dass er "
            f"unterblieben ist.")


def frage(gruppe: list[BauteilAngabe]) -> tuple[str, str]:
    a = gruppe[0]
    namen = _namen(gruppe)
    if a.wechsel:
        wann = f" {a.zeitpunkt()}" if a.zeitpunkt() else ""
        return (f"Gibt es eine Rechnung zum laut Inserat{wann} angegebenen Wechsel von {namen}?",
                satz(gruppe) + " Rechnung oder Serviceheft-Eintrag mit Datum, Kilometerstand und "
                               "Umfang zeigen lassen.")
    subjekt = (f"Wurde {_ARTIKEL[a.bauteil]} {namen}" if len(gruppe) == 1 else f"Wurden {namen}")
    return (f"{subjekt} schon gewechselt, und wenn ja, wann und bei welchem Kilometerstand?",
            satz(gruppe) + " Nachfragen, ob sich ein Beleg beschaffen lässt, etwa bei der "
                           "ausführenden Werkstatt.")


def dokument(gruppe: list[BauteilAngabe]) -> tuple[str, str]:
    a = gruppe[0]
    namen = _namen(gruppe)
    if a.wechsel:
        wann = f" {a.zeitpunkt()}" if a.zeitpunkt() else ""
        return (f"Beleg zum angegebenen Wechsel von {namen}{wann} ansehen",
                satz(gruppe) + " Datum, Kilometerstand und Umfang am Beleg nachvollziehen; die Angabe "
                               "allein belegt nicht, dass die Arbeit ausgeführt wurde.")
    return (f"Nachweis {_zum_wechsel(gruppe)}: laut Inserat nicht vorhanden",
            satz(gruppe) + " Ohne Rechnung oder Serviceheft-Eintrag bleibt die Durchführung offen.")


def prompt_zeile(gruppe: list[BauteilAngabe]) -> str:
    return (f"Bauteilangabe laut Inserat: {satz(gruppe)} Gib sie als Angabe wieder; schreibe NIEMALS, "
            f"die Arbeit sei fällig, überfällig, versäumt oder nicht durchgeführt worden.")
