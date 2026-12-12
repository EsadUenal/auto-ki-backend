from __future__ import annotations

"""
Motor-Applicability-Gate für Baureihen-Schwachstellen (DATA-SAFETY-RUNTIME-GATE).

DER BEFUND (DATA-TRUTH-AUDIT)
-----------------------------
`schwachstelle_baureihe` hängt ausschließlich an `baureihe_id`. Eine Einschränkung
auf eine bestimmte Motorisierung steht — wenn überhaupt — als FREITEXT im
`bauteil`-Feld. Gemessen: 257 von 1.460 Zeilen (17,6 %) tragen so eine
Einschränkung, 193 davon direkt im `bauteil`; **98 davon haben Schweregrad `hoch`**
und konnten damit bisher den Empfehlungs-Floor auslösen.

Drei reproduzierte Fehlzuordnungen:

  BMW 320i F30 (Benziner)  -> "Steuerkette (N47 Dieselmotoren)"   [Floor ausgelöst]
  BMW 525i E60 (R6)        -> "V10-Motor (M5)"                    [Floor ausgelöst]
  Audi A3 1.6 MPI (Sauger) -> "Turbolader (TFSI-Motoren)"         [Floor ausgelöst]

In allen drei Fällen ist der DB-Satz für sich genommen richtig — er gilt nur einer
ANDEREN Motorisierung. Der Nutzer bekam eine `kritisch`-priorisierte Kaufaktion und
eine verschärfte Kaufempfehlung für ein Bauteil, das sein Fahrzeug nicht besitzt.

DAS PRINZIP (bewusst wie app/recall_filter.py, nicht wie eine NLP-Engine)
------------------------------------------------------------------------
Dies ist ein reines LAUFZEIT-Gate. Es wird keine DB-Zeile geändert, gelöscht oder
umgeschrieben. Entschieden wird ausschließlich, ob ein vorhandener Satz DIESES
Fahrzeug betreffen KANN — mit derselben Dreistufigkeit wie bei Rückrufen:

  "kompatibel"    -> unverändertes Verhalten
  "unklar"        -> Hinweis bleibt erhalten, trägt aber keine harte Wirkung
  "incompatible"  -> vollständig raus: keine Evidence, keine Kaufaktion, kein
                      Floor, nicht in den LLM-Kontext

KEINE ERFUNDENEN WISSENSTABELLEN
--------------------------------
Es gibt hier bewusst KEINE gepflegte Liste "welcher Motorcode ist Diesel". Eine
solche Liste wäre genau die Art unbelegten Zusatzwissens, die der Audit im
Datenbestand kritisiert hat. Stattdessen werden drei Signale ausgewertet, die
alle aus BEREITS VORHANDENEN, strukturierten Daten stammen:

  1. KRAFTSTOFF — explizite Wörter ("Dieselmotoren", "Benziner", "Elektro") im
     Scope, verglichen mit `motorvariante.kraftstoff`. Normalisierung über
     `recall_filter._norm_kraftstoff` (dieselbe Funktion, die die Rückruf-
     Applicability benutzt — keine zweite Kraftstoff-Semantik im Code).

  2. BAUART — Zylinderangaben ("V10", "Sechszylinder") im Scope, verglichen mit
     `motorvariante.zylinder`.

  3. KONTRAST INNERHALB DER BAUREIHE — ein Variantenkürzel im Scope (z. B. "TFSI",
     "N47", "M5") gilt nur dann als ausschließend, wenn es in DERSELBEN Baureihe
     tatsächlich unterscheidet: mindestens eine Schwestervariante trägt es,
     die erkannte Variante nicht. Das Urteil kommt damit aus der Motorliste der
     Baureihe selbst, nicht aus Zusatzwissen dieses Moduls.

REIHENFOLGE (wichtig, sonst entstehen Fehlausschlüsse)
------------------------------------------------------
Ein EXPLIZITER Kraftstoff-Treffer beweist Zugehörigkeit und schlägt den
Kontrast-Test. Beispiel: Insignia B 2.0 Diesel mit der Schwachstelle
"Dieselmotoren (1.6 CDTI, 2.0 CDTI)" — die Bezeichnung des Fahrzeugs lautet
"2.0 Diesel (174 PS)" und enthält das Kürzel "CDTI" NICHT. Ohne diese Reihenfolge
würde der Kontrast-Test den Satz fälschlich ausschließen, obwohl das explizite
Wort "Dieselmotoren" die Zugehörigkeit belegt.

Aus demselben Grund darf ein Kürzel NICHT auf einen Kraftstoff zurückgerechnet
werden ("TFSI ⇒ Benzin"), um daraus KOMPATIBILITÄT abzuleiten: der A3 1.6 MPI ist
ebenfalls ein Benziner und wäre damit fälschlich als betroffen bestätigt worden.
Kürzel wirken ausschließlich über den Kontrast-Test.
"""

import logging
import re

from app.recall_filter import _norm_kraftstoff

log = logging.getLogger(__name__)

KOMPATIBEL = "kompatibel"
UNKLAR = "unklar"
INKOMPATIBEL = "incompatible"


def varianten_applicability(fakt: dict, identity) -> tuple[str, str]:
    """Additional variant dimensions in the existing applicability gate.

    Explicit rules are conjunctive. Missing attributes remain unknown; a known
    contradiction always wins. Intrinsic component scopes do not depend on a
    generation or manufacturer (AdBlue is diesel, HV requires electrification).
    """
    from app.getriebe import normalisiere as norm_getriebe
    rules = dict(fakt.get("applicability_rules") or {})
    scope = rules.pop("scope", None)
    scoped = {
        "diesel_only": ("fuel", ["diesel"]), "petrol_only": ("fuel", ["benzin"]),
        "phev_only": ("powertrain", ["PHEV"]), "ev_only": ("powertrain", ["EV", "BEV"]),
        "ice_only": ("powertrain", ["ICE"]),
        "manual_only": ("transmission", ["manuell"]),
        "automatic_only": ("transmission", ["automatik"]),
    }
    if scope in scoped:
        key, values = scoped[scope]
        rules[key] = values
    # Only component names and explicit qualifiers, never an incidental mention
    # such as 'especially with automatic transmission' in general wear prose.
    text = _scope_text(fakt)
    if fakt.get("mangel"):
        text += " " + fakt["mangel"] + " " + (fakt.get("betroffene_baujahre") or "")
    if re.search(r"\badblue\b|dieselpartikelfilter", text, re.I):
        rules.setdefault("fuel", ["diesel"])
    if re.search(r"hochvolt|hv[- ]?batterie|traktionsbatterie|antriebsbatterie", text, re.I):
        # "BEV" ist der kanonische Wert der Identität (app/kraftstoff_powertrain.py);
        # ohne ihn galt ein Hochvolt-Fakt an einem Elektroauto als "incompatible".
        rules.setdefault("powertrain", ["PHEV", "HEV", "EV", "BEV"])
    if re.search(r"plug[- ]?in|\bphev\b", text, re.I):
        rules.setdefault("powertrain", ["PHEV"])
    if re.search(r"\b(?:nur|bei|für)\s+(?:fahrzeugen mit\s+)?(?:schaltgetriebe|handschalter)", text, re.I):
        rules.setdefault("transmission", ["manuell"])
    if re.search(r"\b(?:nur|bei|für)\s+(?:fahrzeugen mit\s+)?automatik", text, re.I):
        rules.setdefault("transmission", ["automatik"])
    unknown = False
    # GAS-1: Gasanlagen-Bauteil (CNG-Tank, LPG-Anlage, Gasanlage …) als eigene Achse — nur wo der
    # KaufCheck den Gasantrieb bewertet hat (app/gasantrieb.py). Widerspruch schließt aus, Unbekanntes
    # bleibt unklar; eine passende Gasart ist hier nur "kein Widerspruch".
    from app import gasantrieb as _gas
    if _gas.gas_bewertet(identity):
        gas_scope = _gas.gas_bauteil_scope(text)
        if gas_scope:
            from app.kraftstoff_powertrain import fahrzeug_achsen
            fuel_g, pts_g = fahrzeug_achsen(identity=identity)
            gas_passt = _gas.scope_passt(gas_scope, _gas.aus_identitaet(identity), fuel_g, pts_g)
            if gas_passt is False:
                return INKOMPATIBEL, "gas_widerspruch"
            unknown |= gas_passt is None
    for name, values in rules.items():
        value = getattr(identity, name, None)
        if name not in ("fuel", "powertrain", "transmission", "drivetrain", "engine_code", "generation", "year"):
            unknown = True
            continue
        if value is None:
            unknown = True
            continue
        if name == "year":
            from app.recall_filter import _baujahr_passt
            fits = _baujahr_passt(str(values), value)
            if fits is False:
                return INKOMPATIBEL, "year_widerspruch"
            unknown |= fits is None
            continue
        values = values if isinstance(values, (tuple, list, set)) else [values]
        norm = (_norm_kraftstoff if name == "fuel" else norm_getriebe if name == "transmission"
                else lambda x: str(x).casefold())
        actual = norm(value)
        if actual is None:
            unknown = True
        elif actual not in {norm(x) for x in values}:
            return INKOMPATIBEL, f"{name}_widerspruch"
    return (UNKLAR, "variante_unbekannt") if unknown else (KOMPATIBEL, "kein_widerspruch")

# Antriebe mit Hochvolt-System — dieselbe Gleichsetzung wie in recall_filter
# (ein "Hybrid"-Scope schließt einen PHEV nicht aus).
_HAT_HOCHVOLT = {"phev", "elektro"}

# Explizite Kraftstoff-/Antriebswörter. NUR diese begründen einen Kraftstoff-Scope;
# Variantenkürzel tun es ausdrücklich nicht (siehe Modulkopf).
#
# Die Wörter werden mit VOLLEN Wortgrenzen gesucht, nicht als Teilstring. Der
# Smoke-Test des Gates hat gezeigt, warum das nötig ist: "Elektronik/Infotainment"
# enthält den Teilstring "elektro" und hätte als Elektro-Scope gegolten — eine
# harmlose Infotainment-Schwachstelle wäre an jedem Verbrenner ausgeblendet worden.
# Deshalb stehen hier die tatsächlichen Vollformen; Komposita wie "Diesel-Modelle"
# trennt die Wortgrenze am Bindestrich ohnehin korrekt ab.
_KRAFTSTOFF_WORTE = (
    "dieselmotoren", "dieselmotor", "diesel",
    "benzinmotoren", "benzinmotor", "benziner", "benzin", "ottomotor",
    "plug-in-hybrid", "plugin", "phev",
    "mild-hybrid", "mildhybrid",
    "hybrid", "elektro", "elektromotor", "elektrisch",
)
_KRAFTSTOFF_RE = {
    wort: re.compile(rf"(?<![A-Za-zÄÖÜäöü]){re.escape(wort)}(?![A-Za-zÄÖÜäöü])",
                     re.IGNORECASE)
    for wort in _KRAFTSTOFF_WORTE
}

# Zylinderangaben. "V10" & Co. sowie die ausgeschriebenen deutschen Formen.
_ZYLINDER_WORTE = {
    "dreizylinder": 3, "vierzylinder": 4, "fünfzylinder": 5, "fuenfzylinder": 5,
    "sechszylinder": 6, "achtzylinder": 8, "zehnzylinder": 10, "zwölfzylinder": 12,
    "zwoelfzylinder": 12,
}
_ZYLINDER_CODE = re.compile(r"\b[VWR](\d{1,2})\b")

# Klammerzusätze sind der Ort, an dem die Einschränkung in dieser DB tatsächlich
# steht (gemessen: 193 von 257 Fällen im `bauteil`-Feld, überwiegend in Klammern).
_KLAMMER = re.compile(r"\(([^)]*)\)")

# Kandidaten für ein Variantenkürzel: GROSSBUCHSTABEN/Ziffern-Token wie "TFSI",
# "N47", "M5". Ein normal geschriebenes Wort ("Automatik", "Vorderachse") ist
# bewusst KEIN Kandidat — sonst würde jeder Getriebe- oder Achsenzusatz als
# Motorkürzel missgedeutet.
#
# Der Bindestrich TRENNT (er ist kein Token-Zeichen): "TFSI-Motoren" muss in
# "TFSI" + "Motoren" zerfallen, sonst scheitert die Formprüfung am kleingeschriebenen
# zweiten Teil und der Scope bliebe unerkannt — genau der Fall
# "Turbolader (TFSI-Motoren)" aus dem Audit.
_TOKEN = re.compile(r"[A-Za-zÄÖÜäöü0-9][A-Za-zÄÖÜäöü0-9.]*")
_KUERZEL_FORM = re.compile(r"^[A-Z0-9][A-Z0-9.]*$")
# Rein numerische Token ("2.0", "1.4") sind HUBRAUMANGABEN, keine Motorfamilien.
# Sie dürfen weder Zugehörigkeit belegen noch ausschließen: die Bezeichnung
# "2.0 FSI (150 PS)" trägt "2.0" und hätte den Scope "(1.4 TFSI, 1.8 TFSI,
# 2.0 TFSI)" sonst fälschlich als passend bestätigt — obwohl ein 2.0 FSI kein
# 2.0 TFSI ist. Genau dieser Fall steht im Audit als P0.
_NUR_ZAHL = re.compile(r"^[0-9][0-9.]*$")


def _scope_text(s: dict) -> str:
    """Der Text, aus dem eine Motor-Einschränkung gelesen werden darf.

    Bewusst NUR das `bauteil`-Feld plus alle Klammerzusätze aus `beschreibung`.
    Eine beiläufige Erwähnung im Fließtext ("… auch bei Dieselmotoren bekannt")
    ist KEINE Einschränkung und darf keinen Ausschluss auslösen — sonst würde ein
    allgemeiner Fahrwerksmangel an einem Benziner verschwinden, nur weil im
    Beschreibungstext das Wort "Diesel" vorkommt.
    """
    bauteil = (s.get("bauteil") or "").strip()
    klammern = " ".join(_KLAMMER.findall(s.get("beschreibung") or ""))
    return f"{bauteil} {klammern}".strip()


# KCR-11 (Live-Runde 11.12., Octavia 2.0 TDI): dieselbe Einschränkung steht in der DB nicht nur in Klammern
# ("Wasserpumpe (1.2 TSI, 1.4 TSI)"), sondern auch als FOKUSANGABE im Fließtext ("…, insbesondere bei den 1.2 TSI
# und 1.4 TSI Motoren." / "Betrifft vor allem die 1.2 TSI und 1.4 TSI Motoren."). Bisher wurde nur die Klammerform
# gelesen; der Hinweis erschien deshalb in einem 2.0-TDI-Check in Risiken, Besichtigung, Probefahrt und
# Verkäuferfragen.
#
# Eine Fokusformel ("insbesondere", "vor allem") ist schwächer als eine Klammer-Einschränkung: sie sagt "vor allem
# dort", nicht "nur dort". Als vollwertiger Scope gelesen schloss sie in der Seed-Messung auch falsch aus (A3 8P:
# ZMS "bei Dieselmotoren und leistungsstärkeren Benzinern" verschwand an jedem Benziner; Focus Mk3: "1.0 EcoBoost
# Motoren und Dieselmotoren" schloss den 1.0 EcoBoost aus). Deshalb gilt für den Fließtext eine ENGERE Regel
# (`_fokus_widerspruch`): nur ausdrücklich genannte MOTOREN (Hubraum + Familienkürzel, "1.2 TSI") zählen, und
# ausgeschlossen wird nur, wenn die erkannte Variante weder das Kürzel trägt noch einen der genannten Hubräume hat
# und das Kürzel die Baureihe tatsächlich teilt. Kraftstoff-, Zylinder- oder Leistungsklassen im Fließtext
# ("Dieselmotoren", "leistungsstärkere Modelle") schließen nichts aus. Eine beiläufige Erwähnung ("… auch bei
# Dieselmotoren bekannt") ist keine Fokusformel. Ein Punkt zwischen Ziffern ("1.4") ist kein Satzende.
_FOKUS = re.compile(
    r"(?<![A-Za-zÄÖÜäöüß])(?:insbesondere|vor\s+allem|besonders|haupts(?:ä|ae)chlich|vorwiegend|überwiegend"
    r"|ueberwiegend|nur|ausschlie(?:ß|ss)lich)\s+(?:bei|an|in)\s+((?:[^.;!?]|(?<=\d)\.(?=\d))+)"
    r"|(?<![A-Za-zÄÖÜäöüß])betrifft\s+(?:vor\s+allem|insbesondere|haupts(?:ä|ae)chlich|vorwiegend|nur"
    r"|ausschlie(?:ß|ss)lich)\s+((?:[^.;!?]|(?<=\d)\.(?=\d))+)",
    re.IGNORECASE)


def _kraftstoffe(text: str) -> set[str]:
    """Alle explizit genannten Kraftstoffe/Antriebe — normalisiert."""
    out: set[str] = set()
    for wort, muster in _KRAFTSTOFF_RE.items():
        if muster.search(text):
            norm = _norm_kraftstoff(wort)
            if norm:
                out.add(norm)
    return out


def _zylinder(text: str) -> set[int]:
    """Alle im Scope genannten Zylinderzahlen."""
    out: set[int] = set()
    t = text.lower()
    for wort, n in _ZYLINDER_WORTE.items():
        if wort in t:
            out.add(n)
    for treffer in _ZYLINDER_CODE.findall(text):
        n = int(treffer)
        if 2 <= n <= 16:
            out.add(n)
    return out


def _kuerzel(text: str) -> list[str]:
    """Variantenkürzel-Kandidaten aus dem Scope.

    Gefiltert wird auf die FORM (Großbuchstaben/Ziffern), nicht auf eine Liste
    bekannter Motorfamilien — dieses Modul führt bewusst kein eigenes Motorwissen.
    """
    out: list[str] = []
    for roh in _TOKEN.findall(text):
        tok = roh.strip(".")
        if len(tok) < 2 or not _KUERZEL_FORM.match(tok):
            continue
        if _NUR_ZAHL.match(tok):          # Hubraum-/Jahresangabe, kein Motorkürzel
            continue
        if tok.lower() in _ZYLINDER_WORTE or _ZYLINDER_CODE.fullmatch(tok):
            continue
        if tok not in out:
            out.append(tok)
    return out


def _variantentext(m: dict | None) -> str:
    return f"{(m or {}).get('bezeichnung') or ''} {(m or {}).get('motorcode') or ''}"


def _traegt(text: str, kuerzel: str) -> bool:
    """Ob `text` das Kürzel als eigenständiges Token trägt.

    Wortgrenzen sind entscheidend: "2.0 FSI" darf NICHT als Treffer für "TFSI"
    gelten (und umgekehrt) — genau daran hing der reproduzierte Audi-Fehlbefund.
    """
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(kuerzel)}(?![A-Za-z0-9])",
                     text, re.IGNORECASE) is not None


def _unterscheidet_in_baureihe(kuerzel: str, baureihe: dict | None,
                               variante_id: str | None) -> bool:
    """Trennt dieses Kürzel die Motorvarianten DIESER Baureihe tatsächlich?

    True nur, wenn mindestens eine ANDERE Variante derselben Baureihe das Kürzel
    trägt. Damit stammt das Urteil aus der Motorliste der Baureihe und nicht aus
    Zusatzwissen dieses Moduls. Bei weniger als zwei Varianten ist "unterscheidend"
    bedeutungslos -> False.
    """
    motoren = (baureihe or {}).get("motoren") or []
    if len(motoren) < 2:
        return False
    return any(
        m.get("variante_id") != variante_id and _traegt(_variantentext(m), kuerzel)
        for m in motoren
    )


# Motorcode-Form: Familienkennung aus Buchstaben + Ziffern ("N20", "B47"). Rein
# FORMBASIERT wie `_KUERZEL_FORM`: dieses Modul führt keine Tabelle bekannter Motoren.
_MOTORFAMILIE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,2}\d{2,3})(?=[A-Z0-9]|(?![A-Za-z0-9]))")
_CODE_KUERZEL = re.compile(r"^[A-Z]{1,2}\d{2,3}$")


def _motorcode_widerspruch(kuerzel: list[str], motorcode: str | None) -> bool:
    """Nennt der Scope AUSSCHLIESSLICH Motorcodes, und trägt das Fahrzeug einen
    ausdrücklich ANDEREN Motorcode?

    Beispiel: Scope "N20", Fahrzeug-Motorcode "N13B16" (Familie N13). Weder ein
    fehlender noch ein andersartiger (nicht code-förmiger) Motorcode löst das aus:
    ein Ausschluss braucht den positiven Widerspruch, nie fehlende Daten.
    """
    if not kuerzel or not all(_CODE_KUERZEL.match(k) for k in kuerzel):
        return False
    familien = set(_MOTORFAMILIE.findall((motorcode or "").upper()))
    if not familien:
        return False
    return not (set(kuerzel) & familien)


def schwachstelle_applicability(s: dict, motor_match: dict | None,
                                baureihe: dict | None, *,
                                motorcode_widerspruch: bool = False) -> tuple[str, str]:
    """Betrifft diese Baureihen-Schwachstelle die erkannte Motorisierung? (siehe `_scope_applicability`)

    Zusätzlich zur Klammer-/Bauteil-Einschränkung prüft KCR-11 die engere Fließtext-Fokusregel
    (`_fokus_widerspruch`) -- aber nur, wo die Klammerprüfung KEINE positive Zugehörigkeit belegt hat."""
    ergebnis = _scope_applicability(s, motor_match, baureihe, motorcode_widerspruch=motorcode_widerspruch)
    if ergebnis[0] == KOMPATIBEL and ergebnis[1] in ("kein_scope", "kein_widerspruch"):
        kuerzel = _fokus_widerspruch(s, motor_match, baureihe)
        if kuerzel:
            log.info("Motor-Applicability: Fokusangabe zu '%s' schließt Variante %r aus (genannte Motoren %s, "
                     "Kürzel %r unterscheidet in Baureihe %r)", (s.get("bauteil") or "")[:60],
                     (motor_match or {}).get("variante_id"), _fokus_motoren(s), kuerzel, (baureihe or {}).get("id"))
            return INKOMPATIBEL, "fokus_motor_widerspruch"
    return ergebnis


_FOKUS_MOTOR = re.compile(r"(?<![0-9.])(\d)[.,](\d)\s*-?\s*([A-Z][A-Za-z]*[A-Z][A-Z0-9]*)(?![A-Za-z0-9])")
_HUBRAUM_VARIANTE = re.compile(r"(?<![0-9.])(\d)[.,](\d)(?![0-9])")


def _fokus_motoren(s: dict) -> list[tuple[str, str]]:
    """(Hubraum, Kürzel) je ausdrücklich genanntem Motor in einer Fokusangabe ("1.2 TSI und 1.4 TSI")."""
    out: list[tuple[str, str]] = []
    for m in _FOKUS.finditer(s.get("beschreibung") or ""):
        for h in _FOKUS_MOTOR.finditer(m.group(1) or m.group(2) or ""):
            paar = (f"{h.group(1)}.{h.group(2)}", h.group(3))
            if paar not in out:
                out.append(paar)
    return out


def _fokus_widerspruch(s: dict, motor_match: dict | None, baureihe: dict | None) -> str | None:
    """Das Kürzel, mit dem eine Fokusangabe die erkannte Variante belegbar NICHT meint -- sonst None.

    Ausschluss nur, wenn ALLES zutrifft: (1) die Fokusangabe nennt konkrete Motoren (Hubraum + Kürzel),
    (2) der Hubraum der Variante ist bekannt und keiner der genannten, (3) die Variante trägt keines der
    genannten Kürzel, (4) mindestens eines der Kürzel trägt eine ANDERE Variante derselben Baureihe (dieselbe
    Kontrastregel wie bei Klammern, kein Motorwissen in diesem Modul). Gleicher Hubraum oder gleiches Kürzel
    (1.4 eHybrid zu "1.4 TSI", 1.0 TSI zu "1.2 TSI") bleibt zugeordnet."""
    if not motor_match:
        return None
    motoren = _fokus_motoren(s)
    if not motoren:
        return None
    variantentext = _variantentext(motor_match)
    hub = _HUBRAUM_VARIANTE.search(motor_match.get("bezeichnung") or "")
    if not hub:
        return None
    if f"{hub.group(1)}.{hub.group(2)}" in {h for h, _ in motoren}:
        return None
    kuerzel = []
    for _h, k in motoren:
        if k not in kuerzel:
            kuerzel.append(k)
    if any(_traegt(variantentext, k) for k in kuerzel):
        return None
    for k in kuerzel:
        if _unterscheidet_in_baureihe(k, baureihe, motor_match.get("variante_id")):
            return k
    return None


def _scope_applicability(s: dict, motor_match: dict | None,
                         baureihe: dict | None, *,
                         motorcode_widerspruch: bool = False) -> tuple[str, str]:
    """Betrifft diese Baureihen-Schwachstelle die erkannte Motorisierung?

    Rückgabe: (applicability, grund) mit applicability aus
    {"kompatibel", "unklar", "incompatible"}. `grund` ist ein kurzer, stabiler
    Code für Logging/Tests — kein Nutzertext.

    Ohne erkannte Motorvariante wird NIE ausgeschlossen: dann ist die Zugehörigkeit
    schlicht nicht bestimmbar ("unklar"), genau wie bei Rückrufen ohne erkannten
    Motor. Ein Ausschluss braucht einen positiven Widerspruchsbeweis, nie das
    bloße Fehlen von Daten.

    `motorcode_widerspruch` (Vorgabe False = bisheriges Verhalten aller Aufrufer,
    KaufCheck/VerkaufCheck): True lässt einen AUSDRÜCKLICH anderen Motorcode
    (Scope "N20", Fahrzeug "N13B16") auch dann ausschließen, wenn der Kraftstoff
    übereinstimmt. Nur die AutoFinder-Ausgabe schaltet das ein.
    """
    scope = _scope_text(s)
    if not scope:
        return KOMPATIBEL, "kein_scope"

    scope_kraftstoffe = _kraftstoffe(scope)
    scope_zylinder = _zylinder(scope)
    kuerzel = _kuerzel(scope)
    hat_scope = bool(scope_kraftstoffe or scope_zylinder or kuerzel)
    if not hat_scope:
        return KOMPATIBEL, "kein_scope"

    if not motor_match:
        return UNKLAR, "motor_unbekannt"

    fahrzeug_zylinder = motor_match.get("zylinder")
    # Final-Stabilization (Cluster D): Kraftstoff- und Antriebsart-Scope werden
    # auf GETRENNTEN Achsen geprüft (app/kraftstoff_powertrain.py). Vorher
    # verglich diese Stelle den Scope "(Benzinmotoren)" mit dem DB-Rohwert
    # "Mild-Hybrid" eines TFSI und schloss die Schwachstelle aus.
    from app.kraftstoff_powertrain import fahrzeug_achsen, scopes_passen
    kraftstoff_passt = None
    if scope_kraftstoffe:
        fuel, powertrains = fahrzeug_achsen(
            db_kraftstoff=motor_match.get("kraftstoff"), bezeichnung=motor_match.get("bezeichnung"),
            motorcode=motor_match.get("motorcode"))
        kraftstoff_passt = scopes_passen(scope_kraftstoffe, fuel, powertrains)

    # ── 1) Harte Widersprüche ────────────────────────────────────────────────
    if kraftstoff_passt is False:
        return INKOMPATIBEL, "kraftstoff_widerspruch"

    if scope_zylinder and isinstance(fahrzeug_zylinder, int) and fahrzeug_zylinder > 0:
        if fahrzeug_zylinder not in scope_zylinder:
            return INKOMPATIBEL, "zylinder_widerspruch"

    if motorcode_widerspruch and _motorcode_widerspruch(kuerzel, motor_match.get("motorcode")):
        return INKOMPATIBEL, "motorcode_widerspruch"

    # ── 2) Positive Zugehörigkeit — schlägt den Kontrast-Test ────────────────
    # Reihenfolge ist bewusst so (siehe Modulkopf): ein explizit passender
    # Kraftstoff belegt die Zugehörigkeit auch dann, wenn die Bezeichnung des
    # Fahrzeugs das im Scope genannte Kürzel nicht wörtlich führt.
    if kraftstoff_passt is True:
        return KOMPATIBEL, "kraftstoff_treffer"
    if scope_zylinder and fahrzeug_zylinder in scope_zylinder:
        return KOMPATIBEL, "zylinder_treffer"

    variantentext = _variantentext(motor_match)
    if any(_traegt(variantentext, k) for k in kuerzel):
        return KOMPATIBEL, "kuerzel_treffer"

    # ── 3) Kontrast innerhalb der Baureihe ───────────────────────────────────
    for k in kuerzel:
        if _unterscheidet_in_baureihe(k, baureihe, motor_match.get("variante_id")):
            log.info("Motor-Applicability: '%s' schließt Variante %r aus (Kürzel %r "
                     "unterscheidet in Baureihe %r)", (s.get("bauteil") or "")[:60],
                     motor_match.get("variante_id"), k, (baureihe or {}).get("id"))
            return INKOMPATIBEL, "kuerzel_kontrast"

    return KOMPATIBEL, "kein_widerspruch"


def gefilterte_schwachstellen(schwachstellen: list[dict] | None,
                              motor_match: dict | None,
                              baureihe: dict | None) -> list[dict]:
    """Die EINE zentrale Allowed-List für Baureihen-Schwachstellen.

    Analog zu `recall_filter.gefilterte_rueckrufe`: alle Aufrufer (Evidence,
    LLM-DB-Kontext) lesen dieselbe Entscheidung, damit nirgends eine zweite,
    ungefilterte Liste entsteht — genau der Fehler, den Reliability-Sprint 4 bei
    den Rückrufen beheben musste.

    Die zurückgegebenen Kopien tragen zusätzlich `motor_applicability` und
    `motor_applicability_grund`. Baujahres-Filterung passiert NICHT hier: die
    liegt unverändert bei den Aufrufern (P0-2).
    """
    out: list[dict] = []
    for s in schwachstellen or []:
        applicability, grund = schwachstelle_applicability(s, motor_match, baureihe)
        if applicability == INKOMPATIBEL:
            continue
        out.append({**s, "motor_applicability": applicability,
                    "motor_applicability_grund": grund})
    return out


def ausgeschlossene_schwachstellen(schwachstellen: list[dict] | None,
                                   motor_match: dict | None,
                                   baureihe: dict | None) -> list[dict]:
    """Komplement zu `gefilterte_schwachstellen` — für Diagnose und Tests."""
    out: list[dict] = []
    for s in schwachstellen or []:
        applicability, grund = schwachstelle_applicability(s, motor_match, baureihe)
        if applicability == INKOMPATIBEL:
            out.append({**s, "motor_applicability": applicability,
                        "motor_applicability_grund": grund})
    return out
