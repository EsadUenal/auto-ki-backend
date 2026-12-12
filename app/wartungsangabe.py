from __future__ import annotations

"""
Konkrete Wartungsangabe aus dem Inseratstext — streng, ohne Raten.

BEFUND AUS DEM ECHTEN PRODUCTION-RUN (BMW 330i G20)
---------------------------------------------------
Im Inseratstext stand ausdrücklich:

    "Letzte Wartung laut Verkäufer bei ca. 72.000 km durchgeführt."

Der Bericht fragte trotzdem: "Wann war die letzte Wartung, und was wurde dabei
gemacht?" Eine Information, die der Nutzer gerade eingegeben hat, kam als offene
Frage zurück. Das wirkt, als hätte ENFAL den Text nicht gelesen.

Ursache: der Inseratstext ging zwar in den Prompt, aber in KEINE deterministische
Auswertung. `app/laufleistung.py` hält ausdrücklich fest, dass der Zeitpunkt des
letzten Service unbekannt ist — es gab schlicht keine Datenquelle dafür.
Dieses Modul ist diese Quelle, für genau den Fall, dass das Inserat eine
konkrete Zahl nennt.

WAS EXTRAHIERT WIRD — UND WAS NICHT
------------------------------------
Extrahiert wird NUR eine ausdrückliche Angabe: ein Auslöserwort aus dem
Wartungsumfeld (Wartung, Inspektion, Service, Kundendienst, Ölwechsel) und in
seiner unmittelbaren Nähe eine konkrete Zahl (Kilometerstand oder Datum).

  "Letzte Wartung bei ca. 72.000 km"        -> km = 72000
  "Inspektion 03/2025 durchgeführt"         -> datum = "03/2025"
  "Großer Service bei 72000 km im Mai 2025" -> km = 72000, datum = "05/2025"

NICHT extrahiert wird alles, was keine Zahl nennt:

  "regelmäßig gewartet"                     -> nichts
  "scheckheftgepflegt"                      -> nichts
  "gepflegter Zustand, alles gemacht"       -> nichts

Aus "regelmäßig gewartet" darf NIEMALS "letzte Wartung bei 72.000 km" werden.
Das ist der Kern dieses Moduls: lieber gar keine Angabe als eine erfundene.

CLAIM-SAFETY
------------
Eine extrahierte Angabe bleibt eine ANGABE. Sie belegt nicht, dass die Wartung
stattgefunden hat: es wurde keine Rechnung und kein Serviceheft gesehen. Alle
Texte dieses Moduls tragen das "laut Inserat" im Satz, und keiner von ihnen
macht `letzter_service_bekannt` wahr.

PLAUSIBILITÄT
-------------
Ein Wartungs-Kilometerstand über dem aktuellen Tacho ist kein Fund, sondern ein
Widerspruch. Er wird nicht verworfen, sondern als solcher gemeldet — das
Aufdecken widersprüchlicher Inserate ist selbst ein Ergebnis.
"""

import re

# Auslöserwörter: das Thema muss ausdrücklich Wartung sein.
# KCR-08: "Öl- und Filterwechsel bei 81.000 km" (gekoppelte Schreibweise mit
# Ergänzungsstrich) und "Ölfilterwechsel" trafen "ölwechsel" nicht; die Angabe
# ging verloren und der Bericht fragte "Wann war die letzte Wartung?". Erfasst
# wird nur ein Ausdruck, der mit "Öl" beginnt und auf "wechsel" endet.
_AUSLOESER = (r"wartung(?:en)?|inspektion(?:en)?|service|kundendienst"
              r"|(?:ö|oe)l(?:-\s*(?:und|u\.|/|&)\s*[a-zäöüß]*|[a-zäöüß]*)wechsel"
              r"|ölservice|oelservice|durchsicht")

# Kilometerangabe: "72.000 km", "72000km", "72 000 km", "72 tkm", "72.000 Kilometer".
_KM = r"(\d{1,3}(?:[.\s]\d{3})+|\d{2,7})\s*(t?km|tkm|kilometer)"
# Monat/Jahr: "03/2025", "03.2025", "3/25" bewusst NICHT (zu mehrdeutig).
_MMJJJJ = r"(0?[1-9]|1[0-2])\s*[./]\s*(20\d{2})"
# Ausgeschriebener Monat, z.B. "im Mai 2025".
_MONATE = {"januar": 1, "februar": 2, "märz": 3, "maerz": 3, "april": 4, "mai": 5,
           "juni": 6, "juli": 7, "august": 8, "september": 9, "oktober": 10,
           "november": 11, "dezember": 12}
_MONAT_WORT = r"(" + "|".join(_MONATE) + r")\s+(20\d{2})"

# Fenster um das Auslöserwort. 80 Zeichen fassen "Letzte Wartung laut Verkäufer
# bei ca. 72.000 km durchgeführt" bequem, springen aber nicht in den nächsten
# Satz über eine ganze Aufzählung hinweg.
_FENSTER = 80

# Satzgrenze. Das Fenster endet in BEIDE Richtungen am Satzende, sonst zieht
# "Fahrzeug hat 78.500 km. Wartung ist demnächst fällig." den Tachostand aus dem
# Vorsatz herein, und "Wartung fällig. Reifen bei 72.000 km gewechselt" eine
# Zahl aus dem Folgesatz.
#
# Ein Punkt ist nur dann ein Satzende, wenn danach Leerraum UND ein Großbuchstabe
# (oder das Textende) folgt. Sonst wären "ca. 72.000 km" und "72.000" selbst
# jedes Mal Satzgrenzen — genau daran ist die erste Fassung am echten Satz
# "Letzte Wartung laut Verkäufer bei ca. 72.000 km durchgeführt." gescheitert:
# sie schnitt hinter "ca." ab und fand die Zahl nicht mehr.
_SATZENDE = re.compile(r"(?:[!?\n]|\.(?=\s+[A-ZÄÖÜ]|\s*$))")

MAX_PLAUSIBEL_KM = 2_000_000


class Wartungsangabe:
    """Eine im Inserat ausdrücklich genannte Wartung.

    `km` und `datum` können einzeln fehlen — genannt wird, was dasteht.
    `rohtext` ist der Ausschnitt, aus dem die Angabe stammt; er macht die
    Extraktion im Zweifel nachvollziehbar.
    """

    __slots__ = ("km", "datum", "rohtext", "art", "beleg")

    def __init__(self, km: int | None, datum: str | None, rohtext: str,
                 art: str | None = None, beleg: str | None = None):
        self.km = km
        self.datum = datum
        self.rohtext = rohtext
        # KCR-12 (Live-Runde 11.12.): die ART der genannten Arbeit ("Ölservice", "Öl- und Filterwechsel",
        # "Inspektion") wie im Inserat geschrieben; None bei allgemeinen Wörtern ("Wartung", "Service").
        # Bisher wurde aus "Letzter Ölservice bei 61.000 km" nur "Wartung bei rund 61.000 km".
        self.art = art
        # "vorhanden" / "fehlt" / "unklar" / None (siehe `_beleg_zur_wartung`). Eine ANGABE, kein geprüfter Nachweis.
        self.beleg = beleg

    def __eq__(self, other):
        return (isinstance(other, Wartungsangabe) and self.km == other.km
                and self.datum == other.datum)

    def __repr__(self):
        return f"Wartungsangabe(km={self.km}, datum={self.datum!r})"

    def anzeige(self) -> str:
        """Menschenlesbare Kurzform der ANGABE, immer als Angabe formuliert."""
        teile = []
        if self.km is not None:
            teile.append(f"bei rund {self.km:,} km".replace(",", "."))
        if self.datum:
            teile.append(f"im {self.datum}")
        return " ".join(teile)

    def anzeige_mit_art(self) -> str:
        """Wie `anzeige()`, mit der genannten Art der Arbeit in Klammern: "bei rund 61.000 km (Ölservice)"."""
        return self.anzeige() + (f" ({self.art})" if self.art else "")


# Allgemeine Auslöser tragen keine eigene Art -- "Wartung bei rund 72.000 km" bleibt wie bisher.
_ALLGEMEIN = re.compile(r"^(?:wartung(?:en)?|service|kundendienst|durchsicht)$", re.IGNORECASE)
# Belegangaben (KCR-12, B1/B2). Vier Zustände, alle nur ANGABE des Inserats: "vorhanden", "fehlt" (ausdrücklich
# verneint), "unklar" (Unterlagen erwähnt, aber dieser Angabe nicht eindeutig zuzuordnen) und None (nirgends
# erwähnt). Verneinung wird VOR dem Vorhandensein geprüft ("Rechnung ist nicht mehr vorhanden").
BELEGWORT = r"(?:rechnung|beleg|nachweis|quittung)"
_VERNEINT = r"(?:nicht|nie|kein\w*)"
# Ein Satz(teil), der NUR von der Unterlage handelt -- "Die Rechnung ist vorhanden.", "keine Rechnung vorhanden",
# "Rechnungen liegen nicht mehr vor". "Die Rechnung für die Bremsen liegt vor" oder "Ein Nachweis zum
# Zahnriemenwechsel liegt nicht vor" nennen einen anderen Bezug und passen bewusst nicht.
_REINER_BELEGSATZ = re.compile(
    r"^\s*(?:(?:und|aber|jedoch|leider|auch)\s+)?(?:(?:die|der|das|eine?|keine?|ohne)\s+)?"
    r"(?:(?:zugehörige|passende|entsprechende)\s+)?"
    r"(?P<dok>rechnung(?:en)?|beleg\w?|nachweise?|quittung(?:en)?|fotos?|gutachten)"
    r"(?:\s+(?:und|sowie)\s+(?:rechnung|fotos?|gutachten))?"
    r"(?:\s+(?:dazu|hierzu|hierfür|dafür|darüber|ist|sind|liegt|liegen|leider|noch|nicht|nie|mehr|auch|vollständig))*"
    r"(?:\s+(?:vorhanden|vor|da|verfügbar|dabei|auffindbar|fehlt|fehlen))?\s*[.!]?\s*$", re.IGNORECASE)
_DAZU = re.compile(r"(?<![a-zäöüß])(?:dazu|hierzu|hierfür|dafür|darüber)(?![a-zäöüß])", re.IGNORECASE)
_NUR_KM_DATUM = re.compile(r"^\s*(?:bei\s+|im\s+|am\s+)?(?:rund\s+|ca\.\s*)?[\wäöü]*\s*\d[\d./\s]*(?:km|tkm)?\s*$",
                           re.IGNORECASE)
_ANDERES_BAUTEIL = re.compile(r"zahnriemen|steuerkette|wasserpumpe|brems|reifen|kupplung|batterie|stoßfänger|auspuff"
                              r"|klimaanlage|fahrwerk", re.IGNORECASE)


def satzteile(satz: str) -> list[str]:
    return [t.strip() for t in re.split(r"[,;](?!\d)|(?<![A-Za-zÄÖÜäöüß])(?:aber|jedoch)(?![A-Za-zÄÖÜäöüß])", satz or "")
            if t.strip()]


def dok_status(teil: str, wort: str = BELEGWORT) -> str | None:
    """"fehlt" / "vorhanden" / "unklar" für eine Unterlage in diesem Satzteil; None, wenn sie nicht genannt ist."""
    if not re.search(wort, teil or "", re.IGNORECASE):
        return None
    fehlt = (rf"(?<![a-zäöüß])(?:kein\w*|ohne|weder|fehlende\w*)\s+(?:[a-zäöüß]+\s+){{0,2}}\w*{wort}"
             rf"|{wort}\w*[^.]{{0,40}}?(?:{_VERNEINT}\s+(?:mehr\s+)?(?:vorhanden|vor(?![a-zäöüß])|da(?![a-zäöüß])"
             rf"|verfügbar|dabei|auffindbar|belegt)|fehlt|fehlen|verloren)"
             rf"|(?:nicht|nie)\s+(?:mehr\s+)?(?:durch|per|mit)\s+(?:eine\s+)?\w*{wort}")
    if re.search(fehlt, teil, re.IGNORECASE):
        return "fehlt"
    da = (rf"{wort}\w*[^.]{{0,40}}?(?:(?:liegt|liegen)(?![a-zäöüß])[^.]{{0,15}}?(?<![a-zäöüß])vor(?![a-zäöüß])"
          rf"|vorhanden|dabei|belegt)|(?<![a-zäöüß])(?:mit|per|laut)\s+\w*{wort}")
    m = re.search(da, teil, re.IGNORECASE)
    if m and not re.search(rf"(?<![a-zäöüß]){_VERNEINT}(?![a-zäöüß])", m.group(0), re.IGNORECASE):
        return "vorhanden"
    return "unklar"


def reiner_belegsatz(teil: str) -> bool:
    """Darf dieser Satz(teil) der unmittelbar vorangehenden Angabe zugeordnet werden? Ein bejahender PLURAL ohne
    "dazu" ("Die Rechnungen liegen vor") kann die ganze Historie meinen und bleibt unzugeordnet."""
    m = _REINER_BELEGSATZ.match(teil or "")
    if not m:
        return False
    plural = re.match(r"rechnungen|belege$|nachweise$|quittungen", m.group("dok"), re.IGNORECASE)
    return not plural or bool(_DAZU.search(teil)) or dok_status(teil) == "fehlt"


def _beleg_zur_wartung(text: str, start: int, ende: int) -> str | None:
    """Belegstatus GENAU der Wartung, deren Auslöserwort bei `start` steht."""
    grenzen = [m.end() for m in _SATZENDE.finditer(text)]
    anfang = max((g for g in grenzen if g <= start), default=0)
    saetze, pos = [], anfang
    for g in [g for g in grenzen if g > ende] + [len(text) + 1]:
        saetze.append(text[pos:g].strip(" .!?\n"))
        pos = g
    satz, folge = saetze[0], (saetze[1] if len(saetze) > 1 else "")
    teile = satzteile(satz)
    wort = text[start:ende]
    i = next((n for n, t in enumerate(teile) if wort in t), 0)
    zugeordnet = [teile[i]] if teile else []
    mehrere_km = len(re.findall(_KM, satz, re.IGNORECASE)) > 1
    anderes = bool(_ANDERES_BAUTEIL.search(satz))
    if mehrere_km and teile and len(re.findall(_KM, teile[i], re.IGNORECASE)) != 1:
        zugeordnet = []
    j = i + 1
    while zugeordnet and j < len(teile) and not anderes:
        if reiner_belegsatz(teile[j]):
            zugeordnet.append(teile[j])
        elif not _NUR_KM_DATUM.match(teile[j]):
            break
        j += 1
    if zugeordnet and j >= len(teile) and not anderes and not mehrere_km and reiner_belegsatz(folge) \
            and not re.match(r"\s*(?:foto|gutachten)", folge, re.IGNORECASE):
        zugeordnet.append(folge)
    stati = {dok_status(t) for t in zugeordnet} - {None}
    if len(stati) == 1:
        return stati.pop()
    if stati or re.search(BELEGWORT, text, re.IGNORECASE):
        return "unklar"
    return None


def _art_aus(text: str, start: int, ende: int) -> str | None:
    """Das ganze Auslöserwort ("Ölservice", "Öl- und Filterwechsel", "Inspektion"), sonst None."""
    while ende < len(text) and (text[ende].isalpha()):
        ende += 1
    while start > 0 and text[start - 1].isalpha():
        start -= 1
    wort = text[start:ende].strip()
    if not wort or _ALLGEMEIN.match(wort):
        return None
    return wort[0].upper() + wort[1:]


def _beleg_aus(fenster: str) -> str | None:
    if _BELEG_FEHLT.search(fenster):
        return "fehlt"
    if _BELEG_DA.search(fenster):
        return "vorhanden"
    return None


def _zahl(roh: str) -> int | None:
    ziffern = roh.replace(".", "").replace(" ", "")
    if not ziffern.isdigit():
        return None
    return int(ziffern)


def _km_aus(fenster: str) -> int | None:
    m = re.search(_KM, fenster, re.IGNORECASE)
    if not m:
        return None
    wert = _zahl(m.group(1))
    if wert is None:
        return None
    # "72 tkm" meint 72.000 km.
    if m.group(2).lower() in ("tkm", "ttkm"):
        wert *= 1000
    # Eine nackte zweistellige Zahl vor "km" ist fast immer "72 tkm" gemeint,
    # aber das ist Raten — deshalb wird sie NICHT hochgerechnet, sondern
    # verworfen: 72 km Laufleistung bei einer Wartungsangabe ist unplausibel.
    if wert < 100 or wert > MAX_PLAUSIBEL_KM:
        return None
    return wert


def _datum_aus(fenster: str) -> str | None:
    m = re.search(_MMJJJJ, fenster)
    if m:
        return f"{int(m.group(1)):02d}/{m.group(2)}"
    m = re.search(_MONAT_WORT, fenster, re.IGNORECASE)
    if m:
        return f"{_MONATE[m.group(1).lower()]:02d}/{m.group(2)}"
    return None


def extrahiere(*texte: str | None) -> Wartungsangabe | None:
    """Die erste ausdrückliche Wartungsangabe aus den übergebenen Texten.

    Rückgabe None, wenn das Inserat keine konkrete Zahl zur Wartung nennt —
    der Normalfall. Dann bleibt die offene Verkäuferfrage bestehen.
    """
    for text in texte:
        if not text:
            continue
        for treffer in re.finditer(_AUSLOESER, text, re.IGNORECASE):
            fenster = _satzfenster(text, treffer.start(), treffer.end())
            km = _km_aus(fenster)
            datum = _datum_aus(fenster)
            if km is None and datum is None:
                continue
            return Wartungsangabe(km=km, datum=datum, rohtext=fenster.strip(),
                                  art=_art_aus(text, treffer.start(), treffer.end()),
                                  beleg=_beleg_zur_wartung(text, treffer.start(), treffer.end()))
    return None


def _satzfenster(text: str, start: int, ende: int) -> str:
    """Der Satz um das Auslöserwort, zusätzlich auf `_FENSTER` begrenzt.

    Beidseitig begrenzt: eine Zahl aus dem Vor- oder Folgesatz gehört nicht zu
    dieser Wartungsangabe.
    """
    links = max(0, start - _FENSTER)
    vorher = text[links:start]
    grenzen = list(_SATZENDE.finditer(vorher))
    if grenzen:
        links += grenzen[-1].end()

    rechts = min(len(text), ende + _FENSTER)
    nachher = text[ende:rechts]
    grenze = _SATZENDE.search(nachher)
    if grenze:
        rechts = ende + grenze.start()

    return text[links:rechts]


def aus_request(req) -> Wartungsangabe | None:
    return extrahiere(getattr(req, "beschreibung", None), getattr(req, "freitext", None))


def widerspruch_km(angabe: Wartungsangabe | None, kilometerstand: int | None) -> bool:
    """True, wenn die genannte Wartung ÜBER dem aktuellen Tachostand liegt."""
    if angabe is None or angabe.km is None or not kilometerstand:
        return False
    return angabe.km > kilometerstand


def prompt_zeile(angabe: Wartungsangabe | None) -> str | None:
    if angabe is None:
        return None
    beleg = {"vorhanden": "; Rechnung laut Inserat vorhanden", "fehlt": "; Beleg laut Inserat fehlt"}.get(angabe.beleg, "")
    return (f"Letzte Wartung laut Inserat: {angabe.anzeige_mit_art()}{beleg} "
            f"(ANGABE des Inserats, kein geprüfter Nachweis)")
