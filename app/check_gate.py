"""
Check-Gate — Consumer Pricing V1 (getrennte Berechtigungen je Check-Art)

FastAPI-Dependency: stellt sicher, dass der eingeloggte Nutzer eine passende
Berechtigung besitzt, bevor ein Kauf- oder Verkaufs-Check ausgeführt wird.

WARUM TYPGEBUNDEN
-----------------
Bis Consumer Pricing V1 gab es EIN generisches Kontingent (`checks_verbleibend`)
für beide Check-Arten. Mit zwei getrennt bepreisten Produkten (KaufCheck 5,99 €,
VerkaufsCheck 8,99 €) wäre das falsch: ein gekaufter KaufCheck hätte einen
VerkaufsCheck mit freigeschaltet — der Kunde hätte das günstigere Produkt zum
teureren Preis oder umgekehrt bekommen. Neu gekaufte Checks landen deshalb in
eigenen Spalten (`kaufchecks_verbleibend`, `verkaufschecks_verbleibend`), die
sich gegenseitig NICHT freischalten.

VERBRAUCHSREIHENFOLGE (bewusst in dieser Reihenfolge)
-----------------------------------------------------
  1. MAX-Abo            → unbegrenzt, kein Dekrement
  2. typgebundenes Kontingent der angefragten Check-Art
  3. generisches Legacy-Kontingent `checks_verbleibend`

Schritt 3 ist der Bestandsschutz: Registrierungs-Gratischeck, Abo-Kontingente
(light/pro) und frühere Einzelkäufe liegen alle im generischen Topf. Diese
Ansprüche bleiben für BEIDE Check-Arten gültig — genau wie vor V1. Sie werden
weder gelöscht noch stillschweigend in eines der neuen Produkte umgewandelt.
Neu ist ausschließlich, dass ab jetzt gekaufte Checks typgebunden sind.

Jede Entnahme ist ein atomares `UPDATE ... WHERE <spalte> > 0` — zwei parallele
Requests auf dasselbe letzte Kontingent können nicht beide durchkommen, weil
genau eines der beiden UPDATEs rowcount 0 liefert.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import HTTPException

from app import plus
from app.database import get_conn

log = logging.getLogger(__name__)

# Check-Art -> Spalte mit dem GEKAUFTEN typgebundenen Kontingent (verfaellt nie).
_SPALTE = {
    "kauf":    "kaufchecks_verbleibend",
    "verkauf": "verkaufschecks_verbleibend",
}

# Check-Art -> Spalte mit dem MONATLICHEN Plus-Kontingent (verfaellt zum
# Periodenende, siehe app/plus.py).
_PLUS_SPALTE = {
    "kauf":    "plus_kaufchecks_verbleibend",
    "verkauf": "plus_verkaufschecks_verbleibend",
}

# Generisches Legacy-Kontingent (Registrierung, Abo, Alt-Einzelkäufe).
_LEGACY_SPALTE = "checks_verbleibend"

# Quelle "unbegrenzt": MAX-Abo, es wurde nichts abgezogen.
QUELLE_UNBEGRENZT = "unbegrenzt"


@dataclass
class CheckZugriff:
    """Ergebnis eines erfolgreichen Gate-Durchlaufs.

    `quelle` hält fest, WORAUS das Kontingent entnommen wurde. Nur damit kann
    eine spätere Rückerstattung exakt denselben Topf wieder auffüllen — ein
    fehlgeschlagener VerkaufsCheck darf keinen KaufCheck-Anspruch erzeugen.
    """
    user_id: int
    typ: str      # "kauf" | "verkauf"
    quelle: str   # Spaltenname oder QUELLE_UNBEGRENZT
    # Security Block 2 (P1-6): Eine Entnahme wird hoechstens EINMAL erstattet.
    # Mehrere Fehlerpfade (Provider-Ausfall + uebergreifendes except) duerfen
    # zusammen kein zweites Kontingent erzeugen.
    erstattet: bool = False
    # HIST-2A: Kennung des Laufs, der IN DERSELBEN Transaktion wie die Entnahme
    # angelegt wurde (siehe app/check_lauf.py). None bei Aufrufern ohne Lauf.
    lauf_id: str | None = None


def _nachricht(typ: str) -> str:
    return (
        "Für diesen KaufCheck ist keine Berechtigung vorhanden."
        if typ == "kauf"
        else "Für diesen VerkaufsCheck ist keine Berechtigung vorhanden."
    )


def _lauf_anlegen(conn, lauf: dict, user_id: int, typ: str, quelle: str) -> None:
    """HIST-2A: Lauf im Zustand `laufend` anlegen — im SELBEN Commit wie die Entnahme.

    Damit gilt: kein bezahlter Lauf ohne wiederfindbare Kennung, keine Kennung
    ohne Entnahme. Ein Konflikt auf `lauf_id` (Primaerschluessel) wirft und rollt
    die Entnahme mit zurueck.
    """
    conn.execute(
        "INSERT INTO check_lauf (lauf_id, user_id, typ, status, quelle, formular) "
        "VALUES (?,?,?,?,?,?)",
        (lauf["lauf_id"], user_id, typ, "laufend", quelle, lauf.get("formular")),
    )


def _kandidaten(typ: str, plus_aktiv: bool) -> list[str]:
    """Reihenfolge der Toepfe, aus denen ein Check entnommen wird (Consumer Pricing V1).

    EINE Regelkette fuer Abbuchung (`_entnehme`) UND die lesende Vorabpruefung
    (`naechste_quelle`): Plus-Monatskontingent (nur bei laufendem Zeitraum) vor
    gekauftem Guthaben vor generischem Altguthaben.
    """
    kandidaten = [_SPALTE[typ], _LEGACY_SPALTE]
    if plus_aktiv:
        kandidaten.insert(0, _PLUS_SPALTE[typ])
    return kandidaten


def naechste_quelle(user_id: int, typ: str) -> str | None:
    """LESEND: Topf, aus dem `_entnehme` jetzt entnehmen wuerde (None = keine Berechtigung).

    Bucht nichts ab und legt keinen Lauf an. Der Stand kann sich bis zur Abbuchung
    aendern; massgeblich bleibt allein das atomare UPDATE in `_entnehme`.
    """
    spalten = [_SPALTE[typ], _PLUS_SPALTE[typ], _LEGACY_SPALTE]
    with get_conn() as conn:
        user = conn.execute(
            f"SELECT abo_typ, plus_period_end, {', '.join(spalten)} FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
    if not user:
        return None
    if user["abo_typ"] == "max":
        return QUELLE_UNBEGRENZT
    for kandidat in _kandidaten(typ, plus.ist_aktiv(user)):
        if (user[kandidat] or 0) > 0:
            return kandidat
    return None


def hat_bevorzugte_berechtigung(user_id: int, typ: str) -> bool:
    """LESEND: nutzt dieser Check einen belegt bezahlten Anspruch (Vorrang im Provider-Pool)?

    Qualifiziert: MAX-Abo, Plus-Monatskontingent (laufender bezahlter Zeitraum) und
    gekauftes typgebundenes Guthaben. NICHT qualifiziert: generisches Altguthaben —
    es ist weiter nutzbar, seine bezahlte Herkunft ist aber nicht belegt (dieselbe
    Spalte wird von Abo, Einzelkauf und frueher Registrierung beschrieben).
    """
    quelle = naechste_quelle(user_id, typ)
    return quelle is not None and quelle != _LEGACY_SPALTE


def _entnehme(user_id: int, typ: str, lauf: dict | None = None) -> CheckZugriff:
    """Prüft und entnimmt EIN Kontingent. Wirft 401/402, wenn nichts verfügbar.

    Mit `lauf` (HIST-2A) wird der Lauf atomar mit der Entnahme angelegt.
    """
    with get_conn() as conn:
        user = conn.execute(
            "SELECT abo_typ, plus_period_end FROM users WHERE id=?", (user_id,)
        ).fetchone()

    plus_aktiv = plus.ist_aktiv(user)

    if not user:
        raise HTTPException(
            status_code=401,
            detail={"fehler": {"code": "unauthorized", "nachricht": "Nutzer nicht gefunden."}},
        )

    if user["abo_typ"] == "max":
        if lauf:
            with get_conn() as conn:
                _lauf_anlegen(conn, lauf, user_id, typ, QUELLE_UNBEGRENZT)
                conn.commit()
        return CheckZugriff(user_id=user_id, typ=typ, quelle=QUELLE_UNBEGRENZT,
                            lauf_id=lauf["lauf_id"] if lauf else None)

    # Reihenfolge (Consumer Pricing V1 FINAL):
    #   1. MAX-Abo (oben)          — Legacy, unbegrenzt
    #   2. Plus-Monatskontingent   — verfaellt ohnehin zum Periodenende
    #   3. gekauftes Guthaben      — verfaellt nie
    #   4. generischer Legacy-Topf — Bestandsschutz
    #
    # Plus VOR Gekauftem ist die entscheidende Regel: Wuerde zuerst das gekaufte
    # Guthaben abgebucht, verloere der Nutzer dauerhaftes Eigentum, waehrend die
    # bezahlte Monatsleistung ungenutzt verfaellt. Umgekehrt geht nichts
    # verloren, was er nicht ohnehin verloren haette.
    kandidaten = _kandidaten(typ, plus_aktiv)

    for kandidat in kandidaten:
        with get_conn() as conn:
            result = conn.execute(
                f"UPDATE users SET {kandidat} = {kandidat} - 1 "
                f"WHERE id = ? AND {kandidat} > 0",
                (user_id,),
            )
            if result.rowcount == 1 and lauf:
                _lauf_anlegen(conn, lauf, user_id, typ, kandidat)
            conn.commit()
        if result.rowcount == 1:
            return CheckZugriff(user_id=user_id, typ=typ, quelle=kandidat,
                                lauf_id=lauf["lauf_id"] if lauf else None)

    raise HTTPException(
        status_code=402,
        detail={
            "fehler": {
                "code": "payment_required",
                "produkt": "kaufcheck" if typ == "kauf" else "verkaufscheck",
                "nachricht": _nachricht(typ),
            }
        },
    )


def entnehme_kaufcheck(user_id: int, lauf: dict | None = None) -> CheckZugriff:
    """Entnimmt genau eine KaufCheck-Berechtigung. Wirft 402, wenn keine da ist.

    BEWUSST KEINE FastAPI-Dependency mehr (Security Block 2, P1-6): Dependencies
    laufen, bevor FastAPI den Request-Body validiert und bevor der Router den
    API-Key prueft. Ein 422 wegen eines zu langen Freitextfeldes hat dadurch ein
    bezahltes Kontingent vernichtet. Der Router ruft das hier erst auf, wenn
    Body, Auth, API-Key und Rate-Limit durch sind.
    """
    return _entnehme(user_id, "kauf", lauf)


def entnehme_verkaufscheck(user_id: int, lauf: dict | None = None) -> CheckZugriff:
    """Entnimmt genau eine VerkaufsCheck-Berechtigung (siehe entnehme_kaufcheck)."""
    return _entnehme(user_id, "verkauf", lauf)


def erstattbare_quellen() -> tuple[str, ...]:
    """Alle Spalten, in die eine Erstattung zurueckbuchen darf (HIST-2A nutzt sie)."""
    return (*_SPALTE.values(), *_PLUS_SPALTE.values(), _LEGACY_SPALTE)


def refund_check_credit(zugriff: CheckZugriff) -> None:
    """
    Gibt EIN entnommenes Kontingent in exakt den Topf zurück, aus dem es kam.

    Aufrufer sind die Check-Router, wenn der Nutzer trotz gültiger Berechtigung
    keine verwertbare Analyse erhalten hat (Gemini-Totalausfall, unzureichende
    Recherche). Der Anspruch darf dabei nicht verfallen — bezahlt ist bezahlt.

    MAX-Abo (`QUELLE_UNBEGRENZT`) hatte nie ein Dekrement; hier bewusst NICHT
    erhöhen, sonst würde ein unbegrenztes Kontingent in ein gezähltes mutieren.

    Best-effort: ein Fehler hier darf die eigentliche Fehlerantwort an den
    Nutzer nicht verhindern, nur geloggt werden.
    """
    if zugriff.quelle == QUELLE_UNBEGRENZT:
        return
    if zugriff.erstattet:
        # Schon erstattet — ein zweiter Aufruf (z.B. spezifischer Fehlerpfad UND
        # uebergreifendes except) darf kein zusaetzliches Kontingent schaffen.
        log.debug("Rueckerstattung uebersprungen: bereits erstattet (user_id=%s)", zugriff.user_id)
        return
    if zugriff.quelle not in (*_SPALTE.values(), *_PLUS_SPALTE.values(), _LEGACY_SPALTE):
        log.error("Unbekannte Kontingent-Quelle %r — keine Rückerstattung", zugriff.quelle)
        return
    try:
        with get_conn() as conn:
            conn.execute(
                f"UPDATE users SET {zugriff.quelle} = {zugriff.quelle} + 1 WHERE id=?",
                (zugriff.user_id,),
            )
            conn.commit()
        zugriff.erstattet = True
    except Exception:
        log.exception(
            "Rückerstattung (%s) für user_id=%s fehlgeschlagen",
            zugriff.quelle, zugriff.user_id,
        )


def gutschrift_in_transaktion(conn, user_id: int, produkt: str, anzahl: int = 1) -> None:
    """Wie `gutschrift()`, aber INNERHALB einer bereits offenen Transaktion.

    Gebraucht, sobald mehrere Gutschriften nur GEMEINSAM gelten duerfen. Die
    Closed-Beta-Einladung vergibt 1 KaufCheck UND 1 VerkaufsCheck: waeren das
    zwei eigene Transaktionen (wie bei `gutschrift()`), koennte die zweite
    scheitern, waehrend die erste steht und die Einladung bereits verbraucht
    ist — der Tester haette dann ein halbes Paket und keinen Weg zurueck.

    Es wird hier bewusst NICHT committet: das entscheidet der Aufrufer, der die
    Transaktion geoeffnet hat (`app/database.py::get_conn` committet am Ende des
    `with`-Blocks bzw. rollt bei einer Ausnahme alles zurueck).

    `produkt` ist der serverseitig bestimmte Produktschluessel — niemals ein vom
    Client gesendeter Wert. Unbekannte Produkte werden NICHT gutgeschrieben.
    """
    typ = {"kaufcheck": "kauf", "verkaufscheck": "verkauf"}.get(produkt)
    if typ is None:
        raise ValueError(f"Unbekanntes Check-Produkt: {produkt!r}")
    spalte = _SPALTE[typ]
    conn.execute(
        f"UPDATE users SET {spalte} = {spalte} + ? WHERE id=?",
        (anzahl, user_id),
    )


def gutschrift(user_id: int, produkt: str, anzahl: int = 1) -> None:
    """Schreibt eine gekaufte Check-Berechtigung gut (Aufrufer: Stripe-Webhook).

    `produkt` ist der serverseitig bestimmte Produktschlüssel — niemals ein vom
    Client gesendeter Wert. Unbekannte Produkte werden NICHT gutgeschrieben.
    """
    with get_conn() as conn:
        gutschrift_in_transaktion(conn, user_id, produkt, anzahl)
        conn.commit()


def kontingente(user_id: int) -> dict:
    """Liest alle Kontingente eines Nutzers (für /payments/status, /auth/me, Settings).

    Gekauftes und monatliches Guthaben werden bewusst GETRENNT ausgewiesen —
    die Oberfläche soll zeigen können, was zum Monatsende verfällt und was
    dauerhaft bleibt.
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT abo_typ, checks_verbleibend, kaufchecks_verbleibend, "
            "verkaufschecks_verbleibend, plus_kaufchecks_verbleibend, "
            "plus_verkaufschecks_verbleibend, plus_period_end FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
    if not row:
        return {}
    aktiv = plus.ist_aktiv(row)
    return {
        "unbegrenzt": row["abo_typ"] == "max",
        "plus_aktiv": aktiv,
        # dauerhaft gekauft — verfällt nie
        "kaufchecks_verbleibend": row["kaufchecks_verbleibend"],
        "verkaufschecks_verbleibend": row["verkaufschecks_verbleibend"],
        # monatlich aus Plus — verfällt zum Periodenende
        "plus_kaufchecks_verbleibend": row["plus_kaufchecks_verbleibend"] if aktiv else 0,
        "plus_verkaufschecks_verbleibend": row["plus_verkaufschecks_verbleibend"] if aktiv else 0,
        # generisches Altguthaben
        "checks_verbleibend": row["checks_verbleibend"],
    }
