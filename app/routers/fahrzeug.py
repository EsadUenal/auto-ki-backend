from __future__ import annotations

from fastapi import APIRouter, Request, HTTPException, status
from app.models import FahrzeugRequest, FehlerResponse
from app import motorcode_belege
from app.database import get_baureihe
from app.auth import verify_api_key
from app.utf8 import UTF8JSONResponse

router = APIRouter(default_response_class=UTF8JSONResponse)


@router.post(
    "/fahrzeug",
    summary="Rohe Fahrzeugdaten (kein LLM)",
    responses={
        404: {"model": FehlerResponse},
        401: {"model": FehlerResponse},
        403: {"model": FehlerResponse},
    },
)
def fahrzeug_endpunkt(body: FahrzeugRequest, request: Request):
    verify_api_key(request)

    data = get_baureihe(body.marke, body.modell, body.generation)

    if data is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "fehler": {
                    "code": "nicht_gefunden",
                    "nachricht": (
                        f"Kein Profil für {body.marke} {body.modell} {body.generation} "
                        "in der Datenbank. Dazu habe ich kein geprüftes Profil."
                    ),
                }
            },
        )

    # Interne Liste gesperrter (unbelegter) Rueckrufe — nur fuer den Bericht-
    # Validator gedacht, nie fuer die Auslieferung.
    data.pop("rueckrufe_gesperrt", None)
    # KCR-02: nachweislich unpassende Codes werden nicht weitergegeben; offene sind benannt.
    for motor in data.get("motoren") or []:
        bewertung = motorcode_belege.der_zeile(motor, data.get("id"))
        codes = motorcode_belege.kandidaten(motor, data.get("id"))
        motor["motorcode"] = ", ".join(codes) or None
        motor["motorcode_offen"] = list(bewertung.offen)
    return data
