"""
Grobe KI-Preisschätzung (optionale Von-bis-Spanne) für KaufCheck und VerkaufsCheck.

WAS DAS IST
-----------
Eine ehrlich gekennzeichnete Orientierung des Sprachmodells aus den Fahrzeugangaben
des Nutzers, im BESTEHENDEN Berichtsaufruf miterfragt (kein zweiter Modellaufruf, keine
Websuche, keine externe Datenquelle). Label für die Anzeige: LABEL.

WAS DAS NICHT IST
-----------------
* Kein Marktpreis und kein Ergebnis eines Vergleichs mit Inseraten. Die Marktdaten-
  Statusfelder (`research_status`, `price_assessment`, `marktpreis_min/max`,
  `preis_bewertung`) bleiben unberührt und fachlich korrekt: ohne belastbare
  Marktdaten bleibt `completed_no_market`.
* Kein Urteil: weder "günstig/teuer" noch eine Änderung von Kaufurteil oder
  Verkaufsstrategie. Das Ergebnis wird erst NACH allen Entscheidungen angehängt und
  fließt in keine hinein.
* Nicht vom Preis des Nutzers abhängig: Steht ein Preis (Angebotspreis,
  Preisvorstellung, private Untergrenze) oder eine erkennbare Preisforderung im
  Freitext im gemeinsamen Modellkontext, wird KEINE Spanne erfragt und keine gezeigt.
  Der reguläre Bericht behält seinen Prompt dann unverändert. Nur wo der Preis im
  Bericht nachweislich nicht verwertet wird (KaufCheck: nur Evidence-IDs werden
  übernommen), wird die strukturierte Preiszeile aus dem Prompt genommen.

WANN KEINE SPANNE ENTSTEHT (alles führt zu None, nie zu einem Fehler)
--------------------------------------------------------------------
Preis im Modellkontext (s.o.), zu wenige Fahrzeugangaben (Marke, Modell, Erstzulassungs-/Baujahr, Kilometerstand
müssen vorliegen), unsichere/widersprüchliche Zuordnung (mehrdeutig, nur Teilstring),
fehlende, nicht numerische, nicht positive oder vertauschte Grenzen, gleiche Grenzen,
eine Spanne breiter als Faktor 3 oder unplausible Beträge.
"""
from __future__ import annotations

import logging
import re
from typing import Any

log = logging.getLogger(__name__)

FELD = "ki_preisschaetzung"
LABEL = "Grobe KI-Preisschätzung · keine externen Vergleichsinserate"
QUELLE = "ki_schaetzung"

MIN_EUR = 100
MAX_EUR = 5_000_000
MAX_VERHAELTNIS = 3.0          # bis <= 3 x von, sonst keine aussagekräftige Spanne
_RUNDEN_AUF = 100

# Zuordnungen, bei denen die Identität nicht eindeutig ist (app/car_lookup.MATCH_*).
_IDENTITAET_UNSICHER = frozenset({"ambiguous", "substring_only", "token_inner", "marke_only"})

# Zeilenlabels, die NIE in den Schätzpfad des Prompts gelangen.
_PREIS_LABELS = ("preis:", "preisvorstellung:", "preisuntergrenze:")


def _jahr(req: Any) -> int | None:
    """Erstzulassungsjahr, sonst Baujahr. Widerspruch zwischen beiden -> None."""
    jahre: set[int] = set()
    ez = getattr(req, "erstzulassung", None)
    if ez:
        m = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", str(ez))
        if not m:
            return None
        jahre.add(int(m.group(1)))
    bj = getattr(req, "baujahr", None)
    if isinstance(bj, int) and not isinstance(bj, bool):
        if not 1900 <= bj <= 2100:
            return None
        jahre.add(bj)
    return next(iter(jahre)) if len(jahre) == 1 else None


def ausreichende_angaben(req: Any) -> bool:
    km = getattr(req, "kilometerstand", None)
    return bool(getattr(req, "marke", None) and getattr(req, "modell", None)
                and _jahr(req) is not None
                and isinstance(km, int) and not isinstance(km, bool) and km >= 0)


def identitaet_eindeutig(identitaet: dict | None) -> bool:
    art = (identitaet or {}).get("match_art")
    return art not in _IDENTITAET_UNSICHER


def _fmt_km(km: int) -> str:
    return f"{km:,}".replace(",", ".") + " km"


def angaben(req: Any) -> list[tuple[str, str]]:
    """Preisrelevante Angaben des Nutzers, strukturiert; Unbekanntes fehlt einfach.

    Enthält NIE Angebotspreis, Preisvorstellung oder Preisuntergrenze."""
    def liste(name: str) -> str:
        return ", ".join(str(x) for x in (getattr(req, name, None) or []) if str(x).strip())

    getriebe = getattr(req, "getriebe", None)
    ps = getattr(req, "leistung_ps", None)
    km = getattr(req, "kilometerstand", None)
    jahr = _jahr(req)
    felder: list[tuple[str, Any]] = [
        ("Marke", getattr(req, "marke", None)),
        ("Modell", getattr(req, "modell", None)),
        ("Variante", getattr(req, "variante", None)),
        ("Karosserie", getattr(req, "karosserie", None)),
        ("Erstzulassung/Baujahr", jahr),
        ("Motor", getattr(req, "motor", None)),
        ("Leistung", f"{ps} PS" if isinstance(ps, int) and ps > 0 else None),
        ("Kraftstoff", getattr(req, "kraftstoff", None)),
        ("Getriebe", getriebe),
        ("Antrieb", getattr(req, "antrieb", None)),
        ("Kilometerstand", _fmt_km(km) if isinstance(km, int) else None),
        ("Unfallfrei (Angabe)", getattr(req, "unfallfrei", None)),
        ("Vorbesitzer", getattr(req, "vorbesitzer", None)),
        ("Zustand außen", getattr(req, "zustand_aussen", None)),
        ("Zustand innen", getattr(req, "zustand_innen", None)),
        ("Bekannte Mängel", liste("maengel")),
        ("Technische Mängel", liste("technische_maengel")),
        ("Optische Mängel", liste("optische_maengel")),
        ("Vorschäden", getattr(req, "vorschaeden", None)),
        ("Tuning/Umbauten", getattr(req, "tuning", None)),
        ("Import", getattr(req, "import_status", None)),
        ("Ausstattung", liste("ausstattung")),
        ("Beschreibung/Zustand", getattr(req, "beschreibung", None)),
    ]
    return [(k, str(v).strip()) for k, v in felder
            if v is not None and str(v).strip() not in ("", "None")]


# Nutzertexte, in denen eine Preisforderung stehen kann.
_TEXTFELDER = ("freitext", "beschreibung", "variante", "karosserie", "tuning", "vorschaeden",
               "wartungsnachweise", "maengel", "technische_maengel", "optische_maengel", "ausstattung")
_PREIS_MUSTER = re.compile(
    r"""
    (?:€|\beur(?:o)?\b)\s*\d                                   # € 17.900 / EUR 17900
  | \d[\d.\s]*\s*(?:€|\beur(?:o)?\b|\bt€|\bk€)                  # 17.900 € / 17900 Euro
  | \b(?:vb|vhb|festpreis|verhandlungsbasis|preisvorstellung|kaufpreis|angebotspreis)\b
  | \bpreis\w*\s*[:=]?\s*(?:ca\.?\s*)?\d                       # Preis: 17900 / Preis 17.900
  | \b\d{1,3}(?:\.\d{3})+\s*,-                                  # 17.900,-
  | \b\d{4,6}\s*,-
  | \b(?:für|fuer|ab|nur|bei)\s+\d{1,3}(?:\.\d{3})+\b(?!\s*(?:km|ps|kw|ccm|cm|kg))
    """, re.IGNORECASE | re.VERBOSE)


def _texte(req: Any) -> list[str]:
    out: list[str] = []
    for name in _TEXTFELDER:
        w = getattr(req, name, None)
        if isinstance(w, str):
            out.append(w)
        elif isinstance(w, (list, tuple)):
            out.extend(str(x) for x in w)
    return out


def preisforderung_im_text(req: Any) -> bool:
    """Erkennbare Preisangabe/-forderung in einem Freitext des Nutzers."""
    return any(_PREIS_MUSTER.search(t) for t in _texte(req) if t)


def prompt_block(req: Any, *, preisforderung_sperrt: bool = True) -> str:
    """Block für den Berichtsaufruf; leer, wenn zu wenige Angaben vorliegen.

    `preisforderung_sperrt=True` (KaufCheck): eine Preisforderung im Nutzertext, die im
    Modellkontext bliebe, verhindert den Block. VerkaufsCheck übergibt False: dort
    bleiben Preisvorstellung, Untergrenze und Preise im Text für den Bericht im Prompt,
    sind aber ausdrücklich KEINE Zielwerte der Schätzung (Regel im Block)."""
    if not ausreichende_angaben(req) or (preisforderung_sperrt and preisforderung_im_text(req)):
        return ""
    zeilen = [f"- {k}: {v}" for k, v in angaben(req)]
    return "\n".join([
        "=== KI-PREISSCHÄTZUNG (optional, eigenes Feld) ===",
        "Gib im JSON zusätzlich das Feld ki_preisschaetzung aus: ein Objekt",
        '{"von_eur": <integer>, "bis_eur": <integer>} oder null.',
        "Grundlage sind AUSSCHLIESSLICH diese Angaben des Nutzers; nicht genannte",
        "Merkmale sind unbekannt und werden NICHT ergänzt oder angenommen:",
        *zeilen,
        "",
        "Regeln (verbindlich):",
        "- Schätze eine grobe Spanne üblicher Angebotspreise für ein solches Fahrzeug",
        "  in Deutschland, ohne Websuche und ohne erfundene Vergleichsinserate.",
        "- Schätze allein anhand von Fahrzeugdaten, Zustand und Mängeln. Ein im Text",
        "  genannter Angebotspreis, eine Preisvorstellung (Wunschpreis) oder eine private",
        "  Preisuntergrenze sind KEINE Zielwerte: sie dürfen die Schätzung weder",
        "  bestimmen noch verschieben und werden dafür ignoriert.",
        "- Setze ki_preisschaetzung = null, wenn die Angaben für eine sinnvolle",
        "  Schätzung nicht reichen oder sich widersprechen (z.B. Modell, Motor oder",
        "  Baujahr passen nicht zusammen).",
        "- Das ist KEIN Marktpreis und ersetzt keines der obigen Verbote: Nenne die",
        "  Zahlen ausschließlich in diesem Feld, NIE im Berichtstext und in keinem",
        "  anderen Preisfeld. Bewerte dadurch weder einen Preis als günstig oder",
        "  teuer noch die Kaufempfehlung oder die Verkaufsstrategie.",
    ])


def ohne_preiszeilen(text: str) -> str:
    """Entfernt Zeilen, die ein Preislabel tragen (nur im Schätzpfad angewendet)."""
    if not text:
        return text
    return "\n".join(z for z in text.split("\n")
                     if not z.strip().lower().startswith(_PREIS_LABELS))


def _ganzzahl(w: Any) -> int | None:
    if isinstance(w, bool):
        return None
    if isinstance(w, int):
        return w
    if isinstance(w, float) and w == w and w not in (float("inf"), float("-inf")) and w == int(w):
        return int(w)
    return None


def validiere_spanne(roh: Any) -> dict | None:
    """Serverseitige Prüfung beider Grenzen. Alles Unklare -> None."""
    if not isinstance(roh, dict):
        return None
    von, bis = _ganzzahl(roh.get("von_eur")), _ganzzahl(roh.get("bis_eur"))
    if von is None or bis is None:
        return None
    if von <= 0 or bis <= 0 or von >= bis:           # nicht positiv, vertauscht oder gleich
        return None
    von = int(round(von / _RUNDEN_AUF) * _RUNDEN_AUF)
    bis = int(round(bis / _RUNDEN_AUF) * _RUNDEN_AUF)
    if von < MIN_EUR or bis > MAX_EUR or von >= bis or bis > von * MAX_VERHAELTNIS:
        return None
    return {"von_eur": von, "bis_eur": bis, "label": LABEL, "quelle": QUELLE}


def schaetzung(roh: Any, req: Any, identitaet: dict | None) -> dict | None:
    """Endergebnis für die Antwort: nur bei ausreichenden Angaben, eindeutiger
    Zuordnung und gültiger Spanne. Darf den Check nie scheitern lassen."""
    try:
        if not ausreichende_angaben(req) or not identitaet_eindeutig(identitaet):
            return None
        return validiere_spanne(roh)
    except Exception:
        log.warning("KI-Preisschätzung verworfen (Prüffehler)", exc_info=True)
        return None
