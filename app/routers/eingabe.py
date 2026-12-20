"""Bild- und Spracheingabe: erkennbare Angaben als Formular-Vorschläge auslesen.

POST /api/v1/eingabe/auslesen
  {"ziel": "kaufcheck"|"verkaufscheck"|"autofinder"|"autokosten",
   "bild_base64": "...", ODER "text": "..."}
→ {"felder": {...}, "quelle": "bild"|"text", "hinweis": "..."}

Nur mit Konto (Kosten- und Missbrauchsschutz), eigenes Tageskontingent je Konto,
dazu ein Rate-Limit. Das Bild wird weder gespeichert noch geloggt.
"""
from __future__ import annotations

import logging
import os
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from slowapi import Limiter

from app.auth import verify_api_key
from app.client_ip import limit_schluessel
from app.eingabe_auslesen import MAX_TEXT_ZEICHEN, EingabeFehler, lies_angaben, pruefe_bild
from app.gemini_retry import GeminiFehlgeschlagen
from app.provider_control import ProviderCapacityExceeded, provider_scope, request_cost_key
from app.routers.user_auth import get_current_user_id
from app.usage_limit import verbrauche_tag
from app.utf8 import UTF8JSONResponse

router = APIRouter(default_response_class=UTF8JSONResponse)
limiter = Limiter(key_func=limit_schluessel)
log = logging.getLogger(__name__)

ART_EINGABE_AUSLESEN = "eingabe_auslesen"
EINGABE_AUSLESEN_PRO_TAG = int(os.environ.get("AUTO_KI_EINGABE_AUSLESEN_PRO_TAG", "30"))

HINWEIS = ("Automatisch erkannte Angaben. Bitte vor dem Absenden prüfen und korrigieren. "
           "Angaben aus Bildern oder Sprache sind keine Prüfung am Fahrzeug.")


class AuslesenRequest(BaseModel):
    ziel: Literal["kaufcheck", "verkaufscheck", "autofinder", "autokosten"]
    bild_base64: str | None = Field(default=None, max_length=6_000_000)
    text: str | None = Field(default=None, max_length=MAX_TEXT_ZEICHEN)


def _fehler(status: int, code: str, nachricht: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"fehler": {"code": code, "nachricht": nachricht}})


@router.post("/eingabe/auslesen", summary="Angaben aus Bild oder gesprochenem Text als Formular-Vorschläge")
@limiter.limit("10/minute")
async def auslesen(body: AuslesenRequest, request: Request, user_id: int = Depends(get_current_user_id)):
    verify_api_key(request)
    hat_bild = bool(body.bild_base64)
    hat_text = bool(body.text and body.text.strip())
    if hat_bild == hat_text:
        raise _fehler(422, "eingabe_ungueltig", "Bitte genau ein Bild oder einen Text senden.")

    bild = None
    if hat_bild:
        try:
            bild = pruefe_bild(body.bild_base64 or "")
        except EingabeFehler as exc:
            raise _fehler(422, "bild_ungueltig", str(exc))
    elif len(body.text.strip()) < 3:
        raise _fehler(422, "text_zu_kurz", "Die Eingabe ist zu kurz, um Angaben zu erkennen.")

    # Kontingent erst nach der kostenlosen Eingabeprüfung verbrauchen.
    if not verbrauche_tag(f"user:{user_id}", ART_EINGABE_AUSLESEN, EINGABE_AUSLESEN_PRO_TAG):
        raise _fehler(429, "tageslimit_erreicht",
                      f"Du hast heute bereits {EINGABE_AUSLESEN_PRO_TAG} Bilder oder Spracheingaben auswerten lassen. "
                      "Du kannst die Angaben weiterhin von Hand eintragen.")

    try:
        async with provider_scope("eingabe", key=request_cost_key(request, user_id)):
            felder = await lies_angaben(body.ziel, bild=bild, text=None if bild else body.text)
    except (GeminiFehlgeschlagen, ProviderCapacityExceeded) as exc:
        log.warning("Eingabe auslesen: Modell nicht verfuegbar error_class=%s", type(exc).__name__)
        raise _fehler(503, "ki_nicht_verfuegbar",
                      "Die automatische Erkennung ist gerade nicht verfügbar. Bitte trage die Angaben von Hand ein "
                      "oder versuche es gleich noch einmal.")
    except Exception as exc:   # keine internen Details nach außen
        log.error("Eingabe auslesen fehlgeschlagen error_class=%s", type(exc).__name__)
        raise _fehler(503, "ki_nicht_verfuegbar",
                      "Die automatische Erkennung ist gerade nicht verfügbar. Bitte trage die Angaben von Hand ein.")

    log.info("Eingabe auslesen ziel=%s quelle=%s felder=%d", body.ziel, "bild" if bild else "text", len(felder))
    return {"felder": felder, "quelle": "bild" if bild else "text", "hinweis": HINWEIS}
