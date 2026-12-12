from __future__ import annotations

"""
Bekannte Fakten aus dem Inserat: EINE Quelle für "was ENFAL schon weiß".

BEFUND (Production-Run BMW M4 F82)
----------------------------------
Das Inserat nannte "Letzte Wartung laut Verkäufer bei ca. 64.000 km". Der
Prüfplan fragte trotzdem "Wann war die letzte Wartung, und was wurde dabei
gemacht?". Derselbe Fehler galt nach dem 330i-Closing als behoben.

Ursache war nicht die Extraktion, sondern die Obergrenze des Prüfplans: die
geschärfte Frage entstand als fahrzeugspezifische Aktion mit Rang 340 und fiel
bei jedem Fahrzeug mit vielen Schwachstellen aus `MAX_SPEZIFISCH_PRO_BEREICH`
heraus. Sobald sie herausfiel, kam die allgemeine Katalogfrage zurück, denn
deren Ausblendung (`deckt`) hing daran, dass die spezifische Aktion ÜBERLEBT.
Dieselbe Fehlerklasse hatte vorher schon den Vorbesitzer getroffen.

DIE REGEL
---------
Ein bekannter Fakt darf nirgends wieder als unbekannt erscheinen, egal welche
Obergrenze, welcher Rückfall oder welcher Textgenerator gerade greift. Deshalb
schärft ein bekannter Fakt die KATALOGTEXTE selbst: der Basis-Katalog kennt
keine Obergrenze, die geschärfte Fassung ist immer da. Die fahrzeugspezifischen
Aktionen bleiben zusätzlich bestehen; überlebt eine, blendet `deckt` den
Katalogpunkt wie bisher aus.

Für den Freitext des Modells gibt es ein enges Netz (`bereinige_bericht`): es
ersetzt nur eine FRAGE, die einen bekannten Fakt als unbekannt behandelt.

Alle Texte bleiben ANGABEN des Inserats: "laut Inserat", kein Nachweis.
"""

import re
from dataclasses import dataclass

from app.servicehistorie import (
    NICHT_VORHANDEN as SH_NICHT_VORHANDEN, TEILWEISE as SH_TEILWEISE,
    VOLLSTAENDIG_ANGEGEBEN as SH_VOLLSTAENDIG, status as servicehistorie_status,
)
from app.wartungsangabe import (
    _AUSLOESER, _SATZENDE, Wartungsangabe, dok_status, reiner_belegsatz, satzteile, aus_request as wartungsangabe_aus_request, widerspruch_km,
)

UNFALLFREI = "unfallfrei"
UNFALL = "unfall"
UNKNOWN = "unknown"

# Tri-State (KaufCheck-Final-Stabilization): die frühere, pro Feld eigene
# String-Heuristik ist ersetzt durch das EINE zentrale Modell in
# app/tristate.py. Diese Funktionen bleiben als stabile Fassade (Rückgabewerte
# unverändert), damit alle bisherigen Konsumenten dieselbe Semantik bekommen:
# eine ausdrückliche Nichtangabe ("nicht angegeben", "keine eindeutige
# Angabe", "Unfallfrei: nicht angegeben", "Ob … unfallfrei ist, ist unklar")
# kann nie mehr zu einer Behauptung werden.
from app import tristate as _ts
from app.tristate import ist_unbekannt_angabe  # noqa: F401  (öffentliche API)


def unfall_detail(req) -> "_ts.TriState":
    return _ts.bewerte(_ts.UNFALL, getattr(req, "unfallfrei", None), _ts.request_text(req))


def unfall_status(req) -> str:
    z = unfall_detail(req)
    if z.state == _ts.CLAIMED_ABSENT:
        return UNFALLFREI
    if z.state == _ts.CLAIMED_PRESENT:
        return UNFALL
    return UNKNOWN


def tuning_status(req) -> str:
    z = _ts.bewerte(_ts.TUNING, getattr(req, "tuning", None), _ts.request_text(req))
    return {"claimed_absent": "absent", "claimed_present": "present"}.get(z.state, UNKNOWN)



@dataclass(frozen=True)
class BekannteFakten:
    letzte_wartung: Wartungsangabe | None = None
    kilometerstand: int | None = None
    hu_bis: str | None = None
    hu_konflikt: object | None = None   # app.hu_termin.HuKonflikt
    # KCR-03: deterministische Bewertung des HU-Termins gegen das Prüfdatum
    # (app.hu_termin.HuBewertung). Ohne sie bleibt der Text neutral wie bisher.
    hu_bewertung: object | None = None
    unfall: str = UNKNOWN
    vorbesitzer: int | None = None
    servicehistorie: str | None = None
    # Tri-State-Details aller Inseratsthemen (app/tristate.py). Nur Angaben,
    # nie ein geprüfter Befund ("verified" existiert in diesem Modell nicht).
    unfall_eingeschraenkt: bool = False
    angaben: dict | None = None
    # KCR-12 (Live-Runde 11.12.): konkrete Inseratsätze, WÖRTLICH -- die Reparatur eines Schadens ("Nach einem
    # Auffahrunfall wurde der hintere Stoßfänger 2024 in einer Werkstatt ersetzt. Die Rechnung ist vorhanden.")
    # und die Angabe zur Servicehistorie ("Die Wartungsrechnungen ab 2022 liegen vor, frühere Nachweise fehlen.").
    # Bisher wurden daraus nur allgemeine Fragen ("Welcher Schaden lag vor …?"). Angaben, kein Nachweis.
    schaden_angabe: str | None = None
    service_angabe: str | None = None

    @property
    def wartung_widerspruch(self) -> bool:
        return widerspruch_km(self.letzte_wartung, self.kilometerstand)


def _hu_konflikt(req):
    from app.hu_termin import konflikt_aus_request
    return konflikt_aus_request(req)


def aus_request(req, hu=None) -> BekannteFakten:
    """`hu`: optionale `HuBewertung` desselben Checks (dasselbe Prüfdatum wie
    Prompt, Empfehlungsgründe und `hu_pruefung`)."""
    km = getattr(req, "kilometerstand", None)
    unfall = unfall_status(req)
    angaben = _ts.fakten_aus_request(req)
    return BekannteFakten(
        letzte_wartung=wartungsangabe_aus_request(req),
        kilometerstand=km if isinstance(km, int) else None,
        hu_bis=(getattr(req, "tuev_bis", None) or "").strip() or None,
        hu_konflikt=_hu_konflikt(req),
        hu_bewertung=hu,
        unfall=unfall,
        vorbesitzer=getattr(req, "vorbesitzer", None),
        servicehistorie=servicehistorie_status(req),
        unfall_eingeschraenkt=angaben["unfall"].eingeschraenkt,
        angaben={k: v.as_dict() for k, v in angaben.items()},
        schaden_angabe=schadensangabe(req),
        service_angabe=serviceangabe(req),
    )


# ── KCR-12: wörtliche Inseratsätze zu Schaden/Reparatur und Servicehistorie ──
#
# Gelesen wird nur, was ausdrücklich dasteht, und es wird WÖRTLICH zitiert -- keine Umformulierung, keine
# Schlussfolgerung. Ein Schadenssatz braucht ein Schadenswort UND ein Reparaturwort ("Kratzer am Stoßfänger"
# ohne Reparatur ist keine Reparaturangabe); ein unmittelbar folgender Belegsatz ("Die Rechnung ist
# vorhanden.") gehört dazu.
_SCHADEN = re.compile(r"(?<![a-zäöüß])(?:\w*unfall(?!frei)\w*|\w*rempler|\w*schaden|\w*sch(?:ä|ae)den|delle\w*"
                      r"|beule\w*|hagel\w*|kollision\w*)", re.IGNORECASE)
_REP_VERB = (r"(?:repariert|instand\s*gesetzt|ersetzt|erneuert|getauscht|ausgetauscht|behoben|beseitigt"
             r"|(?:nach)?lackiert|gerichtet)")
# B3: auch der AUSDRÜCKLICH offene Schaden ist eine Angabe ("noch nicht repariert", "unrepariert").
_REP_OFFEN = re.compile(rf"(?<![a-zäöüß])(?:unrepariert\w*|(?:nicht|nie)\s+(?:mehr\s+|bisher\s+)?{_REP_VERB}"
                        rf"|reparatur\w*[^,;.]{{0,20}}?(?:steht\s+(?:noch\s+)?aus|noch\s+offen|ausstehend))",
                        re.IGNORECASE)
_REP_UNKLAR = re.compile(rf"(?<![a-zäöüß])(?:wird|werden|soll\w*|muss\w*|müsste\w*|teilweise|teils|nicht\s+fachgerecht)"
                         rf"(?![a-zäöüß])[^.;]{{0,40}}?{_REP_VERB}", re.IGNORECASE)
_REPARATUR = re.compile(rf"(?<![a-zäöüß])(?:{_REP_VERB}(?![a-zäöüß])|unrepariert\w*|reparatur\w*)", re.IGNORECASE)
_STATUS_FOLGESATZ = re.compile(rf"^(?:(?:er|sie|es|dieser|das|der\s+schaden)\s+)?(?:(?:ist|wurde)\s+)?"
                               rf"(?:(?:noch|bisher|bereits)\s+)?(?:nicht\s+)?(?:un)?{_REP_VERB}", re.IGNORECASE)
_SERVICE = re.compile(r"wartungsrechnung|serviceheft|scheckheft|servicehistorie|serviceunterlage|servicenachweis"
                      r"|(?<![a-zäöüß])nachweise(?![a-zäöüß])", re.IGNORECASE)
_MAX_ZITAT = 300


def _inseratsaetze(req) -> list[str]:
    out: list[str] = []
    for text in (getattr(req, "beschreibung", None), getattr(req, "freitext", None)):
        start = 0
        for m in _SATZENDE.finditer(text or ""):
            out.append((text or "")[start:m.start()].strip())
            start = m.end()
        out.append((text or "")[start:].strip())
    return [s for s in out if s]


def _zitat(satz: str) -> str:
    satz = " ".join(satz.split())
    return satz if len(satz) <= _MAX_ZITAT else satz[:_MAX_ZITAT].rsplit(" ", 1)[0] + " …"


# Verneinte oder offengelassene Schäden und Unterlagennamen ("Schadensgutachten", "schadenfrei") sind kein Schaden.
_KEIN_SCHADEN = re.compile(r"(?<![a-zäöüß])(?:kein\w*|ohne|nicht|nie|niemals|ob)(?![a-zäöüß])[^,;.]*?(?:schaden|sch(?:ä|ae)den|delle|beule"
                           r"|unfall|hagel|rempler|kollision)|(?:schaden|sch(?:ä|ae)den|unfall)s?-?(?:frei|gutachten|bericht"
                           r"|versicherung|klasse)|(?:schaden|sch(?:ä|ae)den)[^,;.]*?(?<![a-zäöüß])(?:unbekannt|nicht bekannt"
                           r"|keine)(?![a-zäöüß])", re.IGNORECASE)


# Eine ALLGEMEINE Angabe ("Unfallwagen", "Unfallschaden vorhanden", "hatte einen Unfall") ist kein Einzelschaden:
# neben einem konkret beschriebenen Schaden zählt sie nicht als weiterer (KCR-12).
_STARK_ALLGEMEIN = re.compile(r"unfall(?:wagen|fahrzeug|auto)\w*", re.IGNORECASE)
_NUR_ALLGEMEIN = re.compile(
    r"^\s*(?:(?:es|ist|war|hatte|hat|ein|eine|einen|einem|als|der|das|leichte[rn]?|kleine[rn]?|ehemalige[rn]?"
    r"|frühere[rn]?|handelt|sich|um)\s+)*(?:unfall(?:wagen|fahrzeug|auto|schaden|schäden)?\w*|vorsch(?:a|ä)den"
    r"|schaden|sch(?:ä|ae)den)(?:\s+(?:vorhanden|bekannt|gehabt|ja))?\s*[.!]?\s*$", re.IGNORECASE)


def _konkrete_schaeden(teil: str) -> int:
    """Zahl der konkret genannten Schäden in diesem Satzteil (ohne verneinte und allgemeine Angaben)."""
    if _KEIN_SCHADEN.search(teil) or _NUR_ALLGEMEIN.match(teil):
        return 0
    return sum(1 for m in _SCHADEN.finditer(teil) if not _STARK_ALLGEMEIN.fullmatch(m.group(0)))


def _nennt_schaden(teil: str) -> bool:
    return _konkrete_schaeden(teil) > 0 and not _ANAPHER.search(teil)


def _schadenssaetze(saetze: list[str]) -> list[list[str]]:
    """Je Schadensangabe: der Schadenssatz samt unmittelbar folgendem Status- bzw. reinem Belegsatz."""
    out: list[list[str]] = []
    for i, satz in enumerate(saetze):
        if not _SCHADEN.search(satz):
            continue
        rest = saetze[i + 1:i + 3]
        teile = [satz]
        if not _REPARATUR.search(satz):
            if rest and _STATUS_FOLGESATZ.search(rest[0]):
                teile.append(rest.pop(0))
            elif not any(_nennt_schaden(t) for t in satzteile(satz)):
                continue
        if rest and reiner_belegsatz(rest[0]):
            teile.append(rest[0])
        out.append(teile)
    return out


def schadensangabe(req) -> str | None:
    """Die Inseratsätze zu Schaden und Reparaturstand (samt direkt folgendem Belegsatz), wörtlich und UNGEKÜRZT;
    sonst None. Mehrere Schadensangaben bleiben alle erhalten -- eine reparierte darf keine offene verdrängen.
    Ausgewertet wird immer dieser volle Text; gekürzt wird nur das angezeigte Zitat (`schadenszitat`), damit die
    Grenze keinen erkannten Schaden aus der Antwort entfernt (KCR-12)."""
    gruppen = _schadenssaetze(_inseratsaetze(req))
    # Ein Schaden ohne Reparaturangabe bleibt neben anderen erhalten; ein EINZELNER ohne jede Angabe hat die
    # allgemeinen Texte zum unbekannten Reparaturstand, kein Zitat.
    konkret = sum(_konkrete_schaeden(t) for g in gruppen for s in g for t in satzteile(s))
    if not any(_REPARATUR.search(t) for g in gruppen for t in g) and konkret < 2:
        return None
    return " ".join((". ".join(t.rstrip(".") for g in gruppen for t in g) + ".").split()) if gruppen else None


def schadenszitat(text: str) -> str:
    """Das angezeigte Zitat einer Schadensangabe (höchstens `_MAX_ZITAT` Zeichen)."""
    return _zitat(text)


def schadens_status(zitat: str) -> str:
    """"ausgefuehrt", "offen", "unklar" (angekündigt, teilweise oder beides) oder "unbekannt" (kein Wort zur
    Reparatur) -- laut Inserat."""
    if not _REPARATUR.search(zitat):
        return "unbekannt"
    offen = bool(_REP_OFFEN.search(zitat))
    rest = _REP_OFFEN.sub(" ", zitat)
    if _REP_UNKLAR.search(rest):
        return "unklar"
    erledigt = bool(re.search(rf"(?<![a-zäöüß]){_REP_VERB}(?![a-zäöüß])", rest, re.IGNORECASE))
    status = ("unklar" if erledigt else "offen") if offen else ("ausgefuehrt" if erledigt else "unklar")
    # Mehrere Schäden, einer ohne Reparaturangabe: die Angabe zum anderen gilt nicht für alle.
    return "unklar" if _ohne_reparaturangabe(zitat) else status


def _ohne_reparaturangabe(zitat: str) -> bool:
    """Nennt das Zitat neben anderen einen Schaden, zu dem nichts über eine Reparatur dasteht?"""
    saetze = [s for s in (t.strip() for t in re.split(_SATZENDE, zitat)) if s]
    if sum(_nennt_schaden(t) for s in saetze for t in satzteile(s)) < 2:
        return False
    getrennt = _gruppen_je_schaden(zitat)
    if getrennt:
        return any(not _REPARATUR.search(" ".join(g)) for g in getrennt[0])
    return any(not _REPARATUR.search(s) and not (i + 1 < len(saetze) and _STATUS_FOLGESATZ.search(saetze[i + 1]))
               for i, s in enumerate(saetze) if _nennt_schaden(s))


SCHADEN_TEXTE = {
    "ausgefuehrt": {
        "frage": "Was umfasste die im Inserat genannte Reparatur, und gab es weitere Schäden?",
        "dokument": "Unfallreparatur dokumentieren lassen",
        "grenze": ("Die Angabe allein belegt nicht, wie und in welchem Umfang repariert wurde; ein Gutachten, "
                   "falls vorhanden, ebenfalls zeigen lassen."),
        "bericht": "Schaden und Reparatur laut Inserat"},
    "offen": {
        "frage": "Welchen Umfang hat der im Inserat genannte offene Schaden, und gibt es weitere Schäden?",
        "dokument": "Offenen Schaden dokumentieren lassen",
        "grenze": "Laut Inserat ist der Schaden nicht repariert. Die Angabe allein belegt seinen Umfang nicht.",
        "bericht": "Offener Schaden laut Inserat"},
    "unklar": {
        "frage": "Was ist am im Inserat genannten Schaden repariert, und was ist noch offen?",
        "dokument": "Schaden und Reparaturstand dokumentieren lassen",
        "grenze": "Die Angabe allein belegt nicht, was repariert wurde und was noch offen ist.",
        "bericht": "Schaden laut Inserat, Reparaturstand unklar"},
    "unbekannt": {
        "frage": "Welche Schäden liegen laut Inserat genau vor, und wurden sie überhaupt repariert?",
        "dokument": "Unterlagen zum Schaden zeigen lassen",
        "grenze": "Das Inserat sagt nicht, ob repariert wurde. Die Angabe allein belegt den Schadensumfang nicht.",
        "bericht": "Schäden laut Inserat, Reparaturstand nicht genannt"},
}


def serviceangabe(req) -> str | None:
    """Der Inseratsatz zur Servicehistorie (Serviceheft, Wartungsrechnungen, Nachweise), wörtlich; sonst None.
    Sätze mit einer konkreten Wartungsangabe oder einer Bauteilangabe (Zahnriemen) haben eigene Texte."""
    for satz in _inseratsaetze(req):
        if not _SERVICE.search(satz):
            continue
        if re.search(r"zahnriemen|steuerkette|wasserpumpe", satz, re.IGNORECASE):
            continue
        if re.search(_AUSLOESER, satz, re.IGNORECASE) and re.search(r"\d{2,3}[.\s]?\d{3}\s*km|\d+\s*tkm", satz,
                                                                   re.IGNORECASE):
            continue
        return _zitat(satz.rstrip(".") + ".")
    return None


# ── Geschärfte Katalogtexte ──────────────────────────────────────────────────

def wartung_frage(f: BekannteFakten) -> tuple[str, str] | None:
    """(Frage, Erläuterung) zur bekannten Wartungsangabe, sonst None."""
    w = f.letzte_wartung
    if w is None:
        return None
    if f.wartung_widerspruch:
        return ("Wie passt die genannte Wartung zum angegebenen Kilometerstand?",
                f"Das Inserat nennt eine letzte Wartung {w.anzeige_mit_art()}, der angegebene "
                f"Kilometerstand liegt mit {f.kilometerstand:,} km darunter. ".replace(",", ".")
                + "Eine der beiden Angaben stimmt nicht: vor der Besichtigung klären und am "
                  "Beleg nachvollziehen."
                + (" Laut Inserat fehlt ein Beleg dazu." if getattr(w, "beleg", None) == "fehlt" else ""))
    # KCR-12: Art der Arbeit ("Ölservice") und eine im selben Satz genannte Rechnung bleiben erhalten; gefragt
    # wird gezielt nach genau diesem Beleg bzw. nach dem fehlenden Beleg. Die Angabe bleibt unbestätigt.
    if getattr(w, "beleg", None) == "vorhanden":
        beleg = ("Laut Inserat liegt eine Rechnung dazu vor: diese Rechnung zeigen lassen und daran ausgeführte "
                 "Arbeiten, Werkstatt, Datum und Kilometerstand nachvollziehen. Die Angabe allein ist kein "
                 "geprüfter Nachweis.")
    elif getattr(w, "beleg", None) == "fehlt":
        beleg = ("Laut Inserat fehlt ein Beleg dazu: nach den ausgeführten Arbeiten und der Werkstatt fragen und "
                 "klären, ob sich eine Rechnung beschaffen lässt. Ohne Beleg bleibt die Angabe unbestätigt.")
    elif getattr(w, "beleg", None) == "unklar":
        beleg = ("Das Inserat erwähnt Unterlagen, ordnet dieser Wartung aber keinen Beleg eindeutig zu: nach der "
                 "Rechnung zu genau dieser Arbeit fragen und sie bei der Besichtigung zeigen lassen.")
    else:
        beleg = ("Ein Beleg wird im Inserat nicht genannt: nach den ausgeführten Arbeiten, der Werkstatt und "
                 "dem Beleg fragen und beides bei der Besichtigung zeigen lassen.")
    return (f"Was umfasste die im Inserat genannte Wartung {w.anzeige_mit_art()}?",
            f"Das Inserat nennt eine letzte Wartung {w.anzeige_mit_art()}. Offen bleibt der Umfang. {beleg}")


def _hu_status(f: BekannteFakten) -> str | None:
    return getattr(f.hu_bewertung, "status", None)


def hu_frage(f: BekannteFakten) -> tuple[str, str]:
    """(Frage, Erläuterung) zum angegebenen HU-Termin, nach dem Ergebnis der
    deterministischen Bewertung (app/hu_termin.py).

    KCR-03 (Passat, HU 07/2026 am 06.12.2026): der Text lautete unabhängig vom
    Prüfdatum "Laut Inserat läuft die HU bis 07/2026" — bei einer abgelaufenen HU
    eine falsche Gegenwartsaussage, und der Ablauf kam in der Frage nicht vor.
    Plausibel oder ohne Bewertung bleibt der bisherige Text.
    """
    b = f.hu_bewertung
    status = _hu_status(f)
    bericht = ("Den letzten Prüfbericht zeigen lassen: dort stehen auch Mängel, die ohne "
               "Beanstandung vermerkt wurden.")
    if status == "abgelaufen":
        return (f"Die HU ist laut Angabe seit {b.anzeige} abgelaufen: Wird vor dem Kauf eine "
                f"neue HU gemacht, und was stand im letzten Prüfbericht?",
                f"{b.hinweis} {bericht}")
    if status in ("ungewoehnlich_weit", "unlesbar"):
        return ("Was stand im Prüfbericht der letzten Hauptuntersuchung?",
                f"{b.hinweis} {bericht}")
    return ("Was stand im Prüfbericht der letzten Hauptuntersuchung?",
            f"Laut Inserat läuft die HU bis {f.hu_bis}. Den Bericht zeigen lassen: dort "
            f"stehen auch Mängel, die ohne Beanstandung vermerkt wurden.")


def _unterlagen_satz(zitat: str) -> str:
    """Gezielte Nachweisbitte zu einer Schadensangabe, je Unterlage nach Status: vorhanden (laut Inserat) ->
    zeigen lassen; verneint -> nicht anfordern; nicht eindeutig zugeordnet -> nachfragen (B2)."""
    offen = schadens_status(zitat) in ("offen", "unbekannt")
    unbekannt = schadens_status(zitat) == "unbekannt"
    zugeordnet: list[str] = []
    sonstige: list[str] = []
    davor = False       # gehoerte der vorige Satz zum Schaden?
    schaeden = 0
    start = 0
    saetze = []
    for m in _SATZENDE.finditer(zitat):
        saetze.append(zitat[start:m.start()].strip())
        start = m.end()
    saetze.append(zitat[start:].strip())
    for satz in [x for x in saetze if x]:
        schaden = bool(_SCHADEN.search(satz))
        schaeden += schaden
        laeuft = False
        for teil in satzteile(satz):
            if _SCHADEN.search(teil) or _REPARATUR.search(teil) and schaden:
                zugeordnet.append(teil)
                laeuft = True
            elif reiner_belegsatz(teil) and (laeuft or davor):
                zugeordnet.append(teil)
            else:
                sonstige.append(teil)
                laeuft = False
        davor = schaden
    status: dict[str, list[str]] = {"vorhanden": [], "fehlt": [], "unklar": []}
    for name, wort in (("Rechnung", "rechnung"), ("Fotos", "foto"), ("Gutachten", "gutachten")):
        werte = {dok_status(t, wort) for t in zugeordnet} - {None}
        if len(werte) == 1:
            status[werte.pop()].append(name)
        elif werte or any(re.search(wort, t, re.IGNORECASE) for t in sonstige):
            status["unklar"].append(name)

    def liste(namen: list[str]) -> str:
        return namen[0] if len(namen) == 1 else ", ".join(namen[:-1]) + " und " + namen[-1]

    teile = []
    if status["vorhanden"]:
        ziel = "den Schadensumfang" if offen else "Schadensumfang, Werkstatt und Datum"
        teile.append(f"Die genannten Unterlagen ({liste(status['vorhanden'])}) zeigen lassen und daran {ziel} "
                     f"nachvollziehen.")
    if status["fehlt"]:
        frage = "nach dem Schadensumfang fragen" if offen else "nach Werkstatt und Schadensumfang fragen"
        teile.append(f"Laut Inserat ist dazu nicht vorhanden: {liste(status['fehlt'])}. Deshalb {frage}.")
    if status["unklar"]:
        teile.append(f"Das Inserat erwähnt Unterlagen ({liste(status['unklar'])}), ordnet sie dem Schaden aber "
                     f"nicht eindeutig zu: nachfragen, wozu sie gehören.")
    if not teile and unbekannt:
        teile.append("Unterlagen werden im Inserat nicht genannt: nach dem Schadensumfang fragen und, falls "
                     "vorhanden, Fotos oder Gutachten zeigen lassen; eine Reparaturrechnung nur, falls tatsächlich "
                     "repariert wurde.")
    if not teile:
        teile.append("Unterlagen werden im Inserat nicht genannt: nach dem Schadensumfang fragen und, falls "
                     "vorhanden, Gutachten oder Kostenvoranschlag zeigen lassen." if offen else
                     "Unterlagen werden im Inserat nicht genannt: nach Rechnung, Werkstatt und Schadensumfang "
                     "fragen.")
    if schaeden > 1:
        teile.append("Das Inserat nennt mehrere Schadensangaben: je Schaden klären, welche Unterlage dazu gehört.")
    return " ".join(teile)


_ANAPHER = re.compile(r"^(?:(?:und|aber|jedoch)\s+)?(?:der|dieser)\s+schaden(?![a-zäöüß])", re.IGNORECASE)
_STATUSBEGINN = re.compile(rf"(?<![a-zäöüß])(?:wurde|worden|ist|war|wird|soll\w*|muss\w*|noch|nicht|nie|bereits|bisher"
                           rf"|teilweise|teils|fachgerecht|unrepariert\w*|{_REP_VERB})(?![a-zäöüß])", re.IGNORECASE)


def _gruppen_je_schaden(zitat: str) -> tuple[list[list[str]], list[str]] | None:
    """(Satzteile je Schaden, Satzteile ohne sicheren Bezug). Ein Satz(teil) gehört zum zuletzt genannten
    Schaden. None, wenn sich die Schäden nicht sicher trennen lassen (zwei Schadenswörter in einem Satzteil,
    "der Schaden" nach mehreren)."""
    gruppen: list[list[str]] = []
    frei: list[str] = []      # Satzteile ohne sicheren Bezug
    laeuft = False
    for satz in [s for s in (t.strip() for t in re.split(_SATZENDE, zitat)) if s]:
        for teil in satzteile(satz):
            treffer = _konkrete_schaeden(teil)        # allgemeine Angaben ("Unfallwagen") bilden keine Gruppe
            if _ANAPHER.search(teil) and gruppen:
                if len(gruppen) > 1:
                    return None
                gruppen[-1].append(teil)
                laeuft = True
            elif treffer > 1:
                return None
            elif treffer:
                gruppen.append([teil])
                laeuft = True
            elif laeuft and (_REPARATUR.search(teil) or reiner_belegsatz(teil)):
                gruppen[-1].append(teil)
            else:
                frei.append(teil)
                laeuft = False
    return gruppen, frei


def je_schaden(zitat: str) -> dict[str, str] | None:
    """Bei MEHREREN Schäden: Reparaturstand und Unterlage je Schaden, mit denselben Regeln wie beim einzelnen.
    None bei nur einem Schaden oder wenn sich die Schäden nicht sicher trennen lassen -- dann bleibt die
    Zuordnung offen."""
    getrennt = _gruppen_je_schaden(zitat)
    if not getrennt or len(getrennt[0]) < 2:
        return None
    gruppen, frei = getrennt
    namen: list[str] = []
    for g in gruppen:
        ende = _STATUSBEGINN.search(g[0])
        name = (g[0][:ende.start()] if ende else g[0]).strip(" .:!")
        if len(name) > 60:
            name = name[:60].rsplit(" ", 1)[0] + " …"
        namen.append(f"„{name if _SCHADEN.search(name) else _SCHADEN.search(g[0]).group(0)}“")
    if len(set(namen)) != len(namen):
        return None

    angaben, fragen, nachweise = [], [], []
    for name, g in zip(namen, gruppen):
        status = (schadens_status(". ".join(t.rstrip(".") for t in g) + ".")
                  if _REPARATUR.search(" ".join(g)) else "unbekannt")
        dok: dict[str, list[str]] = {"vorhanden": [], "fehlt": [], "unklar": []}
        for unterlage, wort in (("Rechnung", "rechnung"), ("Fotos", "foto"), ("Gutachten", "gutachten")):
            werte = {dok_status(t, wort) for t in g} - {None}
            if werte:
                dok[werte.pop() if len(werte) == 1 else "unklar"].append(unterlage)
        satz = {"ausgefuehrt": f"{name}: laut Inserat repariert.",
                "offen": f"{name}: laut Inserat nicht repariert.",
                "unklar": f"{name}: Reparaturstand laut Inserat unklar.",
                "unbekannt": f"{name}: Reparaturstand laut Inserat nicht genannt."}[status]
        for u in dok["vorhanden"]:
            satz += f" {u} dazu laut Inserat vorhanden (ungeprüfte Angabe)."
        if dok["fehlt"]:
            satz += f" Laut Inserat dazu nicht vorhanden: {', '.join(dok['fehlt'])}."
        if dok["unklar"]:
            satz += f" Zuordnung dazu unklar: {', '.join(dok['unklar'])}."
        angaben.append(satz)
        fragen.append({"ausgefuehrt": f"was umfasste die Reparatur bei {name}",
                       "offen": f"welchen Reparaturbedarf gibt es bei {name}",
                       "unklar": f"was ist bei {name} repariert und was offen",
                       "unbekannt": f"wurde {name} überhaupt repariert"}[status])
        if dok["vorhanden"]:
            nachweise.append(f"Zu {name} die genannten Unterlagen ({', '.join(dok['vorhanden'])}) zeigen lassen.")
        elif status == "unbekannt":
            nachweise.append(f"Zu {name} nach dem Schadensumfang fragen und, falls vorhanden, Fotos oder Gutachten "
                             f"zeigen lassen; eine Reparaturrechnung nur, falls tatsächlich repariert wurde.")
        elif status == "offen":
            nachweise.append(f"Zu {name}, falls vorhanden, Gutachten oder Kostenvoranschlag zeigen lassen.")
        elif dok["fehlt"]:
            nachweise.append(f"Zu {name} nach Werkstatt und Reparaturumfang fragen.")
        elif status == "ausgefuehrt":
            nachweise.append(f"Zu {name} nach Rechnung, Werkstatt und Reparaturumfang fragen.")
        else:
            nachweise.append(f"Zu {name} nach Reparaturstand und Unterlagen fragen.")
    if any(re.search(r"rechnung|foto|gutachten|beleg|nachweis|quittung", t, re.IGNORECASE) for t in frei):
        angaben.append("Eine weitere genannte Unterlage ist keinem Schaden eindeutig zugeordnet.")
    frage = ", und ".join(fragen) + "?"
    return {"frage": frage[0].upper() + frage[1:], "angaben": " ".join(angaben), "nachweise": " ".join(nachweise)}


def basistexte(f: BekannteFakten) -> dict[tuple[str, str], tuple[str | None, str]]:
    """Katalogpunkte, die ein bekannter Fakt schärft: {(bereich, schluessel):
    (neuer Titel oder None, neuer Text)}.

    Ersetzt wird nur, was den Fakt sonst als unbekannt behandeln würde oder ihn
    konkret prüfbar macht. Es entsteht kein zusätzlicher Punkt.
    """
    texte: dict[tuple[str, str], tuple[str | None, str]] = {}

    if f.vorbesitzer is not None:
        texte[("dokumente", "zb2")] = (None, (
            f"Teil II nennt den letzten Halter und die Zahl der Vorhalter. Das Inserat "
            f"gibt {f.vorbesitzer} Vorbesitzer an: Beides muss zusammenpassen, sonst nach "
            f"dem Grund fragen. Ein Eigentumsnachweis ist das Dokument nicht. Ohne Teil II "
            f"sollte kein Kauf stattfinden."))

    frage = wartung_frage(f)
    if frage is not None:
        texte[("verkaeuferfragen", "wartung")] = frage
        if not f.wartung_widerspruch:
            texte[("dokumente", "wartungsrechnungen")] = (None, (
                f"Rechnungen belegen den tatsächlichen Umfang der Arbeiten deutlich besser "
                f"als ein Stempel im Heft. Das gilt auch für die im Inserat genannte Wartung "
                f"{f.letzte_wartung.anzeige_mit_art()}: die Angabe allein belegt nicht, dass die "
                f"Arbeiten ausgeführt wurden."))

    if f.hu_konflikt is not None:
        k = f.hu_konflikt
        texte[("verkaeuferfragen", "hu")] = (
            f"Welcher HU-Termin gilt: {k.formular} oder {k.inserat}? Was steht im Prüfbericht?",
            f"Im Formular steht {k.formular}, im Inserattext {k.inserat}. Welcher Termin gilt, "
            f"bitte im HU-Bericht prüfen. Beide sind Angaben, keine ist belegt; Bericht und "
            f"Plakette am Fahrzeug zeigen lassen.")
    elif f.hu_bis:
        texte[("verkaeuferfragen", "hu")] = hu_frage(f)

    if f.unfall == UNFALLFREI and f.unfall_eingeschraenkt:
        texte[("verkaeuferfragen", "unfall")] = (
            "Welche Schäden, Nachlackierungen oder Reparaturen sind Ihnen bekannt?",
            "Das Inserat nennt keine bekannten Unfallschäden, schränkt das aber selbst ein "
            "(„bekannt“). Schäden, Nachlackierungen und Reparaturen ausdrücklich erfragen "
            "und die Antwort im Kaufvertrag festhalten.")
    elif f.unfall == UNFALLFREI:
        texte[("verkaeuferfragen", "unfall")] = (
            "Gab es trotz der Angabe „unfallfrei“ Schäden, Nachlackierungen oder ersetzte "
            "Teile?",
            "Das Inserat gibt das Fahrzeug als unfallfrei an. Auch kleine, fachgerecht "
            "reparierte Schäden erfragen und die Antwort im Kaufvertrag festhalten.")
    elif f.unfall == UNFALL and f.schaden_angabe:
        # KCR-12: die konkrete Inseratsangabe wird wörtlich wiedergegeben; gefragt wird nach dem, was sie offen
        # lässt (Umfang, weitere Schäden) und nach genau den genannten Unterlagen.
        einzeln = je_schaden(f.schaden_angabe)
        nachweis = (f"{einzeln['angaben']} {einzeln['nachweise']}" if einzeln
                    else _unterlagen_satz(f.schaden_angabe))
        texte[("verkaeuferfragen", "unfall")] = (
            einzeln["frage"] if einzeln else SCHADEN_TEXTE[schadens_status(f.schaden_angabe)]["frage"],
            f"Laut Inserat: „{schadenszitat(f.schaden_angabe)}“ Das ist eine Angabe des Inserats, kein geprüfter "
            f"Nachweis. {nachweis} Nach weiteren Schäden und Nachlackierungen "
            f"fragen und die Antwort im Kaufvertrag festhalten.")
    elif f.unfall == UNFALL:
        texte[("verkaeuferfragen", "unfall")] = (
            "Welcher Schaden lag vor, und wurde er überhaupt repariert?",
            "Das Inserat weist das Fahrzeug als nicht unfallfrei aus. Schadensumfang und Reparaturstand "
            "erfragen; falls repariert wurde, auch Werkstatt und Reparaturweg, und vorhandene Unterlagen "
            "zeigen lassen.")
    else:
        texte[("verkaeuferfragen", "unfall")] = (
            "Welche Schäden, Nachlackierungen oder Reparaturen gab es?",
            "Die Unfallhistorie ist nicht vollständig bekannt. Vor dem Kauf Schäden, "
            "Nachlackierungen und Reparaturhistorie klären und vorhandene Unterlagen zeigen lassen.")
        texte[("dokumente", "kaufvertrag")] = (
            None, "Die unklare Unfallhistorie und alle zugesicherten Angaben im Kaufvertrag "
                  "festhalten. Vorhandene Schadensgutachten und Reparaturrechnungen prüfen.")

    zitat_service = f" Laut Inserat: „{f.service_angabe}“" if f.service_angabe else ""
    if f.servicehistorie == SH_NICHT_VORHANDEN:
        texte[("dokumente", "serviceheft")] = (
            "Nach einzelnen Serviceunterlagen fragen",
            "Laut Inserat liegt keine Servicehistorie vor. Falls doch einzelne Rechnungen "
            "oder ein digitales Serviceprotokoll existieren, diese auf Datum, Kilometerstand "
            "und Werkstatt durchsehen." + zitat_service)
    elif f.servicehistorie == SH_TEILWEISE:
        texte[("dokumente", "serviceheft")] = (None, (
            "Die Servicehistorie ist laut Inserat nur teilweise vorhanden. Vorhandene "
            "Einträge auf Datum, Kilometerstand und Werkstattstempel durchsehen und "
            "festhalten, welche Zeiträume fehlen." + zitat_service
            + (" Für die als fehlend genannten Zeiträume nachfragen, ob sich Belege bei der Werkstatt "
               "beschaffen lassen." if f.service_angabe else "")))
    elif f.servicehistorie == SH_VOLLSTAENDIG:
        texte[("dokumente", "serviceheft")] = (None, (
            "Laut Inserat wird eine vollständige Servicehistorie angegeben. Auf durchgehende "
            "Einträge mit Datum, Kilometerstand und Werkstattstempel achten: die Angabe "
            "allein ist kein Nachweis." + zitat_service))
    return texte


# ── Fragen, die einen bekannten Fakt als unbekannt behandeln ─────────────────
#
# Genutzt vom Netz für den Berichtstext und von den Tests als Invariante. Die
# Muster fangen die FRAGE nach dem Fakt, nicht jede Erwähnung: "Beleg zur
# letzten Wartung zeigen lassen" ist keine Frage nach dem Zeitpunkt.
_FRAGE_LETZTE_WARTUNG = re.compile(
    r"wann\s+(?:war|erfolgte|fand|wurde)\s+(?:die\s+|der\s+|das\s+)?"
    r"(?:letzte[nr]?\s+|zuletzt\s+)(?:wartung|inspektion|service|kundendienst|ölwechsel"
    r"|oelwechsel)[^?\n]*\?"
    r"|wann\s+wurde\s+(?:das\s+fahrzeug|der\s+wagen|es|er)\s+(?:zuletzt\s+)?"
    r"(?:gewartet|inspiziert)[^?\n]*\?",
    re.IGNORECASE)
_FRAGE_HU = re.compile(
    r"(?:wann\s+(?:war|erfolgte|ist|läuft|laeuft)\s+(?:die\s+)?(?:letzte\s+|nächste\s+)?"
    r"(?:hu|hauptuntersuchung|tüv|tuev)\b|bis\s+wann\s+läuft\s+(?:die\s+)?(?:hu|tüv))"
    r"[^?\n]*\?",
    re.IGNORECASE)
_FRAGE_VORBESITZER = re.compile(
    r"wie\s+viele\s+(?:vorbesitzer|vorhalter|halter)[^?\n]*\?", re.IGNORECASE)


def unbekannt_fragen(text: str, f: BekannteFakten) -> list[str]:
    """Stellen in `text`, die einen BEKANNTEN Fakt als unbekannt erfragen."""
    treffer: list[str] = []
    if f.letzte_wartung is not None:
        treffer += [m.group(0) for m in _FRAGE_LETZTE_WARTUNG.finditer(text or "")]
    if f.hu_bis:
        treffer += [m.group(0) for m in _FRAGE_HU.finditer(text or "")]
    if f.vorbesitzer is not None:
        treffer += [m.group(0) for m in _FRAGE_VORBESITZER.finditer(text or "")]
    return treffer


def bereinige_bericht(bericht: str, f: BekannteFakten) -> tuple[str, list[str]]:
    """Ersetzt im Berichtstext jede Frage, die einen bekannten Fakt als
    unbekannt behandelt, durch die geschärfte Frage. Der übrige Text bleibt
    unverändert; ohne bekannten Fakt passiert nichts."""
    if not bericht:
        return bericht, []
    ersetzt: list[str] = []
    text = bericht

    frage = wartung_frage(f)
    if frage is not None:
        def _wartung(m: re.Match) -> str:
            ersetzt.append(m.group(0))
            return frage[0]
        text = _FRAGE_LETZTE_WARTUNG.sub(_wartung, text)

    if f.hu_bis:
        def _hu(m: re.Match) -> str:
            ersetzt.append(m.group(0))
            if f.hu_konflikt is not None:
                return (f"Welcher HU-Termin gilt: {f.hu_konflikt.formular} oder "
                        f"{f.hu_konflikt.inserat}? Was steht im Prüfbericht?")
            if _hu_status(f) == "abgelaufen":
                return hu_frage(f)[0]
            return (f"Was stand im Prüfbericht der letzten Hauptuntersuchung (HU laut Inserat "
                    f"bis {f.hu_bis})?")
        text = _FRAGE_HU.sub(_hu, text)

    if f.vorbesitzer is not None:
        def _vb(m: re.Match) -> str:
            ersetzt.append(m.group(0))
            return (f"Stimmt die Angabe von {f.vorbesitzer} Vorbesitzern mit der "
                    f"Zulassungsbescheinigung Teil II überein?")
        text = _FRAGE_VORBESITZER.sub(_vb, text)
    return text, ersetzt
