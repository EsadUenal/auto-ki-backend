"""
Belege je Motorcode und die EINE Regel, nach der Codes zu Kandidaten werden (KCR-02).

WARUM
-----
`motorvariante` trägt je Zeile EINE Leistung und eine flache Codeliste. Ohne Prüfung
galt diese Leistung für jeden Code der Liste: beim Passat B6 2.0 TDI (140 PS) auch
für BMA (136 PS), BVE (122 PS) und BWV (120 PS), beim Tiguan I für CBAA (136 PS).

DIE REGEL (`bewerte`), je Code der Liste
----------------------------------------
    belegt     ein Beleg nennt den Code für GENAU DIESE Baureihe mit der Leistung
               der Variante
    widerlegt  Belege für diese Baureihe nennen den Code, aber nur mit anderer
               Leistung
    offen      kein Beleg für diese Baureihe (auch ohne Variantenleistung)

Fehlt ein Code in einem Katalog, ist das kein Widerspruch: er bleibt offen. Ein
Beleg für eine andere Baureihe zählt nicht.

BELEGE PFLEGEN
--------------
Nur selbst gelesene Fundstellen. Hat ein Code in einer Baureihe mehrere Leistungen,
müssen ALLE eingetragen werden, sonst würde eine echte Ausführung "widerlegt".
Eine Baureihe ohne Eintrag ist kein Fehler: ihre Codes sind schlicht offen. Der
Bestand wird bewusst nicht flächendeckend nachgepflegt.
"""
from __future__ import annotations

from dataclasses import dataclass

_PS_JE_KW = 1.35962
_PS_TOLERANZ = 2          # wie der Leistungsvergleich in app/vehicle_identity.py


@dataclass(frozen=True)
class Beleg:
    baureihe_id: str
    codes: tuple[str, ...]
    kw: int
    quelle: str


# Europäische Teilekataloge (keine Herstellerangabe für den deutschen Markt).
_PASSAT_B6 = ("Lynxauto Water Pump 2018 S. 141 (PASSAT 3C2/3C5); "
              "Magneti Marelli Water Pumps S. 522")
_TIGUAN_I = ("Lynxauto Water Pump 2018 S. 144 (TIGUAN 5N); "
             "Magneti Marelli Water Pumps S. 334 (Tiguan I)")

BELEGE: tuple[Beleg, ...] = (
    Beleg("volkswagen-passat-b6", ("BKP", "BMP", "CBAB"), 103, _PASSAT_B6),
    Beleg("volkswagen-passat-b6", ("BMR", "CBBB"), 125, _PASSAT_B6),
    Beleg("volkswagen-passat-b6", ("BMA",), 100, _PASSAT_B6),
    Beleg("volkswagen-passat-b6", ("BVE",), 90, _PASSAT_B6),
    Beleg("volkswagen-passat-b6", ("BWV",), 88, _PASSAT_B6),
    Beleg("volkswagen-tiguan-i", ("CBAB", "CFFB"), 103, _TIGUAN_I),
    Beleg("volkswagen-tiguan-i", ("CBAA",), 100, _TIGUAN_I),
)


@dataclass(frozen=True)
class Bewertung:
    belegt: tuple[str, ...]
    offen: tuple[str, ...]
    widerlegt: tuple[str, ...]


def bewerte(baureihe_id: str | None, codes: list[str], leistung_ps) -> Bewertung:
    belegt: list[str] = []
    offen: list[str] = []
    widerlegt: list[str] = []
    try:
        ps = int(leistung_ps)
    except (TypeError, ValueError):
        ps = None
    for code in codes:
        gesucht = code.strip().upper()
        kws = [b.kw for b in BELEGE if b.baureihe_id == baureihe_id and gesucht in b.codes]
        if not kws or not ps:
            offen.append(code)
        elif any(abs(round(kw * _PS_JE_KW) - ps) <= _PS_TOLERANZ for kw in kws):
            belegt.append(code)
        else:
            widerlegt.append(code)
    return Bewertung(tuple(belegt), tuple(offen), tuple(widerlegt))


# ── Weitergabe: JEDE Stelle, die Codes einer Variantenzeile ausgibt ─────────────

def der_zeile(motor: dict | None, baureihe_id: str | None = None) -> Bewertung:
    """Bewertung der Codeliste einer `motorvariante`-Zeile."""
    from app.vehicle_identity import motorcodes
    m = motor or {}
    return bewerte(m.get("baureihe_id") or baureihe_id, motorcodes(m.get("motorcode")),
                   m.get("leistung_ps"))


def kandidaten(motor: dict | None, baureihe_id: str | None = None) -> list[str]:
    """Nicht widerlegte Codes (belegt und offen), in der Reihenfolge des Datensatzes."""
    from app.vehicle_identity import motorcodes
    weg = der_zeile(motor, baureihe_id).widerlegt
    return [c for c in motorcodes((motor or {}).get("motorcode")) if c not in weg]


def text(b: Bewertung) -> str:
    """Kandidaten für Modellkontexte: Belegstatus getrennt, Widerlegtes fehlt."""
    teile = []
    if b.belegt:
        teile.append("belegt für diese Variante: " + ", ".join(b.belegt))
    if b.offen:
        teile.append("offen, Zuordnung nicht belegt: " + ", ".join(b.offen))
    if not teile:
        return "Motorcode-Kandidaten: keine hinterlegt"
    return ("Motorcode-Kandidaten (nicht der bestätigte Motor eines konkreten Fahrzeugs): "
            + "; ".join(teile))
