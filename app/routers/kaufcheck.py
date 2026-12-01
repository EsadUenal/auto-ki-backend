from __future__ import annotations

import json
import logging
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request
from slowapi import Limiter
from app.client_ip import limit_schluessel

from app.models import KaufCheckRequest, KaufCheckResponse, FehlerResponse
from app.auth import verify_api_key
from app.routers.user_auth import get_current_user_id
from app.check_gate import entnehme_kaufcheck, refund_check_credit
from app.check_lauf import (erstatte as erstatte_lauf, gesperrt_fehler, neue_lauf_id,
                             persistenz_gesichert, pruefe_vor_lauf, schliesse_ab)
from app.usage_limit import verbrauche_check_versuch
from app.gemini_retry import GeminiFehlgeschlagen, KI_UEBERLASTET_NACHRICHT
from app.provider_control import provider_action
from app.kaufcheck import run_kaufcheck
from app.marktrecherche import RechercheUnzureichend
from app.utf8 import UTF8JSONResponse

log = logging.getLogger(__name__)

router = APIRouter(default_response_class=UTF8JSONResponse)
limiter = Limiter(key_func=limit_schluessel)


@router.post(
    "/kaufcheck",
    response_model=KaufCheckResponse,
    summary="Kauf-Check: Inserat analysieren, Marktpreis bewerten, Empfehlung geben",
    responses={
        401: {"model": FehlerResponse},
        402: {"model": FehlerResponse},
        403: {"model": FehlerResponse},
        429: {"model": FehlerResponse},
        500: {"model": FehlerResponse},
        503: {"model": FehlerResponse},
    },
)
@limiter.limit("10/minute")
@provider_action("kaufcheck")
async def kaufcheck_endpunkt(
    body: KaufCheckRequest,
    request: Request,
    retry: bool = False,
    user_id: int = Depends(get_current_user_id),
):
    verify_api_key(request)
    # P1-6: Kontingent erst JETZT entnehmen — Body-Validierung (422), Login,
    # API-Key und Rate-Limit sind hier durch. Vorher lief das in einer
    # Dependency und kostete schon bei einer ungueltigen Eingabe einen Check.
    # P2-7: Technischer Versuchszaehler VOR der Entnahme. Er wird bei einem
    # Fehlschlag NICHT zurueckgesetzt — sonst liesse sich mit einem einzigen
    # Guthaben beliebig oft Recherche ausloesen (Rueckerstattungs-Schleife).
    # HIST-2A: ohne DB-seitige Eindeutigkeit (Unique-Index) wird NICHT kostenpflichtig
    # gearbeitet — sonst entstuende ein bezahlter Lauf ohne gesicherte Speicherung.
    if not persistenz_gesichert():
        raise gesperrt_fehler()
    lauf_id = body.lauf_id or neue_lauf_id()
    pruefe_vor_lauf(user_id, lauf_id)   # eine Kennung startet nie einen zweiten bezahlten Lauf
    verbrauche_check_versuch(request)
    formular_json = json.dumps(body.formular, ensure_ascii=False) if body.formular is not None else None
    try:
        # Entnahme und Lauf (`laufend`) in EINEM Commit (app/check_gate.py).
        zugriff = entnehme_kaufcheck(user_id, {"lauf_id": lauf_id, "formular": formular_json})
    except sqlite3.IntegrityError:
        # Paralleler Start mit derselben Kennung: Entnahme ist mit zurueckgerollt.
        pruefe_vor_lauf(user_id, lauf_id)
        raise
    # Laufkennung und Formular gehen nie an Analyse/Sprachmodell.
    body = body.model_copy(update={"lauf_id": None, "formular": None})
    try:
        # §22: "Erneut versuchen" nach research_failed erzwingt frische Tavily-Calls
        # statt derselben ggf. dünnen gecachten Antwort (?retry=true).
        result = await run_kaufcheck(body, retry=retry)
    except RechercheUnzureichend as exc:
        # P0-1: Fehlende Marktdaten brechen den Kaufcheck NICHT mehr ab —
        # `run_kaufcheck` liefert dafür jetzt research_status="completed_no_market"
        # und einen vollständigen technischen Bericht (siehe app/kaufcheck.py).
        # Dieser Zweig ist damit für den Kaufcheck praktisch unerreichbar geworden.
        #
        # Er bleibt bewusst als Sicherheitsnetz stehen: `RechercheUnzureichend` ist
        # weiterhin eine gültige Exception der geteilten Marktrecherche (der
        # Verkaufscheck löst sie regulär aus — dort IST der Marktpreis das Produkt).
        # Käme sie hier je wieder an, ist ein 500er die falsche Antwort; die
        # bestehende Rückerstattung ist das richtige Verhalten.
        log.info("Kaufcheck: RechercheUnzureichend (unerwartet nach P0-1), "
                 "erstatte Kontingent zurück (user_id=%s)", zugriff.user_id)
        erstatte_lauf(zugriff, "fehler")
        return KaufCheckResponse(
            bericht=exc.nachricht,
            empfehlung="unbekannt",
            preis_bewertung="unbekannt",
            quelle="web",
            vertrauen="niedrig",
            research_status="research_failed",
        )
    except GeminiFehlgeschlagen as exc:
        # Der Nutzer hat keine verwertbare Analyse erhalten — das oben entnommene
        # Check-Kontingent zurückerstatten,
        # statt ihm einen Check zu berechnen, für den er nichts bekommen hat.
        log.warning("Kaufcheck: Gemini-Totalausfall, erstatte Kontingent zurück (user_id=%s): %s", zugriff.user_id, exc)
        erstatte_lauf(zugriff, "fehler")
        raise HTTPException(
            status_code=503,
            detail={"fehler": {"code": "ki_ueberlastet", "nachricht": KI_UEBERLASTET_NACHRICHT}},
        ) from exc
    except Exception:
        # P1-6: Jeder andere Fehler (unerwarteter 500, Timeout, Provider-Panne,
        # Fehler im weiteren Check-Ablauf) darf kein bezahltes Kontingent
        # vernichten. Genau einmal erstatten (CheckZugriff.erstattet) und den
        # Fehler unveraendert weiterreichen — die Antwort an den Nutzer bleibt,
        # wie sie war.
        log.exception("Kaufcheck: unerwarteter Fehler, erstatte Kontingent zurueck (user_id=%s)",
                      zugriff.user_id)
        erstatte_lauf(zugriff, "fehler")
        raise
    # P1-4: Nachweis ueber den tatsaechlichen Lauf. Das Frontend reicht ihn beim
    # Speichern zurueck; nur damit gilt ein gespeicherter Check als echt.
    result["lauf_id"] = lauf_id
    antwort = KaufCheckResponse(**result)
    # HIST-2A: Ergebnis sichern, BEVOR die Erfolgsantwort rausgeht. Neuer Client
    # (mit Formular): Check + Laufabschluss in einem Commit -> check_id.
    check_id, speicher_status = schliesse_ab(
        zugriff, "kauf", antwort.model_dump(mode="json", exclude={"check_id", "speicher_status"}))
    antwort.check_id = check_id
    antwort.speicher_status = speicher_status
    return antwort
