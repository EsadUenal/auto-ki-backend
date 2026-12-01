"""
Bezahlte Check-Laeufe: Herkunftsnachweis (Security Block 2, P1-4) und
verlaessliche Speicherung (HIST-2A).

HERKUNFT (P1-4, unveraendert im Kern)
-------------------------------------
`POST /checks` allein belegt nicht, dass je ein bezahlter Check gelaufen ist. Ein
Check gilt deshalb nur dann als echt, wenn er an einem serverseitig angelegten
Lauf haengt (`checks.lauf_id`). Ein Lauf traegt hoechstens EINEN Check — seit
HIST-2A zusaetzlich DB-seitig per Unique-Index auf `checks.lauf_id` gesichert.

ZUSTAENDE (HIST-2A)
-------------------
    laufend        Kontingent entnommen, Analyse laeuft oder Ausgang unbekannt.
                   Angelegt IM SELBEN Commit wie die Entnahme (app/check_gate.py).
    ergebnis       Analyse fertig, Ergebnis am Lauf gespeichert, Check noch nicht
                   angelegt (alter Client ohne Formular, oder Ausweichpfad nach
                   einem gescheiterten Abschluss-Commit).
    abgeschlossen  Check existiert (bzw. Altlauf, dessen Nachweis eingeloest ist).
    erstattet      Lauf ohne verwertbares Ergebnis beendet; Kontingent genau
                   einmal zurueckgegeben (bei MAX: nichts zu erstatten).
    geloescht      Der Nutzer hat den zugehoerigen Check bewusst geloescht. Endzustand:
                   weder Speichern noch Abgleich stellen ihn wieder her, keine Erstattung.
    legacy_offen   Altbestand vor HIST-2A: ausgestellt, nie eingeloest.

Uebergaenge erfolgen NUR per `UPDATE ... WHERE status = <erwartet>`. Damit
schliessen sich Erstattung und spaeter Abschluss gegenseitig aus, und keine
Erstattung kann zweimal greifen.

ABGLEICH
--------
`abgleich()` (bei GET /checks, beim Statusabruf und beim Start):
  * `laufend` aelter als LAUF_ABBRUCH_MINUTEN -> erstattet (Grund "unterbrochen").
    Bewusst NICHT nach Browser-Timeout, sondern nur nach Alter: ein noch
    laufender Request schliesst vorher ab.
  * `ergebnis` mit Formular -> Check wird angelegt (Wiederherstellung, keine
    neue Analyse).
"""
from __future__ import annotations

import json
import logging
import sqlite3
import uuid

from fastapi import HTTPException

from app.config import CARAPI_PERSISTENZ_ERLAUBT, LAUF_ABBRUCH_MINUTEN
from app.database import UX_CHECKS_LAUF, get_conn

log = logging.getLogger(__name__)

TYPEN = ("kauf", "verkauf")

LAUFEND = "laufend"
ERGEBNIS = "ergebnis"
ABGESCHLOSSEN = "abgeschlossen"
ERSTATTET = "erstattet"
LEGACY_OFFEN = "legacy_offen"
GELOESCHT = "geloescht"

GESPEICHERT = "gespeichert"      # Check existiert, check_id in der Antwort
AUSSTEHEND = "ausstehend"        # Ergebnis am Lauf gesichert, Check per POST /checks anlegbar
FEHLGESCHLAGEN = "fehlgeschlagen"  # weder Check noch Ergebnis gesichert


def markiere_geloescht(conn, check_id: int) -> None:
    """Nutzerloeschung: den Lauf des Checks als `geloescht` markieren. Kein Commit.

    Wird vom Loesch-Endpunkt in DERSELBEN Transaktion wie das DELETE aufgerufen.
    Nur ein abgeschlossener Lauf wechselt den Zustand; es wird nichts erstattet und
    nichts geloescht (kein serverseitiger Loesch-Automatismus).
    """
    conn.execute(
        "UPDATE check_lauf SET status=?, grund='nutzer_geloescht', beendet_at=COALESCE(beendet_at, CURRENT_TIMESTAMP) "
        "WHERE status=? AND lauf_id=(SELECT lauf_id FROM checks WHERE id=?)",
        (GELOESCHT, ABGESCHLOSSEN, check_id),
    )


def neue_lauf_id() -> str:
    return uuid.uuid4().hex


def _fehler(status_code: int, code: str, nachricht: str, **extra) -> HTTPException:
    return HTTPException(status_code=status_code,
                         detail={"fehler": {"code": code, "nachricht": nachricht, **extra}})


def persistenz_gesichert() -> bool:
    """True nur, wenn der Unique-Index auf `checks.lauf_id` existiert.

    Ohne ihn waere die Zusage "ein Lauf -> ein Check" nicht DB-seitig gedeckt;
    dann bleibt der neue Speicherpfad gesperrt (siehe database._migriere_lauf_persistenz).
    """
    try:
        with get_conn() as conn:
            return conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (UX_CHECKS_LAUF,)
            ).fetchone() is not None
    except Exception:
        log.exception("HIST-2A: Pruefung des Unique-Index fehlgeschlagen")
        return False


def gesperrt_fehler() -> HTTPException:
    return _fehler(503, "speicherung_gesperrt",
                   "Checks können gerade nicht sicher gespeichert werden. Es wurde nichts berechnet.")


def titel_aus_formular(formular: dict | None, typ: str) -> str:
    teile = []
    if isinstance(formular, dict):
        teile = [str(formular.get(k)).strip() for k in ("marke", "modell", "baujahr")
                 if formular.get(k) not in (None, "")]
    titel = " ".join(t for t in teile if t)
    return (titel or ("KaufCheck" if typ == "kauf" else "VerkaufsCheck"))[:200]


def speicherbares_ergebnis(typ: str, ergebnis: dict) -> dict:
    """Bestehende Regel: nicht speicherbare Providerwerte vor dem Schreiben entfernen."""
    if typ == "verkauf" and not CARAPI_PERSISTENZ_ERLAUBT:
        from app.verkaufsplan import entferne_provider_werte
        return entferne_provider_werte(ergebnis)
    return ergebnis


def _insert_check(conn, user_id: int, typ: str, titel: str, eingabe_json: str,
                  ergebnis_json: str, lauf_id: str) -> int:
    """Einzige Schreibstelle fuer Checks mit Lauf (Testpunkt fuer Fehlerinjektion)."""
    cur = conn.execute(
        "INSERT INTO checks (user_id, typ, titel, eingabe, ergebnis, lauf_id) VALUES (?,?,?,?,?,?)",
        (user_id, typ, titel, eingabe_json, ergebnis_json, lauf_id),
    )
    return int(cur.lastrowid)


# ── Vor dem Lauf ─────────────────────────────────────────────────────────────

def pruefe_vor_lauf(user_id: int, lauf_id: str) -> None:
    """Eine bereits benutzte Kennung startet keinen zweiten bezahlten Lauf."""
    with get_conn() as conn:
        row = conn.execute("SELECT user_id, status FROM check_lauf WHERE lauf_id=?",
                           (lauf_id,)).fetchone()
    if row is None:
        return
    if row["user_id"] == user_id:
        raise _fehler(409, "lauf_existiert",
                      "Dieser Check wurde bereits gestartet. Sein Ergebnis findest du über den Status bzw. im Verlauf.",
                      status=row["status"])
    raise _fehler(409, "lauf_existiert", "Diese Laufkennung ist nicht verfügbar.")


# ── Erstattung ───────────────────────────────────────────────────────────────

def _erstatte_in_tx(conn, lauf_id: str, grund: str) -> bool:
    """Ein Lauf `laufend` -> `erstattet`, Kontingent genau einmal zurueck. Kein Commit."""
    from app.check_gate import QUELLE_UNBEGRENZT, erstattbare_quellen
    row = conn.execute("SELECT user_id, quelle FROM check_lauf WHERE lauf_id=?", (lauf_id,)).fetchone()
    if row is None:
        return False
    cur = conn.execute(
        "UPDATE check_lauf SET status=?, grund=?, beendet_at=CURRENT_TIMESTAMP "
        "WHERE lauf_id=? AND status=?",
        (ERSTATTET, grund, lauf_id, LAUFEND),
    )
    if cur.rowcount != 1:
        return False
    quelle = row["quelle"]
    if quelle and quelle != QUELLE_UNBEGRENZT:
        if quelle not in erstattbare_quellen():
            raise RuntimeError(f"unbekannte Kontingent-Quelle {quelle!r}")
        conn.execute(f"UPDATE users SET {quelle} = {quelle} + 1 WHERE id=?", (row["user_id"],))
    return True


def erstatte(zugriff, grund: str) -> None:
    """Router-Fehlerpfade: Lauf beenden und GENAU EINMAL erstatten.

    Ohne Lauf (Alt-Aufrufer) gilt die bisherige Erstattung (check_gate).
    """
    from app.check_gate import refund_check_credit
    if not getattr(zugriff, "lauf_id", None):
        refund_check_credit(zugriff)
        return
    if zugriff.erstattet:
        return
    try:
        with get_conn() as conn:
            _erstatte_in_tx(conn, zugriff.lauf_id, grund)
            conn.commit()
        zugriff.erstattet = True
    except Exception:
        # Der Lauf bleibt `laufend`; der Abgleich erstattet ihn spaeter genau einmal.
        log.exception("HIST-2A: Erstattung fuer Lauf %s fehlgeschlagen", zugriff.lauf_id)


# ── Abschluss nach erfolgreicher Analyse ─────────────────────────────────────

def schliesse_ab(zugriff, typ: str, ergebnis: dict) -> tuple[int | None, str]:
    """Ergebnis sichern und Lauf abschliessen. Liefert (check_id, speicher_status).

    Mit Formular (neuer Client): Lauf -> abgeschlossen UND Check anlegen in EINEM
    Commit. Ohne Formular (alter Client): Ergebnis am Lauf sichern (-> ergebnis),
    der Client legt den Check wie bisher per POST /checks an.
    Scheitert der Haupt-Commit, wird das Ergebnis in einem zweiten, kleineren
    Commit am Lauf gesichert; die Kennung bleibt in jedem Fall erhalten.
    """
    lauf_id = zugriff.lauf_id
    ergebnis_json = json.dumps(speicherbares_ergebnis(typ, ergebnis), ensure_ascii=False)
    try:
        with get_conn() as conn:
            row = conn.execute("SELECT formular FROM check_lauf WHERE lauf_id=? AND user_id=?",
                               (lauf_id, zugriff.user_id)).fetchone()
            formular_json = row["formular"] if row else None
            if formular_json is not None:
                cur = conn.execute(
                    "UPDATE check_lauf SET status=?, ergebnis=?, grund='erfolg', "
                    "eingeloest_at=CURRENT_TIMESTAMP, beendet_at=CURRENT_TIMESTAMP "
                    "WHERE lauf_id=? AND user_id=? AND status=?",
                    (ABGESCHLOSSEN, ergebnis_json, lauf_id, zugriff.user_id, LAUFEND),
                )
                if cur.rowcount != 1:
                    conn.rollback()
                    log.error("HIST-2A: Lauf %s war beim Abschluss nicht mehr `laufend`", lauf_id)
                    return None, FEHLGESCHLAGEN
                formular = json.loads(formular_json)
                check_id = _insert_check(conn, zugriff.user_id, typ, titel_aus_formular(formular, typ),
                                         formular_json, ergebnis_json, lauf_id)
                conn.commit()
                return check_id, GESPEICHERT
            cur = conn.execute(
                "UPDATE check_lauf SET status=?, ergebnis=? WHERE lauf_id=? AND user_id=? AND status=?",
                (ERGEBNIS, ergebnis_json, lauf_id, zugriff.user_id, LAUFEND),
            )
            if cur.rowcount != 1:
                conn.rollback()
                log.error("HIST-2A: Lauf %s war beim Sichern nicht mehr `laufend`", lauf_id)
                return None, FEHLGESCHLAGEN
            conn.commit()
            return None, AUSSTEHEND
    except Exception:
        log.exception("HIST-2A: Abschluss-Commit fuer Lauf %s fehlgeschlagen", lauf_id)
    # Ausweichpfad: nur das Ergebnis am Lauf sichern (ohne Check).
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "UPDATE check_lauf SET status=?, ergebnis=? WHERE lauf_id=? AND user_id=? AND status=?",
                (ERGEBNIS, ergebnis_json, lauf_id, zugriff.user_id, LAUFEND),
            )
            conn.commit()
            if cur.rowcount == 1:
                return None, AUSSTEHEND
    except Exception:
        log.exception("HIST-2A: auch das Sichern des Ergebnisses am Lauf %s scheiterte", lauf_id)
    return None, FEHLGESCHLAGEN


# ── POST /checks mit Laufkennung ─────────────────────────────────────────────

def _check_zu_lauf(conn, lauf_id: str):
    return conn.execute(
        "SELECT id, user_id, typ, titel, eingabe, ergebnis, created_at, lauf_id FROM checks WHERE lauf_id=?",
        (lauf_id,),
    ).fetchone()


def speichere_aus_lauf(user_id: int, typ: str, lauf_id: str, titel: str,
                       eingabe: dict, ergebnis_client: dict) -> tuple[dict, bool]:
    """Idempotentes Speichern zu einem Lauf. Liefert (check_row, neu_angelegt).

    * gleicher Lauf + Konto -> vorhandener Check, unveraendert;
    * Ergebnis liegt am Lauf -> Check aus dem SERVERSEITIGEN Ergebnis (Client-
      Inhalt wird dafuer nicht verwendet);
    * Altlauf (legacy_offen) -> bisheriger Vertrag: Client-Inhalt, einmalig;
    * unbekannt/fremd -> 404, falscher Typ -> 409, laufend/erstattet -> 409.
    """
    for _versuch in range(2):
        with get_conn() as conn:
            lauf = conn.execute("SELECT * FROM check_lauf WHERE lauf_id=?", (lauf_id,)).fetchone()
            if lauf is None or lauf["user_id"] != user_id:
                raise _fehler(404, "lauf_unbekannt", "Zu dieser Laufkennung gibt es keinen eigenen Check-Lauf.")
            if lauf["typ"] != typ:
                raise _fehler(409, "lauf_typ_falsch", "Die Laufkennung gehört zu einer anderen Check-Art.")
            vorhanden = _check_zu_lauf(conn, lauf_id)
            if vorhanden is not None:
                if vorhanden["user_id"] != user_id:   # kann bei konsistenter DB nicht vorkommen
                    raise _fehler(404, "lauf_unbekannt", "Zu dieser Laufkennung gibt es keinen eigenen Check-Lauf.")
                return dict(vorhanden), False
            status = lauf["status"]
            if status == LAUFEND:
                raise _fehler(409, "lauf_laeuft",
                              "Der Check ist noch nicht abgeschlossen. Bitte prüfe den Status später erneut.")
            if status == ERSTATTET:
                raise _fehler(409, "lauf_erstattet",
                              "Dieser Lauf wurde ohne gespeichertes Ergebnis beendet und erstattet.")
            if status == ERGEBNIS:
                ergebnis_json = lauf["ergebnis"]
                if lauf["formular"] is not None:
                    eingabe_json = lauf["formular"]
                    titel_neu = titel_aus_formular(json.loads(lauf["formular"]), typ)
                else:
                    eingabe_json = json.dumps(eingabe, ensure_ascii=False)
                    titel_neu = titel
            elif status == GELOESCHT:
                raise _fehler(409, "lauf_geloescht",
                              "Dieser Check wurde von dir gelöscht und wird nicht wiederhergestellt.")
            elif status == ABGESCHLOSSEN:
                # Abgeschlossen, aber kein Check mehr vorhanden: er wurde (auch vor der
                # Migration) geloescht. Ein Lauf wird nie ein zweites Mal befuellt.
                raise _fehler(409, "lauf_abgeschlossen",
                              "Dieser Lauf ist abgeschlossen; der zugehörige Check existiert nicht mehr.")
            elif status == LEGACY_OFFEN:
                # Altvertrag: Nachweis wurde vor HIST-2A ausgestellt; das Ergebnis
                # liegt nur beim Client. Hoechstens ein Check pro Lauf (Unique-Index).
                ergebnis_json = json.dumps(speicherbares_ergebnis(typ, ergebnis_client), ensure_ascii=False)
                eingabe_json = json.dumps(eingabe, ensure_ascii=False)
                titel_neu = titel
            else:
                raise _fehler(409, "lauf_zustand", "Der Lauf ist in keinem speicherbaren Zustand.")
            cur = conn.execute(
                "UPDATE check_lauf SET status=?, eingeloest_at=COALESCE(eingeloest_at, CURRENT_TIMESTAMP), "
                "beendet_at=COALESCE(beendet_at, CURRENT_TIMESTAMP) WHERE lauf_id=? AND status=?",
                (ABGESCHLOSSEN, lauf_id, status),
            )
            if cur.rowcount != 1:
                conn.rollback()
                continue   # paralleler Request war schneller -> neu lesen
            try:
                check_id = _insert_check(conn, user_id, typ, titel_neu, eingabe_json, ergebnis_json, lauf_id)
            except sqlite3.IntegrityError:
                conn.rollback()
                continue   # Check zu diesem Lauf existiert bereits -> neu lesen
            conn.commit()
            row = conn.execute(
                "SELECT id, user_id, typ, titel, eingabe, ergebnis, created_at, lauf_id FROM checks WHERE id=?",
                (check_id,),
            ).fetchone()
            return dict(row), True
    raise _fehler(409, "lauf_konflikt", "Der Lauf wurde gleichzeitig verändert. Bitte erneut versuchen.")


# ── Status und Abgleich ──────────────────────────────────────────────────────

def lauf_status(user_id: int, lauf_id: str) -> dict:
    abgleich(user_id)
    with get_conn() as conn:
        lauf = conn.execute("SELECT user_id, typ, status FROM check_lauf WHERE lauf_id=?",
                            (lauf_id,)).fetchone()
        if lauf is None or lauf["user_id"] != user_id:
            raise _fehler(404, "lauf_unbekannt", "Zu dieser Laufkennung gibt es keinen eigenen Check-Lauf.")
        check = _check_zu_lauf(conn, lauf_id)
    return {"lauf_id": lauf_id, "typ": lauf["typ"], "status": lauf["status"],
            "check_id": check["id"] if check is not None else None}


def abgleich(user_id: int | None = None) -> dict:
    """Unterbrochene Laeufe erstatten, gesicherte Ergebnisse als Check anlegen.

    Wirft nie (laeuft in Lesepfaden mit); jeder Lauf in eigener Transaktion.
    """
    zaehler = {"erstattet": 0, "wiederhergestellt": 0}
    filter_sql, filter_arg = ("AND user_id=?", (user_id,)) if user_id is not None else ("", ())
    try:
        with get_conn() as conn:
            alt = conn.execute(
                f"SELECT lauf_id FROM check_lauf WHERE status=? {filter_sql} "
                "AND erstellt_at < datetime('now', ?)",
                (LAUFEND, *filter_arg, f"-{int(LAUF_ABBRUCH_MINUTEN)} minutes"),
            ).fetchall()
            offen = conn.execute(
                f"SELECT lauf_id, user_id, typ, formular, ergebnis FROM check_lauf "
                f"WHERE status=? AND formular IS NOT NULL {filter_sql}",
                (ERGEBNIS, *filter_arg),
            ).fetchall()
    except Exception:
        log.exception("HIST-2A: Abgleich konnte Laeufe nicht lesen")
        return zaehler

    for r in alt:
        try:
            with get_conn() as conn:
                if _erstatte_in_tx(conn, r["lauf_id"], "unterbrochen"):
                    zaehler["erstattet"] += 1
                conn.commit()
        except Exception:
            log.exception("HIST-2A: Abgleich-Erstattung fuer %s fehlgeschlagen", r["lauf_id"])

    for r in offen:
        try:
            with get_conn() as conn:
                cur = conn.execute(
                    "UPDATE check_lauf SET status=?, eingeloest_at=COALESCE(eingeloest_at, CURRENT_TIMESTAMP), "
                    "beendet_at=CURRENT_TIMESTAMP, grund='wiederhergestellt' WHERE lauf_id=? AND status=?",
                    (ABGESCHLOSSEN, r["lauf_id"], ERGEBNIS),
                )
                if cur.rowcount != 1:
                    conn.rollback()
                    continue
                if _check_zu_lauf(conn, r["lauf_id"]) is None:
                    _insert_check(conn, r["user_id"], r["typ"],
                                  titel_aus_formular(json.loads(r["formular"]), r["typ"]),
                                  r["formular"], r["ergebnis"], r["lauf_id"])
                    zaehler["wiederhergestellt"] += 1
                conn.commit()
        except Exception:
            log.exception("HIST-2A: Wiederherstellung fuer %s fehlgeschlagen", r["lauf_id"])
    if zaehler["erstattet"] or zaehler["wiederhergestellt"]:
        log.info("HIST-2A-Abgleich: %s", zaehler)
    return zaehler
