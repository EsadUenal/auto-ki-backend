from __future__ import annotations

"""
Gemeinsamer Anzeige-Formatter für kanonische KaufCheck-Felder.

BEFUNDE (Production-Runs)
-------------------------
  * "Fahrzeug eindeutig zugeordnet: BMW M4 F82 M4 ..." — die Hauptüberschrift
    war dedupliziert, die Empfehlungsgründe setzten dieselben Felder erneut
    per String-Verkettung zusammen.
  * "2.0 TFSI, 190 PS, Frontantrieb, 190 PS" — die Vergleichstabelle hängte
    die Leistung an einen Motortext, der sie bereits enthielt.
  * "mazda" — die Anzeige nutzte den casefold-Vergleichsschlüssel.
  * "Datenbasis" oben "Inserat + Web", unten "Datenbank + Web".
  * Kostenhinweis "300" ohne Einheit und ohne "ca.".

ROOT CAUSE: jede Berichtsstelle baute ihren Text selbst aus Rohfeldern.
REGEL: Text, der aus kanonischen Feldern entsteht, entsteht HIER — mit
Token-Deduplizierung, Anzeigeformen und Herkunftstexten aus EINER Quelle.
"""

import re

_KRAFTSTOFF = {"benzin": "Benzin", "diesel": "Diesel", "elektro": "Elektro"}
_POWERTRAIN = {"ICE": "Verbrenner", "MHEV": "Mild-Hybrid", "HEV": "Hybrid",
               "PHEV": "Plug-in-Hybrid", "BEV": "Elektro"}
_GETRIEBE = {"automatik": "Automatik", "manuell": "Schaltgetriebe"}
_QUELLE = {"enfal": "ENFAL-Fahrzeugdaten", "web": "Webquellen", "user": "Inserat/Nutzereingabe"}


# ── Token-Deduplizierung ─────────────────────────────────────────────────────

def _token_key(t: str) -> str:
    return re.sub(r"[^\wäöüß]+", "", t.casefold())


def ohne_wiederholung(*segmente, trenner: str = " ") -> str:
    """Verbindet Segmente; jedes Wort-Token erscheint höchstens einmal
    (global über alle Segmente, auch innerhalb eines Segments). Leere Segmente
    entfallen, es entsteht kein doppelter Trenner."""
    gesehen: set[str] = set()
    teile: list[str] = []
    for seg in segmente:
        if seg in (None, ""):
            continue
        neu = []
        # Klammergruppen ("(40 TFSI)") sind EINE Einheit: sie entfallen nur,
        # wenn alle ihre Tokens schon gezeigt wurden — sonst bleiben sie
        # vollständig stehen (kein "(40" ohne schließende Klammer).
        for einheit in re.findall(r"\([^)]*\)|\S+", str(seg)):
            if einheit.startswith("("):
                keys = {_token_key(w) for w in einheit.strip("()").split()} - {""}
                if not keys or keys <= gesehen:
                    continue
                gesehen |= keys
                neu.append(einheit)
                continue
            key = _token_key(einheit)
            if not key or key in gesehen:
                continue
            gesehen.add(key)
            neu.append(einheit)
        if neu:
            teile.append(" ".join(neu).strip(" ,;·"))
    return trenner.join(t for t in teile if t)


def liste_ohne_wiederholung(*segmente, trenner: str = ", ") -> str:
    """Wie `ohne_wiederholung`, aber ein Segment entfällt nur, wenn ALLE seine
    Tokens schon gezeigt wurden ("2.0 TFSI, 190 PS" + "190 PS" -> einmal)."""
    gesehen: set[str] = set()
    out: list[str] = []
    for seg in segmente:
        if seg in (None, ""):
            continue
        for teil in re.split(r"\s*,\s*", str(seg)):
            keys = {_token_key(w) for w in teil.split() if _token_key(w)}
            if not keys or keys <= gesehen:
                continue
            gesehen |= keys
            out.append(teil.strip())
    return trenner.join(out)


# ── Feldwerte ────────────────────────────────────────────────────────────────

def motorcode_liste(fe: dict) -> str:
    """Die Kandidatenliste für WARUM, Fahrzeugkontext und Tabelle (KCR-02).
    Offene Codes (kein Beleg für diese Variante) stehen nie unter den belegten."""
    alle = [str(c) for c in (fe.get("possible_values") or [])]
    offen = [c for c in alle if c in (fe.get("offen_values") or [])]
    belegt = [c for c in alle if c not in offen]
    if len(alle) == 1:
        return (f"möglicher Motorcode, Zuordnung nicht belegt: {alle[0]}" if offen
                else f"möglicher Motorcode: {alle[0]}")
    if not offen:
        return "mögliche Motorcodes: " + ", ".join(belegt)
    if not belegt:
        return "mögliche Motorcodes, Zuordnung je Code nicht belegt: " + ", ".join(offen)
    return (f"mögliche Motorcodes: {', '.join(belegt)}; "
            f"offen, Zuordnung nicht belegt: {', '.join(offen)}")

def wert(feld: str, value, fe: dict | None = None) -> str:
    """Anzeigeform eines kanonischen Felds, inklusive Mehrdeutigkeit."""
    fe = fe or {}
    state = fe.get("verification_state")
    moegliche = fe.get("possible_values") or []
    if state == "ambiguous" and moegliche:
        if feld == "engine_code":
            stand = "nicht bestätigt" if len(moegliche) == 1 else "nicht eindeutig"
            return f"{stand} ({motorcode_liste(fe)})"
        if feld == "powertrain":
            return ("nicht sicher bestimmbar (möglich: "
                    + ", ".join(_POWERTRAIN.get(p, p) for p in moegliche) + ")")
        return "nicht eindeutig (möglich: " + ", ".join(str(x) for x in moegliche) + ")"
    if value in (None, ""):
        return "nicht sicher bekannt"
    if feld == "fuel":
        return _KRAFTSTOFF.get(str(value).lower(), str(value))
    if feld == "powertrain":
        return _POWERTRAIN.get(str(value), str(value))
    if feld == "transmission":
        basis = _GETRIEBE.get(str(value).lower(), str(value))
        detail = fe.get("detail")
        return f"{basis} ({detail})" if detail else basis
    if feld == "horsepower":
        return f"{value} PS"
    return str(value)


def herkunft(fe: dict | None, feld: str | None = None) -> str:
    """Herkunftssatz eines Felds — die Nutzereingabe verliert nie ihre Herkunft."""
    fe = fe or {}
    state = fe.get("verification_state") or {
        "provided": "user_only", "identified": "reference_only", "web_verified": "web_only",
        "plausible": "plausible"}.get(fe.get("status"), "unknown")
    bestaetigt = [_QUELLE[c] for c in fe.get("confirmed_by") or [] if c in _QUELLE]
    raw = fe.get("raw_user_value")
    if state == "user_only":
        # N6-Fix (ENFAL-Reparaturpaket, 2026-11): Webquellen haben nur einen
        # TEIL einer zusammengesetzten Angabe bestätigt (z.B. "5.0 V8"
        # innerhalb von "5.0 V8, Heckantrieb", s. `_ist_teilbestaetigt()`) --
        # das Feld bleibt `user_only` (keine Vollbestätigung), aber der
        # bestätigte Teil wird genannt, statt das ganze Feld pauschal als
        # unbestätigt ODER pauschal als bestätigt auszuweisen.
        teile = fe.get("bestaetigte_teile")
        if teile:
            return ("laut Inserat/Nutzereingabe; „" + ", ".join(teile)
                    + "“ durch Webquellen bestätigt, übrige Angabe nicht unabhängig geprüft")
        return "laut Inserat/Nutzereingabe, nicht unabhängig bestätigt"
    if state == "user_confirmed":
        return "laut Inserat/Nutzereingabe; bestätigt durch " + " und ".join(bestaetigt or ["ENFAL-Fahrzeugdaten"])
    if state == "user_refined" and feld == "engine_name":
        # Der DB-Wert ist hier der NAME der Referenzvariante ("M4", "C300"), keine
        # Präzisierung der Inseratsangabe ("S55B30 3.0 Biturbo"): beide bleiben
        # getrennt sichtbar.
        return ("ENFAL-Referenzvariante zur Angabe im Inserat"
                + (f" („{raw}“)" if raw else ""))
    if state == "user_refined":
        zusatz = f" („{raw}“)" if raw else ""
        weitere = [b for b in bestaetigt if b != "ENFAL-Fahrzeugdaten"]
        return (f"laut Inserat/Nutzereingabe{zusatz}; durch ENFAL-Fahrzeugdaten präzisiert"
                + (", bestätigt durch " + " und ".join(weitere) if weitere else ""))
    if state == "conflict":
        ref = fe.get("reference_value")
        return ("laut Inserat/Nutzereingabe; ENFAL-Fahrzeugdaten nennen abweichend "
                + (f"„{ref}“" if ref else "einen anderen Wert") + ": vor Ort klären")
    if state == "reference_only":
        extra = " und Webquellen" if "Webquellen" in bestaetigt else ""
        return f"aus ENFAL-Fahrzeugdaten{extra} (Referenz), am Fahrzeug nicht geprüft"
    if state == "plausible":
        return "aus ENFAL-Fahrzeugdaten plausibilisiert, nicht gesichert"
    if state == "web_only":
        belege = fe.get("evidence")
        return ("über Webquellen plausibilisiert" + (f" ({belege})" if belege else "")
                + ", am Fahrzeug nicht geprüft")
    if state == "ambiguous":
        if fe.get("web_conflict"):
            return "ENFAL-Daten mehrdeutig, Webquellen widersprechen: nur per FIN/Fahrzeugschein klärbar"
        if feld == "engine_code" and len(fe.get("possible_values") or []) == 1:
            return "Kandidat aus ENFAL-Daten, nicht der belegte Motor: per FIN/Fahrzeugschein klären"
        return "ENFAL-Daten decken mehrere Varianten ab: per FIN/Fahrzeugschein klären"
    return "nicht sicher bekannt"


def feldzeile(label: str, feld: str, value, fe: dict | None) -> str:
    anzeige = wert(feld, value, fe)
    if anzeige.startswith("nicht ") or (fe or {}).get("verification_state") in (None, "unknown"):
        if (fe or {}).get("verification_state") in (None, "unknown"):
            return f"- {label}: nicht sicher bekannt."
        return f"- {label}: {anzeige} ({herkunft(fe, feld)})."
    web_konflikt = (fe or {}).get("web_conflict")
    zusatz = f"; Webquellen nennen abweichend „{web_konflikt}“" if web_konflikt else ""
    return f"- {label}: {anzeige} ({herkunft(fe, feld)}{zusatz})."


# ── Fahrzeugtitel ────────────────────────────────────────────────────────────

# Reporting-Hardening (Lexus-RC-F-Forensik, Folgeauftrag): BEFUND — ein
# Produktions-Satz wie "Fahrzeugidentität über Webquellen plausibilisiert:
# Lexus RC F 5.0 V8, Heckantrieb 477 PS" behauptet WEB-Bestätigung für die
# GANZE Zeichenkette, obwohl `fahrzeug_titel()` jedes gesetzte Feld blind
# aufnahm — unabhängig von dessen `verification_state`. "5.0 V8, Heckantrieb"
# stammte hier ausschließlich aus der Nutzereingabe (`state="user_only"`,
# siehe `VehicleIdentity.from_check_context()`), "Lexus"/"RC F"/"477 PS" WAREN
# tatsächlich web-bestätigt — der Satz unterschied das nicht.
#
# `_web_bestaetigt()` ist die EINE, generische Definition von "web-bestätigt"
# für ein kanonisches Feld, wiederverwendet von `herkunft()`s bestehender
# `state == "web_only"`-Semantik: entweder hat Web eine echte Lücke gefüllt
# (`web_only`) oder einen vorhandenen Wert zusätzlich bestätigt
# (`"web" in confirmed_by`, siehe `VehicleIdentity.apply_web_evidence()`).
# Kein Feld-/Fahrzeug-Spezialfall — gilt gleich für make/model/model_variant/
# generation/year/engine_name/engine_code/horsepower.
def _web_bestaetigt(identity, feld: str) -> bool:
    fe = (identity.field_evidence or {}).get(feld) or {}
    if fe.get("verification_state") == "web_only":
        return True
    return "web" in (fe.get("confirmed_by") or [])


def fahrzeug_titel(identity, *, mit_jahr: bool = True, mit_motor: bool = True,
                   nur_web_bestaetigt: bool = False) -> str:
    """EINE deduplizierte Fahrzeugbezeichnung für jede Berichtsstelle.

    `nur_web_bestaetigt=True` (Reporting-Hardening): für Sätze, die
    AUSDRÜCKLICH Web-Bestätigung behaupten (z.B. "Fahrzeugidentität über
    Webquellen plausibilisiert: ..."). Ein gesetztes Feld ohne Web-Anteil
    (reine Nutzer-/ENFAL-Angabe, `_web_bestaetigt()` == False) wird dann
    STILLSCHWEIGEND WEGGELASSEN — nie stillschweigend mit-bestätigt. Die
    NORMALE Fahrzeugüberschrift (Default `False`, z.B. `anzeige_titel` in
    app/kaufcheck.py oder die DB-Referenzvariante in
    app/empfehlung_gruende.py) zeigt weiterhin alle gesetzten Felder, auch
    reine, klar als solche herkunftsgekennzeichnete Nutzereingaben
    (`herkunft()` trägt diese Kennzeichnung bereits je Feldzeile)."""
    if identity is None:
        return ""

    def nur_wenn_web(feld: str, value):
        if nur_web_bestaetigt and value is not None and not _web_bestaetigt(identity, feld):
            return None
        return value

    code_roh = identity.engine_code if (identity.field_evidence.get("engine_code", {})
                                        .get("verification_state") not in ("ambiguous",)) else None
    ps_roh = f"{identity.horsepower} PS" if (mit_motor and identity.horsepower) else None
    return ohne_wiederholung(
        nur_wenn_web("make", identity.make),
        nur_wenn_web("model", identity.model),
        nur_wenn_web("model_variant", identity.model_variant),
        nur_wenn_web("generation", identity.generation),
        nur_wenn_web("year", str(identity.year) if (mit_jahr and identity.year) else None),
        nur_wenn_web("engine_name", identity.engine_name if mit_motor else None),
        nur_wenn_web("engine_code", code_roh if mit_motor else None),
        nur_wenn_web("horsepower", ps_roh))


# ── Kosten ───────────────────────────────────────────────────────────────────

# Tausenderform NUR mit mindestens einer Gruppe ("1.500"), sonst die volle
# Ziffernfolge ("1500") — sonst würde "1500-3000" als "150" gelesen.
_ZAHL = r"\d{1,3}(?:[.\s]\d{3})+(?:,\d+)?|\d+(?:,\d+)?"
_BETRAG = re.compile(rf"(?P<a>{_ZAHL})(?:\s*(?:-|–|bis)\s*(?P<b>{_ZAHL}))?\s*(?P<e>€|eur\b|euro\b)?",
                     re.IGNORECASE)
_FREMDWAEHRUNG = re.compile(r"\$|usd|£|gbp|chf|dollar|pfund", re.IGNORECASE)


def _zahl(text: str) -> int | None:
    t = text.replace(".", "").replace(" ", "").split(",")[0]
    return int(t) if t.isdigit() else None


def kosten_anzeige(roh: str | None) -> str | None:
    """Kostenangabe in EINER Form: "ca. 300 €" / "ca. 300–500 €".

    Fremdwährung, Prozent- oder Zeitangaben und unplausible Beträge ergeben
    "Kostenangabe nicht verifiziert" statt eines geratenen Euro-Betrags. Ohne
    Ziffer: None (kein Kostenhinweis)."""
    t = (roh or "").strip()
    if not t or not re.search(r"\d", t):
        return None
    if _FREMDWAEHRUNG.search(t) or re.search(r"%|km\b|monat|jahr", t, re.IGNORECASE):
        return "Kostenangabe nicht verifiziert"
    m = _BETRAG.search(t)
    if not m:
        return "Kostenangabe nicht verifiziert"
    a = _zahl(m.group("a"))
    b = _zahl(m.group("b")) if m.group("b") else None
    if a is None or a < 20 or a > 100_000 or (b is not None and (b < a or b > 200_000)):
        return "Kostenangabe nicht verifiziert"

    def eur(n: int) -> str:
        return f"{n:,}".replace(",", ".")
    return f"ca. {eur(a)}–{eur(b)} €" if b else f"ca. {eur(a)} €"
