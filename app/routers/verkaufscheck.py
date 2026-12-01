from __future__ import annotations

import json
import logging
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request
from slowapi import Limiter
from app.client_ip import limit_schluessel

from app.models import VerkaufsCheckRequest, VerkaufsCheckResponse, FehlerResponse
from app.auth import verify_api_key
from app.routers.user_auth import get_current_user_id
from app.check_gate import entnehme_verkaufscheck, refund_check_credit
from app.check_lauf import (erstatte as erstatte_lauf, gesperrt_fehler, neue_lauf_id,
                             persistenz_gesichert, pruefe_vor_lauf, schliesse_ab)
from app.usage_limit import verbrauche_check_versuch
from app.gemini_retry import GeminiFehlgeschlagen, KI_UEBERLASTET_NACHRICHT
from app.provider_control import provider_action
from app.verkaufscheck import run_verkaufscheck
from app.marktrecherche import RechercheUnzureichend
from app.utf8 import UTF8JSONResponse

log = logging.getLogger(__name__)

router = APIRouter(default_response_class=UTF8JSONResponse)
limiter = Limiter(key_func=limit_schluessel)


@router.post(
    "/verkaufscheck",
    response_model=VerkaufsCheckResponse,
    summary="Verkaufs-Check: Preisspanne, Optimierungstipps und Verkaufsstrategie",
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
@provider_action("verkaufscheck")
async def verkaufscheck_endpunkt(
    body: VerkaufsCheckRequest,
    request: Request,
    retry: bool = False,
    user_id: int = Depends(get_current_user_id),
):
    verify_api_key(request)
    # P1-6: siehe kaufcheck.py — Entnahme erst nach Validierung, Auth und API-Key.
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
        zugriff = entnehme_verkaufscheck(user_id, {"lauf_id": lauf_id, "formular": formular_json})
    except sqlite3.IntegrityError:
        # Paralleler Start mit derselben Kennung: Entnahme ist mit zurueckgerollt.
        pruefe_vor_lauf(user_id, lauf_id)
        raise
    # Laufkennung und Formular gehen nie an Analyse/Sprachmodell.
    body = body.model_copy(update={"lauf_id": None, "formular": None})
    try:
        # §22: "Erneut versuchen" nach research_failed erzwingt frische Tavily-Calls
        # statt derselben ggf. dünnen gecachten Antwort (?retry=true).
        result = await run_verkaufscheck(body, retry=retry)
    except RechercheUnzureichend as exc:
        # §0/§4/§10: keine belastbare Marktdatenbasis -> KEINE Preisstrategie, kein
        # fertiger Bericht, Kontingent zurückerstatten (idempotent). research_failed
        # signalisiert dem Frontend, den Check nicht als abgeschlossen zu behandeln.
        log.info("Verkaufscheck: research_failed, erstatte Kontingent zurück (user_id=%s)", zugriff.user_id)
        erstatte_lauf(zugriff, "fehler")
        return VerkaufsCheckResponse(
            bericht=exc.nachricht,
            quelle="web",
            vertrauen="niedrig",
            research_status="research_failed",
        )
    except GeminiFehlgeschlagen as exc:
        # Der Nutzer hat keine verwertbare Analyse erhalten — das oben entnommene
        # require_check_access() abgezogene Check-Kontingent zurückerstatten.
        log.warning("Verkaufscheck: Gemini-Totalausfall, erstatte Kontingent zurück (user_id=%s): %s", zugriff.user_id, exc)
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
        log.exception("Verkaufscheck: unerwarteter Fehler, erstatte Kontingent zurueck (user_id=%s)",
                      zugriff.user_id)
        erstatte_lauf(zugriff, "fehler")
        raise
    # P1-4: Nachweis ueber den tatsaechlichen Lauf (siehe kaufcheck.py).
    result["lauf_id"] = lauf_id
    antwort = VerkaufsCheckResponse(**result)
    # HIST-2A: Ergebnis sichern, BEVOR die Erfolgsantwort rausgeht. Neuer Client
    # (mit Formular): Check + Laufabschluss in einem Commit -> check_id.
    check_id, speicher_status = schliesse_ab(
        zugriff, "verkauf", antwort.model_dump(mode="json", exclude={"check_id", "speicher_status"}))
    antwort.check_id = check_id
    antwort.speicher_status = speicher_status
    return antwort
