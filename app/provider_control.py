"""Zentrale harte Budgets und Concurrency-Gates für externe Provider.

Ein Scope entspricht genau einer Nutzer- oder Admin-Aktion. Jeder reale
HTTP-Versuch (auch ein Retry und Tavily Extract) muss über ``claim_call``
gezählt werden. Ohne Scope (Skripte/Diagnose) begrenzen nur die Retry-Maxima
je Einzeloperation; alle Consumer- und Admin-Routen laufen in einem Scope.
"""
from __future__ import annotations

import contextvars
import functools
import hashlib
import logging
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Callable

from app.config import (
    PROVIDER_CHECK_RESERVE,
    PROVIDER_FEATURE_LIMITS,
    PROVIDER_GLOBAL_MAX_CONCURRENT,
    PROVIDER_USER_MAX_CONCURRENT,
)

log = logging.getLogger(__name__)


class ProviderCallLimitExceeded(RuntimeError):
    """Das harte Aufrufbudget der laufenden Aktion ist verbraucht."""


class ProviderCapacityExceeded(RuntimeError):
    """Globale oder nutzerbezogene Parallelitätsgrenze ist erreicht."""


@dataclass
class ProviderScope:
    feature: str
    limits: dict[str, int]
    key: str
    started: float = field(default_factory=time.monotonic)
    calls: dict[str, int] = field(default_factory=lambda: {"gemini": 0, "tavily": 0})
    retries: dict[str, int] = field(default_factory=lambda: {"gemini": 0, "tavily": 0})
    # N19: wie oft ein Call am Budget scheiterte (claim_call -> ProviderCallLimitExceeded).
    # Ein budgetbedingt abgelehnter Call ist weder ein leeres Suchergebnis noch ein
    # Providerfehler; Aufrufer, die Abdeckung bewerten, lesen diesen Zähler.
    skipped: dict[str, int] = field(default_factory=lambda: {"gemini": 0, "tavily": 0})
    # Ein am Budget gescheiterter RETRY gehört NICHT zu `skipped`: der Erstversuch dieser
    # Anfrage lief bereits, die Anfrage gilt als ausgeführt.
    retry_abgelehnt: dict[str, int] = field(default_factory=lambda: {"gemini": 0, "tavily": 0})
    # Messwerte (nur KaufCheck/VerkaufsCheck): je erfolgreicher Gemini-Antwort die
    # vom Anbieter gemeldeten Token-Zahlen. None = Feld nicht gemeldet (nie als 0).
    gemini_antworten: list[dict[str, int | None]] = field(default_factory=list)
    gemini_modelle: set[str] = field(default_factory=set)
    gemini_modell_gemeldet: set[str] = field(default_factory=set)


# Features, deren abgeschlossener Lauf Token-/Modell-Messwerte ausweist.
_MESS_FEATURES = ("kaufcheck", "verkaufscheck")
# (Logname, Attribute in usage_metadata). Fehlt ein Attribut oder ist es None,
# gilt der Wert als nicht gemeldet.
_TOKEN_FELDER = (
    ("prompt", ("prompt_token_count",)),
    ("antwort", ("candidates_token_count", "response_token_count")),
    ("thoughts", ("thoughts_token_count",)),
    ("gesamt", ("total_token_count",)),
)
# Ohne diese drei Felder ist eine Antwort fuer den Kapazitaetsabgleich unvollstaendig.
# `thoughts` ist bei abgeschaltetem Thinking regulaer nicht gemeldet.
_TOKEN_PFLICHT = ("prompt", "antwort", "gesamt")
_MODELL_ZEICHEN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_/")


def _modellname(wert: Any) -> str | None:
    """Nur ein harmloser Bezeichner; alles andere wird verworfen statt geloggt."""
    if not isinstance(wert, str) or not wert or len(wert) > 80:
        return None
    return wert if set(wert) <= _MODELL_ZEICHEN else None


def erfasse_gemini_antwort(antwort: Any, modell: str | None) -> None:
    """Merkt sich Modell und Token-Metadaten einer erfolgreichen Gemini-Antwort.

    Wirkt nur in einem KaufCheck-/VerkaufsCheck-Scope. Liest ausschliesslich
    Zaehler und Modellbezeichner, nie Inhalt. Darf den Lauf nie stoeren.
    """
    scope = current_scope()
    if scope is None or scope.feature not in _MESS_FEATURES:
        return
    try:
        name = _modellname(modell)
        if name:
            scope.gemini_modelle.add(name)
        gemeldet = _modellname(getattr(antwort, "model_version", None))
        if gemeldet:
            scope.gemini_modell_gemeldet.add(gemeldet)
        usage = getattr(antwort, "usage_metadata", None)
        werte: dict[str, int | None] = {}
        for log_name, attrs in _TOKEN_FELDER:
            wert = None
            if usage is not None:
                for attr in attrs:
                    roh = getattr(usage, attr, None)
                    if isinstance(roh, int) and not isinstance(roh, bool) and roh >= 0:
                        wert = roh
                        break
            werte[log_name] = wert
        scope.gemini_antworten.append(werte)
    except Exception:  # Messung ist Beiwerk — niemals den Check abbrechen
        scope.gemini_antworten.append({n: None for n, _ in _TOKEN_FELDER})


def _messwerte_text(scope: ProviderScope) -> str:
    """Zusatzfelder fuer die provider_action-Zeile; fehlende Werte als `unbekannt`."""
    antworten = scope.gemini_antworten
    n = len(antworten)
    teile = []
    for log_name, _ in _TOKEN_FELDER:
        werte = [a.get(log_name) for a in antworten]
        if n and all(w is not None for w in werte):
            teile.append(f"tokens_{log_name}={sum(werte)}")
        else:
            teile.append(f"tokens_{log_name}=unbekannt")
    vollstaendig = sum(1 for a in antworten if all(a.get(f) is not None for f in _TOKEN_PFLICHT))
    leer = sum(1 for a in antworten if all(v is None for v in a.values()))
    if n == 0:
        meta = "keine_antwort"
    elif vollstaendig == n:
        meta = "vollstaendig"
    elif leer == n:
        meta = "fehlt"
    else:
        meta = "unvollstaendig"
    modell = ",".join(sorted(scope.gemini_modelle)) or "unbekannt"
    gemeldet = ",".join(sorted(scope.gemini_modell_gemeldet)) or "unbekannt"
    return (
        f" gemini_model={modell} gemini_model_gemeldet={gemeldet}"
        f" gemini_antworten={n} token_meta={meta} token_meta_vollstaendig={vollstaendig}/{n} "
        + " ".join(teile)
    )


_scope_var: contextvars.ContextVar[ProviderScope | None] = contextvars.ContextVar(
    "provider_scope", default=None
)
_counter_lock = threading.Lock()
_global_active = 0
_active_by_key: dict[str, int] = {}
# Belegte Plaetze ohne bevorzugte Check-Berechtigung (Chat, AutoFinder, Rueckfragen,
# Admin ... UND Checks ohne belegt bezahlten Anspruch). Sie duerfen zusammen hoechstens
# PROVIDER_GLOBAL_MAX_CONCURRENT - PROVIDER_CHECK_RESERVE belegen; bevorzugte Checks
# (serverseitig ermittelt, siehe check_gate.hat_bevorzugte_berechtigung) nutzen den
# ganzen Pool (Reserve + freie Plaetze).
_other_active = 0


def _check_reserve() -> int:
    """Reserve passend zur JETZT geltenden Gesamtgrenze (min(Obergrenze, Gesamt // 4)).

    Mit der Config-Regel identisch; skaliert aber mit, wenn die Gesamtgrenze zur
    Laufzeit abweicht, damit "andere" Aktionen nie auf eine negative Grenze fallen."""
    return min(PROVIDER_CHECK_RESERVE, max(0, PROVIDER_GLOBAL_MAX_CONCURRENT) // 4)


def request_cost_key(request: Any | None, user_id: int | None = None) -> str:
    """Stabiler, nicht rückrechenbarer Kosten-Key; loggt nie Cookie oder Token.

    Dieselbe Identität wie die Kontingente (app/usage_limit.py): geprüftes Konto
    aus dem Cookie, sonst die Client-IP aus app/client_ip.py. Ein Key je Token
    liesse sich durch mehrere Logins vervielfachen; die rohe Peer-Adresse wäre
    hinter einem Proxy für alle anonymen Nutzer dieselbe.
    """
    from app.usage_limit import _schluessel, _user_id_aus_cookie

    if user_id is None and request is not None:
        try:
            user_id = _user_id_aus_cookie(request)
        except Exception:
            user_id = None
    if user_id is not None:
        raw = f"user:{user_id}"
    else:
        try:
            raw = _schluessel(request, None)
        except Exception:
            raw = "ip:unknown"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def current_scope() -> ProviderScope | None:
    return _scope_var.get()


def budget_uebersprungen(provider: str = "tavily") -> int:
    """Bisher budgetbedingt abgelehnte ERSTVERSUCHE der laufenden Aktion (0 ohne Scope)."""
    scope = current_scope()
    return scope.skipped.get(provider, 0) if scope else 0


def budget_retry_abgelehnt(provider: str = "tavily") -> int:
    """Am Budget gescheiterte RETRIES der laufenden Aktion (0 ohne Scope)."""
    scope = current_scope()
    return scope.retry_abgelehnt.get(provider, 0) if scope else 0


def budget_frei(provider: str = "tavily") -> bool:
    """Ob die laufende Aktion noch mindestens einen Aufruf frei hat (ohne Scope: True). Für OPTIONALE Zusatzsuchen
    (KCR-15-Identitätsnachsuche): bei erschöpftem Budget gar nicht erst planen statt einen Übersprungen-Eintrag
    zu erzeugen."""
    scope = current_scope()
    if scope is None:
        return True
    return scope.calls.get(provider, 0) < max(0, int(scope.limits.get(provider, 0)))


def claim_call(provider: str, *, retry: bool = False) -> tuple[str, int, int]:
    """Registriert einen realen Provider-Versuch oder bricht vor dem HTTP-Call ab."""
    scope = current_scope()
    if scope is None:
        # Bibliotheks-/Diagnoseaufrufe ausserhalb eines Request-Scopes werden
        # weiterhin durch die lokalen Retry-Maxima begrenzt. Ein dauerhaft im
        # ContextVar liegender Zaehler wuerde dagegen spaetere, unabhaengige
        # Aufrufe desselben Worker-Tasks faelschlich mitzaehlen.
        limit = max(0, int(PROVIDER_FEATURE_LIMITS["unscoped"].get(provider, 0)))
        return "unscoped", 1, limit
    limit = max(0, int(scope.limits.get(provider, 0)))
    used = scope.calls.get(provider, 0)
    if used >= limit:
        log.warning(
            "provider_event provider=%s feature=%s status=call_limit attempts=%d limit=%d",
            provider, scope.feature, used, limit,
        )
        ziel = scope.retry_abgelehnt if retry else scope.skipped
        ziel[provider] = ziel.get(provider, 0) + 1
        raise ProviderCallLimitExceeded(
            f"Provider-Aufrufbudget für {scope.feature}/{provider} ausgeschöpft."
        )
    used += 1
    scope.calls[provider] = used
    if retry:
        scope.retries[provider] = scope.retries.get(provider, 0) + 1
    return scope.feature, used, limit


def log_provider_event(
    provider: str,
    *,
    status: str,
    attempt: int,
    started: float,
    error_class: str | None = None,
    model: str | None = None,
) -> None:
    """Strukturiertes, datensparsames Provider-Log ohne Prompt/Query/Inhalte."""
    scope = current_scope()
    feature = scope.feature if scope else "unscoped"
    log.info(
        "provider_event provider=%s feature=%s model=%s status=%s "
        "error_class=%s attempt=%d duration_ms=%d",
        provider, feature, model or "-", status, error_class or "-", attempt,
        round((time.monotonic() - started) * 1000),
    )


# ── Abgelehnte Startversuche (Soft-Launch-Beobachtung) ───────────────────────
# Getrennt gezaehlt werden abgewiesene STARTVERSUCHE (keine Personen, keine Wartenden):
#   gesamtgrenze  alle Plaetze (PROVIDER_GLOBAL_MAX_CONCURRENT, Standard 32) belegt
#   reservegrenze nicht bevorzugte Aktionen haben ihren Anteil (Gesamt - Reserve, Standard 24) ausgeschoepft
#   kontogrenze   dasselbe Konto bzw. dieselbe IP hat bereits PROVIDER_USER_MAX_CONCURRENT Aktionen laufen
# Ablage je UTC-Tag in usage_taeglich unter einem Systemschluessel, ohne Konto-/IP-Bezug.
ABLEHNUNG_SCHLUESSEL = "system:kapazitaet"
ABLEHNUNG_GESAMT = "ablehnung_gesamtgrenze"
ABLEHNUNG_RESERVE = "ablehnung_reservegrenze"
ABLEHNUNG_KONTO = "ablehnung_kontogrenze"
_ABLEHNUNG_OHNE_GRENZE = 10 ** 12


def _zaehle_ablehnung(grund: str, feature: str, bevorzugt: bool, belegt: int, andere: int) -> None:
    log.warning(
        "provider_ablehnung grund=%s feature=%s bevorzugt=%s belegt=%d/%d andere=%d/%d",
        grund.removeprefix("ablehnung_"), feature, "ja" if bevorzugt else "nein",
        belegt, PROVIDER_GLOBAL_MAX_CONCURRENT, andere, PROVIDER_GLOBAL_MAX_CONCURRENT - _check_reserve(),
    )
    try:
        from app.usage_limit import verbrauche_tag
        verbrauche_tag(ABLEHNUNG_SCHLUESSEL, grund, _ABLEHNUNG_OHNE_GRENZE)
    except Exception as exc:   # Zaehlen darf die Ablehnung nie verhindern oder veraendern
        log.warning("provider_ablehnung zaehlfehler=%s", type(exc).__name__)


def ablehnungen_tag(tag: str | None = None) -> dict[str, int]:
    """Stand der drei Ablehnungszaehler fuer einen UTC-Tag (Standard: heute)."""
    from app.usage_limit import stand_tag
    return {g.removeprefix("ablehnung_"): stand_tag(ABLEHNUNG_SCHLUESSEL, g, tag)
            for g in (ABLEHNUNG_GESAMT, ABLEHNUNG_RESERVE, ABLEHNUNG_KONTO)}


@asynccontextmanager
async def provider_scope(feature: str, *, key: str = "anonymous", bevorzugt: bool = False):
    """Begrenzt Calls und parallele Aktionen; verschachtelte Scopes teilen Budget.

    `bevorzugt`: nur fuer Checks mit serverseitig ermittelter, belegt bezahlter
    Berechtigung (provider_action). Bevorzugte Aktionen duerfen den ganzen Pool
    nutzen; alle anderen zusammen hoechstens Gesamt - PROVIDER_CHECK_RESERVE."""
    existing = current_scope()
    if existing is not None:
        yield existing
        return

    limits = dict(PROVIDER_FEATURE_LIMITS.get(feature, PROVIDER_FEATURE_LIMITS["unscoped"]))
    global _global_active, _other_active
    ist_check = bool(bevorzugt)
    grund = None
    with _counter_lock:
        key_active = _active_by_key.get(key, 0)
        if _global_active >= PROVIDER_GLOBAL_MAX_CONCURRENT:
            grund = ABLEHNUNG_GESAMT
        elif (not ist_check
                and _other_active >= PROVIDER_GLOBAL_MAX_CONCURRENT - _check_reserve()):
            grund = ABLEHNUNG_RESERVE
        elif key_active >= PROVIDER_USER_MAX_CONCURRENT:
            grund = ABLEHNUNG_KONTO
        else:
            _global_active += 1
            if not ist_check:
                _other_active += 1
            _active_by_key[key] = key_active + 1
        belegt, andere = _global_active, _other_active
    if grund is not None:
        # Zaehlen ausserhalb der Sperre (Datenbank); ein Zaehlfehler aendert die Ablehnung nie.
        _zaehle_ablehnung(grund, feature, ist_check, belegt, andere)
        raise ProviderCapacityExceeded(
            "Für dieses Konto laufen bereits Analysen." if grund == ABLEHNUNG_KONTO
            else "Der Dienst ist momentan ausgelastet.")

    scope = ProviderScope(feature, limits, key)
    token = _scope_var.set(scope)
    try:
        yield scope
    finally:
        duration_ms = round((time.monotonic() - scope.started) * 1000)
        try:
            # gemini_calls zaehlt jeden tatsaechlichen Versuch inkl. Retries (claim_call).
            zusatz = _messwerte_text(scope) if scope.feature in _MESS_FEATURES else ""
        except Exception:
            zusatz = " token_meta=messfehler"
        log.info(
            "provider_action feature=%s gemini_calls=%d tavily_calls=%d "
            "gemini_retries=%d tavily_retries=%d duration_ms=%d%s",
            scope.feature, scope.calls["gemini"], scope.calls["tavily"],
            scope.retries["gemini"], scope.retries["tavily"], duration_ms, zusatz,
        )
        # Slots zuerst freigeben: ein abgebrochener SSE-Generator kann in einem
        # fremden Kontext finalisiert werden, dann wirft reset() ValueError —
        # der Slot darf dabei nicht dauerhaft belegt bleiben.
        with _counter_lock:
            _global_active = max(0, _global_active - 1)
            if not ist_check:
                _other_active = max(0, _other_active - 1)
            left = _active_by_key.get(key, 1) - 1
            if left <= 0:
                _active_by_key.pop(key, None)
            else:
                _active_by_key[key] = left
        try:
            _scope_var.reset(token)
        except ValueError:
            pass


# Check-Features -> Check-Art im Berechtigungs-Gate (app/check_gate.py).
_CHECK_TYP = {"kaufcheck": "kauf", "verkaufscheck": "verkauf"}


def _bevorzugt(feature: str, user_id: int | None) -> bool:
    """Lesende Vorabpruefung: hat dieses Konto fuer GENAU diesen Check einen belegt
    bezahlten, jetzt nutzbaren Anspruch? Jeder Fehler/Zweifel -> False (kein Vorrang).
    Bucht nichts ab; die atomare Abbuchung in check_gate._entnehme prueft den dann
    aktuellen Stand erneut."""
    typ = _CHECK_TYP.get(feature)
    if typ is None or not isinstance(user_id, int):
        return False
    try:
        from app.check_gate import hat_bevorzugte_berechtigung
        return hat_bevorzugte_berechtigung(user_id, typ)
    except Exception:
        log.warning("Vorrangpruefung fehlgeschlagen (feature=%s) — kein Vorrang", feature)
        return False


def provider_action(feature: str) -> Callable:
    """Decorator für normale async Endpunkte/Funktionen (keine Async-Generatoren)."""
    def decorate(fn: Callable) -> Callable:
        @functools.wraps(fn)
        async def wrapped(*args, **kwargs):
            request = kwargs.get("request")
            if request is None:
                request = next((a for a in args if hasattr(a, "cookies") and hasattr(a, "client")), None)
            key = request_cost_key(request, kwargs.get("user_id"))
            async with provider_scope(feature, key=key, bevorzugt=_bevorzugt(feature, kwargs.get("user_id"))):
                return await fn(*args, **kwargs)
        return wrapped
    return decorate
