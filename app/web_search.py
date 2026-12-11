"""
Tavily Search API — asynchroner Client für DB-first-Web-Fallback.

Wird ausgelöst wenn:
  - Preisfragen (Gebraucht-/Neupreis, Marktpreis, "was kostet")
  - Rückruf-Fragen ("aktueller Rückruf", "recall")
  - DB hat für die Frage keine ausreichenden Daten

Ergebnisse sind klar als Quelle "web" gekennzeichnet und erhalten vertrauen="niedrig".
Der API-Key wird via Umgebungsvariable TAVILY_API_KEY gesetzt.
Free-Plan: 1.000 Abfragen/Monat (basic = 1 Credit, kein Kreditkarte nötig).
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import re
import time
from contextlib import contextmanager
from datetime import date
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
import tldextract

from app.config import (
    ALLOWED_MARKET_SOURCES, TAVILY_API_KEY,
    TAVILY_CONNECT_TIMEOUT_SECONDS, TAVILY_READ_TIMEOUT_SECONDS,
    TAVILY_TOTAL_TIMEOUT_SECONDS, TAVILY_MAX_ATTEMPTS,
    TAVILY_RETRY_BASE_SECONDS, TAVILY_MAX_RESULTS,
)
from app.provider_control import (
    ProviderCallLimitExceeded, claim_call, log_provider_event,
)

log = logging.getLogger(__name__)

_ENDPOINT = "https://api.tavily.com/search"

# Diagnose (SW-Diagnose, nur Beobachtung): ein Aufrufer kann für die Dauer eines Blocks die Trefferzahl JE ANFRAGE vor
# und nach dem bestehenden Nachfilter (`ohne_gesperrte_quellen`) mitschreiben lassen. Ohne aktiven Sammler (Default)
# ändert sich nichts. Es werden weder Anfragen noch Ergebnisse verändert, kein zusätzlicher Call, kein Seitentext.
_TAVILY_DIAGNOSE: contextvars.ContextVar[list | None] = contextvars.ContextVar("tavily_diagnose", default=None)


@contextmanager
def tavily_diagnose():
    """Sammelt je Suchanfrage {"query", "cache", "roh", "nach_filter", "fehler"} in einer Liste (nur Diagnose)."""
    sammler: list[dict] = []
    token = _TAVILY_DIAGNOSE.set(sammler)
    try:
        yield sammler
    finally:
        _TAVILY_DIAGNOSE.reset(token)


def _diagnose_eintrag(query: str, **werte) -> None:
    sammler = _TAVILY_DIAGNOSE.get()
    if sammler is not None:
        sammler.append({"query": query, **werte})

# ============================================================================
# Quellenqualität: Kategorisierung, Ranking, Filterung (Final Polish)
# ============================================================================
#
# Ziel: VIRA bevorzugt hochwertige, vertrauenswürdige, möglichst offizielle
# Quellen — statt alle Tavily-Treffer gleich zu behandeln und unbegrenzt
# anzuzeigen. Reine Nachbearbeitung der Suchergebnisse (kein Einfluss auf
# Fakteninhalte) — siehe curate_results() als zentraler Einstiegspunkt.

# Social Media liefert für Kfz-Fachfragen so gut wie nie echten Mehrwert
# (keine technischen Fakten, keine geprüften Preise) — wird IMMER aus der
# Tavily-Suche ausgeschlossen, unabhängig vom aufrufenden Flow.
SOCIAL_MEDIA_AUSSCHLUSS = [
    "instagram.com", "tiktok.com", "facebook.com", "pinterest.com",
    "threads.net", "x.com", "twitter.com",
]

# US-zentrierte Auto-Portale liefern oft abweichende US-Modelljahre/
# -Ausstattungen/-Einheiten (mph, US-Gallonen) statt der hierzulande
# relevanten EU-Spezifikationen. War bisher nur in llm.py (Chat) definiert —
# jetzt zentral, damit Kaufcheck/Verkaufscheck sie ebenfalls nutzen.
US_QUELLEN_AUSSCHLUSS = [
    "caranddriver.com", "motortrend.com", "edmunds.com", "cars.com",
    "kbb.com", "autotrader.com", "consumerreports.org", "roadandtrack.com",
    "carsguide.com.au", "carexpert.com.au",
]

# ---------- Domain-Qualitätsstufen ----------
# Werte = Score-Bonus. Höher = vertrauenswürdiger/offizieller.
_TIER_AMTLICH = 50       # KBA, TÜV, DEKRA — hoheitlich/technisch geprüft
_TIER_HERSTELLER = 48    # Marken-Website des jeweiligen Herstellers
_TIER_FACHMEDIEN = 40    # ADAC, Auto Motor und Sport, AutoBild
_TIER_TECHNIK = 38       # Bosch, Hella, bekannte technische Datenbanken
_TIER_MARKTPLATZ = 32    # mobile.de, AutoScout24, AutoUncle
_TIER_NACHSCHLAGEWERK = 18   # Wikipedia u.ä. — brauchbar, aber nicht autoritativ
_TIER_COMMUNITY = 12     # Motor-Talk, Reddit — nur mit Mehrwert relevant
_TIER_NACHRICHTEN = 22   # etablierte Nachrichtenseiten (allgemein, nicht Kfz-Fachmedien)
_TIER_UNBEKANNT = 0
_TIER_GESPERRT = -1000   # Social Media — wird zusätzlich hart herausgefiltert

_AMTLICH_DOMAINS = frozenset({
    # kba-online.de: amtliche KBA-Rückrufdatenbank (Final-Stabilization) — der
    # Teilstring "kba.de" trifft diese Domain nicht.
    "kba.de", "kba-online.de", "tuev-sued.de", "tuvsud.com", "tuev-nord.de", "tuv.com",
    "tuev-rheinland.de", "dekra.de", "dekra-akademie.de",
})


def ist_amtliche_quelle(url: str) -> bool:
    """Zweifelsfrei amtlich/behördlich (KBA/TÜV/DEKRA) — dieselbe, bestehende
    Liste wie in `score_domain()`, hier als eigener, direkt prüfbarer
    Baustein (Identity-Hardening: Single-Primary-Source-Pfad in
    app/technical_research.py darf NUR amtliche ODER sicher erkannte
    Herstellerquellen zulassen, kein genereller Score-Schwellenwert, der
    auch ein starkes Fachmedium/Testportal durchließe)."""
    domain = _domain_von(url)
    return bool(domain) and _enthaelt_domain(domain, _AMTLICH_DOMAINS)


_FACHMEDIEN_DOMAINS = frozenset({
    "adac.de", "auto-motor-und-sport.de", "ams-testcenter.de", "autobild.de",
})
_TECHNIK_DOMAINS = frozenset({
    "bosch.de", "bosch-mobility.com", "bosch-presse.de", "hella.com",
    "de.hella.com", "boschcarservice.com",
})
_MARKTPLATZ_DOMAINS = frozenset({
    "mobile.de", "autoscout24", "autouncle", "kleinanzeigen.de",
})

# Generische Sammler-/Classic-/Auktionsportale (§19) — nur als zusätzliche Discovery-
# Domain-Gruppe für die Rare-Vehicle-Ladder, kein Fahrzeug-Hardcoding. Werden NICHT
# in _MARKTPLATZ_DOMAINS geführt, da ihre Preise (Auktionsergebnisse, Sammlerpreise)
# eine andere Aussagekraft haben als ein normaler Gebrauchtwagen-Median.
_CLASSIC_AUKTION_DOMAINS = frozenset({
    "classic-trader.com", "carandclassic.com", "collectingcars.com",
    "classicdriver.com", "bringatrailer.com", "hemmings.com", "classic.com",
})

# Öffentliche Aliase für den Markt-Query-Planner (app/marktrecherche.py, §8/§19) —
# als Liste, weil Tavilys `include_domains` eine geordnete Liste erwartet.
#
# Reliability-Sprint 4 (Nachbesserung, empirisch per direktem Tavily-Aufruf
# gefunden): Tavily validiert `include_domains` inzwischen auf eine gültige TLD
# ("Domains must have a valid suffix") — die BARE-Namen "autoscout24"/"autouncle"
# aus `_MARKTPLATZ_DOMAINS` (dort bewusst ohne TLD, für die _enthaelt_domain-
# Teilstring-Klassifikation über alle Länder-TLDs hinweg) sind für den API-
# Parameter selbst UNGÜLTIG. In der Mischung mit gültigen Domains (kleinanzeigen.de/
# mobile.de) wurden sie bisher stillschweigend ignoriert (Tavily akzeptiert die
# Anfrage trotzdem) — das hat die zwei Portal-/Fenster-Suchstufen faktisch auf nur
# 2 statt 4 Portale reduziert, ein Mitverursacher der BMW-320d-Domain-Diversitäts-
# Lücke (nur kleinanzeigen.de erreichte "genug" akzeptierte Punkte). Eigene,
# TLD-vollständige Liste NUR für `include_domains` — die Klassifikation
# (_MARKTPLATZ_DOMAINS, Teilstring-Match) bleibt unverändert.
_MARKTPLATZ_DOMAINS_MIT_TLD = ("mobile.de", "autoscout24.de", "autouncle.de", "kleinanzeigen.de")
MARKTPLATZ_DOMAINS = sorted(_MARKTPLATZ_DOMAINS_MIT_TLD)
CLASSIC_AUKTION_DOMAINS = sorted(_CLASSIC_AUKTION_DOMAINS)
_NACHSCHLAGEWERK_DOMAINS = frozenset({"wikipedia.org"})
_COMMUNITY_DOMAINS = frozenset({
    "motor-talk.de", "reddit.com",
})
_NACHRICHTEN_DOMAINS = frozenset({
    "spiegel.de", "faz.net", "sueddeutsche.de", "zeit.de", "tagesschau.de",
    "ndr.de", "focus.de", "n-tv.de", "welt.de",
})

# Herstellerseiten lassen sich nicht per fixer Domain-Liste abbilden (jede
# Marke hat ihre eigene) — stattdessen wird geprüft, ob der Markenname als
# Wortbestandteil im Domainnamen vorkommt (z.B. "bmw.de", "mercedes-benz.de",
# "volkswagen.de", "audi.de"). Deckt automatisch auch Ländervarianten ab
# (z.B. "bmw.at", "vw.co.uk").
_HERSTELLER_MARKEN = frozenset({
    "bmw", "mercedes-benz", "mercedes", "audi", "volkswagen", "vw", "opel",
    "toyota", "honda", "hyundai", "kia", "seat", "skoda", "škoda", "peugeot",
    "renault", "fiat", "volvo", "tesla", "porsche", "mazda", "subaru", "ford",
    "citroen", "citroën", "mini", "jaguar", "landrover", "land-rover", "jeep",
    "dacia", "smart", "cupra", "alfaromeo", "alfa-romeo", "suzuki", "mitsubishi",
})
# Bewusst NICHT ergänzt um jede fehlende Marke (z.B. "lexus") -- das wäre
# genau der Ansatz, den `test_identity_manufacturer_source.py` (Package A,
# "Generic Identity") explizit verwirft: eine geschlossene Liste lässt sich
# nie vollständig halten. Für die IDENTITÄTS-Primärquelle löst
# `_marke_eigene_domain()` (app/technical_research.py) das bereits generisch
# über die angefragte Zielmarke, ohne Listenerweiterung. `score_domain()`
# hier bleibt für die marke-AGNOSTISCHEN Kategorien (schwachstelle/wartung/
# marktpreise) bewusst bei der geschlossenen Liste -- siehe
# `_HERSTELLER_PRESSEDOMAINS` unten für den einzig zusätzlichen, explizit
# belegten Fall (eigenständig benannte Presse-Domain, kein Listen-Fix).

# F17 (RC-F-Ursachenanalyse, 2026-10-25): eigenständig benannte, vom Hersteller
# selbst betriebene Presse-/Newsroom-Domains lassen sich NICHT über das
# PSL-Label ableiten ("toyota-media.de" statt "toyota.de") -- PSL/Markenname-
# Abgleich allein beweist bei solchen Domains nichts. Keine pauschale Regel
# ("Markenname kommt im Domainnamen vor"), sondern eine explizite, einzeln zu
# belegende Zuordnung -- dieselbe Sorgfaltspflicht wie bei `_AMTLICH_DOMAINS`
# oben (ein Eintrag braucht einen nachvollziehbaren, konkreten Beleg, keine
# Vermutung). Wird sowohl von `_ist_herstellerseite()` hier als auch von
# `app.technical_research._marke_eigene_domain()` genutzt -- EINE Quelle für
# diese Zuordnung, keine zweite, abweichende Liste.
_HERSTELLER_PRESSEDOMAINS: dict[str, frozenset[str]] = {
    # Offizielles deutsches Presseportal von Toyota Deutschland GmbH (fuehrt
    # auch Lexus-Pressemitteilungen) -- belegt am real abrufbaren Pressetext
    # vom 01.12.2016 ("Lexus RC F, 5,0-Liter-V8, 477 PS, Achtstufen-Sport-
    # Automatik").
    "toyota-media.de": frozenset({"toyota", "lexus"}),
    # F9-Folgefix (RC-F, 2026-10-31): offizielle globale Newsroom-Domain von
    # Toyota Motor Corporation (ICANN-Dot-Brand-Endung ".toyota", registrable
    # domain "global.toyota") -- fuehrt ebenfalls originaere Lexus-Pressetexte,
    # belegt am real abrufbaren Pressetext vom 23.10.2014 ("Lexus Launches
    # All-new 'RC F' High-performance Coupe in Japan", global.toyota/en/
    # detail/4101939, mit eigener "RC F Engine Key Specifications"-Tabelle:
    # Motorcode 2UR-GSE, 4.968 ccm, 351 kW/477 PS, Rear-wheel drive). Der
    # generische Dot-Brand-Abgleich in `_marke_eigene_domain()` (app/
    # technical_research.py) erkennt diese Endung bereits fuer die Anfrage-
    # marke "Toyota" selbst -- fuer die Submarke "Lexus" (kein eigenes
    # ".lexus") bleibt dieselbe, bereits bestehende explizite Zuordnung wie
    # bei "toyota-media.de" noetig, keine zweite, abweichende Regel.
    #
    # Herstellervertrauen-Folgeauftrag (2026-10-31, zurueckgenommen): ein
    # zwischenzeitlich hier gefuehrtes `fremder_absatzmarkt`-Domainfeld
    # generalisierte den Geltungsbereich EINES Artikels (Dateline "Tokyo",
    # "went on sale today in Japan") faelschlich auf die GESAMTE Domain --
    # ein synthetischer Gegentest zeigte real, dass dadurch auch ein
    # ausdrücklich fuer Deutschland/EU gueltiger Text auf DERSELBEN Domain
    # mitgedeckelt worden waere. Diese Domain bleibt daher wieder ein reines
    # Markenfaktum (wie "toyota-media.de"); die Markt-/Geltungsbereichsfrage
    # wird jetzt DOKUMENTBEZOGEN in `_identitaets_claims()`
    # (`_fremdmarkt_spannen()`, app/technical_research.py) geprueft, nicht
    # mehr domainweit.
    "global.toyota": frozenset({"toyota", "lexus"}),
    # KCR-06 (Golf VII 1.4 TSI 125 PS, 2026-12-06): offizieller Newsroom der
    # Volkswagen AG. Beleg am real abgerufenen Pressetext vom 24.02.2017
    # ("Update des Bestsellers im Handel - Volkswagen startet Markteinfuehrung
    # des neuen Golf"): Seitenmetadaten "Der Volkswagen Newsroom ist ein Angebot
    # der Volkswagen AG fuer Journalisten ...", Publisher "Volkswagen AG",
    # Medienkontakt Corporate Communications Wolfsburg. Das PSL-Label
    # "volkswagen-newsroom" entspricht nicht dem Markenlabel, deshalb (wie
    # "toyota-media.de") die explizite, belegte Zuordnung.
    "volkswagen-newsroom.com": frozenset({"volkswagen"}),
}


def _pressedomain_gehoert_marke(domain_oder_url: str, marke_norm: str) -> bool:
    """Prüft `_HERSTELLER_PRESSEDOMAINS` für eine BESTIMMTE, normalisierte
    Marke -- genutzt von `_marke_eigene_domain()` (Identitäts-Primärquellenpfad),
    damit beide Stellen dieselbe, einzige Zuordnung lesen statt einer zweiten,
    abweichenden Liste."""
    marken = _HERSTELLER_PRESSEDOMAINS.get(registrable_domain(domain_oder_url), frozenset())
    return marke_norm in marken


# Nur für einen einzelnen Markennamen innerhalb von `_marke_eigene_domain()` --
# bewusst NICHT dasselbe Symbol wie `app.technical_research._norm()` (27
# Aufrufstellen dort, allgemeiner Text-Normalisierer): dieselbe einfache Regel
# (Kleinschreibung, Umlaute transliteriert, nur Buchstaben/Ziffern), hier lokal
# gehalten, damit `app/web_search.py` NICHT von `app/technical_research.py`
# importieren muss (das wäre zirkulär, da `technical_research.py` bereits von
# hier importiert, s. Modul-Importblock dort).
_MARKENLABEL_UMLAUTE = str.maketrans({"ä": "a", "ö": "o", "ü": "u", "ß": "ss",
                                      "Ä": "a", "Ö": "o", "Ü": "u"})


def _markenlabel(marke: str) -> str:
    return re.sub(r"[^a-z0-9]", "", marke.translate(_MARKENLABEL_UMLAUTE).lower())


# ENFAL-Produktionsbefund (01.11.2026, L4): `_qualitaets_label()` kannte diese
# Erkennung bisher NICHT -- lexus.ch erschien deshalb als "Sonstige Quelle"
# statt "Hersteller", obwohl dieselbe Marke+Domain-Zuordnung für die
# IDENTITÄTS-Vertrauensschwelle (`_score_domain_fuer_marke()`,
# app/technical_research.py) bereits korrekt griff -- zwei unterschiedliche
# Antworten auf dieselbe Frage. Diese Funktion (unverändert aus
# `app.technical_research._marke_eigene_domain()` übernommen, dort jetzt nur
# noch re-importiert) macht beide Stellen konsistent, OHNE die geschlossene
# `_HERSTELLER_MARKEN`-Liste zu erweitern (§ Auftrag: keine neue Markenliste).
def _marke_eigene_domain(url_oder_domain: str, marke: str | None) -> bool:
    """Generische, markengebundene Erkennung über die Public-Suffix-bewusste
    registrierbare Domain: deren Kern-Label (oder, bei ICANN-Dot-Brand-
    Endungen wie ".toyota", die TLD selbst) muss dem normalisierten
    Zielmarkennamen exakt entsprechen. Subdomains sind frei (Media-/Press-/
    Newsroom-/Länder-Subdomains der echten Herstellerdomain zählen
    automatisch mit) -- siehe `app.technical_research._marke_eigene_domain()`
    für die ausführliche Begründung samt Beispielen; EINE Logik, hier
    gehalten, dort re-importiert."""
    if not url_oder_domain or not marke:
        return False
    marke_norm = _markenlabel(marke)
    if not marke_norm:
        return False
    teile = _psl_teile(url_oder_domain)
    if teile.domain and _markenlabel(teile.domain) == marke_norm:
        return True
    if teile.suffix and _markenlabel(teile.suffix) == marke_norm:
        return True
    return _pressedomain_gehoert_marke(url_oder_domain, marke_norm)


# §9: Informations-/Ratgeber-/Nachschlage-Seiten sind KEINE konkreten Vergleichs-
# inserate. Ihre Preisangaben (Baujahr-Preistabellen, Steuer-/Ratgeber-Seiten,
# Konfiguratoren) dürfen NICHT in den Marktmedian einfließen — höchstens als
# Hintergrundquelle. fahrzeugschein.de ist der im Sprint konkret genannte Fall.
_INFO_NONMARKET_DOMAINS = frozenset({
    "fahrzeugschein.de", "kfz-steuer.de", "steuerklassen.com",
    "carwow.de", "carwow.co.uk", "adac.de",
})


def _domain_von(url: str) -> str:
    """Extrahiert den Domainnamen (ohne 'www.') aus einer URL."""
    try:
        netloc = urlparse(url).netloc.lower()
    except Exception:
        return ""
    return netloc[4:] if netloc.startswith("www.") else netloc


# Identity-Hardening (Lexus-RC-F-Forensik, Folgeauftrag): Public-Suffix-bewusste
# Domain-Zerlegung statt naivem `split(".")[0]`. Ein naiver Split behandelt
# "lexus.co.uk" fälschlich als Kern "lexus"+Rest "co" (zufällig richtig) aber
# "fanblog.co.uk" als Kern "fanblog" (richtig) UND könnte bei anderen Mehrteil-
# TLDs (`.com.au` u.ä.) beliebig danebenliegen — die Grenze zwischen "Label" und
# "TLD" ist nicht an der ersten Punktstelle, sondern an der Public-Suffix-Liste
# erkennbar. `suffix_list_urls=()` + `cache_dir=None`: GARANTIERT kein Netzwerk-
# zugriff zur Laufzeit — nutzt ausschließlich den in `tldextract` gebündelten
# PSL-Snapshot (`fallback_to_snapshot=True`, hier explizit statt nur per Default).
_PSL = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None, fallback_to_snapshot=True)


def _psl_teile(url_oder_domain: str):
    """(subdomain, registrable_label, suffix) — Public-Suffix-bewusst, offline.
    Leere Strings bei nicht auflösbarer/ungültiger Eingabe (kein Crash)."""
    try:
        return _PSL(url_oder_domain or "")
    except Exception:
        return _PSL("")


def registrable_domain(url: str) -> str:
    """Die registrierbare Domain (Label + Suffix, OHNE Subdomain) — z.B.
    "media.lexus.co.uk" -> "lexus.co.uk". Fällt auf `_domain_von()` zurück,
    wenn die PSL-Zerlegung kein Label/Suffix liefert (z.B. reine IP-Adresse)."""
    teile = _psl_teile(url)
    if teile.domain and teile.suffix:
        return f"{teile.domain}.{teile.suffix}"
    return _domain_von(url)


def ist_info_domain(url: str) -> bool:
    """True für Informations-/Ratgeber-/Nachschlage-Seiten, deren Preisangaben NICHT
    als konkrete Marktbeobachtung (Median-Datenpunkt) zählen dürfen (§9). Marktplätze
    (mobile.de, autoscout24, autouncle) sind bewusst NICHT enthalten."""
    domain = _domain_von(url)
    if not domain:
        return False
    return (_enthaelt_domain(domain, _INFO_NONMARKET_DOMAINS)
            or _enthaelt_domain(domain, _NACHSCHLAGEWERK_DOMAINS))


# ============================================================================
# Einzelinserat- vs. Kategorie-/Suchseiten-Erkennung (Reliability-Sprint 3, §10-§13)
# ============================================================================
#
# Tavily liefert Discovery-Treffer — häufig darunter Kategorie-/Suchergebnis-Seiten
# ("Opel Insignia gebraucht kaufen — AutoScout24"), die viele Fahrzeuge/Preise in
# EINEM Snippet mischen. Ein solches Snippet darf zwar als Recherche-/Hintergrund-
# quelle dienen, aber NICHT als eigenständiges "Vergleichsfahrzeug" gezählt werden —
# das würde Rauschen als Marktbeobachtung tarnen und künstlich Quellenvielfalt/HIGH
# erzeugen. Portalspezifische URL-Muster für konkrete Einzelinserate (empirisch aus
# echten Tavily-Treffern kalibriert, siehe scripts/diagnose_recherche.py).
_EINZELINSERAT_URL_MUSTER = (
    re.compile(r"mobile\.de/(?:fahrzeuge/details|auto)[/.].*[?&/]id=?\d+", re.I),
    re.compile(r"mobile\.de/.+-\d{9,}\.html", re.I),
    re.compile(r"autoscout24\.[a-z.]+/angebote/[^/?]+-\d+", re.I),
    re.compile(r"(?:kleinanzeigen|ebay-kleinanzeigen)\.de/s-anzeige/[^/]+/\d+", re.I),
    # AutoUncle-Detailseiten liegen real unter /de/d/<id>-<slug> (Reliability-
    # Sprint 4, empirisch per scripts/diagnose_provider_matrix.py verifiziert) —
    # die alte /car-<id>|/bil-<id>|/fahrzeug-<id>-Annahme traf das reale Format nicht.
    re.compile(r"autouncle\.[a-z.]+/.+/(?:bil-|car-|fahrzeug-|d/)\d+", re.I),
    re.compile(r"/(?:fahrzeug|angebot|inserat|listing|vehicle)[-_/][\w-]*\d{5,}", re.I),
)

# Kategorie-/Such-/Filterseiten: Domain-Root, Listen-Pfade oder Filter-Query-Parameter
# — liefern viele Fahrzeuge gemischt in einem Treffer, sind aber KEIN Einzelinserat.
_KATEGORIESEITE_URL_MUSTER = (
    re.compile(r"^/?(?:de/)?(?:gebrauchtwagen|marktplatz|fahrzeugsuche|search|angebote)/?$", re.I),
    re.compile(r"[?&](?:makeModelVariant|fromsearch|damageUnrepaired|sort)=", re.I),
)

# Generischer Kategorieseiten-Titel: "<Marke> <Modell> gebraucht kaufen — <Domain>"
# ohne konkreten Preis-/km-/EZ-Token im Titel selbst.
_KATEGORIE_TITEL_MUSTER = re.compile(
    r"gebraucht(?:wagen)?\s+kaufen\b|gebrauchtwagen\s+angebote\b|—\s*(?:auto\s?scout24|mobile\.de)",
    re.I,
)

# ── Domain-unabhängige Kategorie-/Suchseiten-Erkennung (Reliability-Sprint 4,
# §Phase 1) ───────────────────────────────────────────────────────────────────
# Der Nutzerbefund (12gebrauchtwagen.de u.ä.) zeigt: Kategorie-/Filter-/Ratgeber-
# seiten sind NICHT auf die vier festen `_MARKTPLATZ_DOMAINS` beschränkt. Statt
# eine feste Domain-Sperrliste zu pflegen ("gesamte Domain pauschal sperren" —
# ausdrücklich NICHT gewollt), wird der Seitentyp anhand generischer Pfad-/Query-
# Signale erkannt, die für JEDE Domain gelten. Eine URL mit einer langen
# ID-artigen Ziffernfolge (>=6 Ziffern) gilt als potenzielle Detailseite und wird
# NICHT pauschal als Kategorie eingestuft (konservativ: im Zweifel keine
# Kategorie-Aussage treffen, siehe ist_generische_suchseite-Docstring).
_GENERISCHE_KATEGORIE_PFAD = re.compile(
    r"/(?:gebrauchtwagen(?:-kaufen|-angebote)?|kraftstoff|marken?|marken-modelle|"
    r"modelle?|hersteller|liste|angebote|ratgeber|vergleich|preise|preisuebersicht|"
    r"test(?:bericht)?e?|krankheiten|probleme)(?:/|$|\?)",
    re.I,
)
_GENERISCHE_KATEGORIE_QUERY = re.compile(r"[?&](?:marke|modell|make|model|sort|page)=", re.I)
# Eine >=6-stellige Ziffernfolge im Pfad ist ein starkes Signal für eine konkrete
# Einzelseite (Listing-/Anzeigen-ID, Artikel-ID) — dann NICHT als Kategorie werten,
# selbst wenn ein generisches Pfadwort ebenfalls vorkommt.
_HAT_LANGE_ID = re.compile(r"[-/]\d{6,}(?:[-/]|$)")

# Empirisch belegte reine Aggregator-Domains (Reliability-Sprint 4,
# scripts/diagnose_provider_matrix.py): ALLE bisher beobachteten URLs dieser
# Domain(s) sind Modell-/Motor-/Filter-Suchseiten der Form "/auto/<marke>/
# <modell>[/<filter>]" OHNE jede Einzelinserat-ID — z.B.
# 12gebrauchtwagen.de/auto/bmw/3er, .../auto/bmw/3er/kombi, .../auto/bmw/3er/y-2020.
# KEIN pauschales Domain-Verbot (die Domain bleibt volle Discovery-/Hintergrund-
# quelle) — nur die Klassifikation "das ist keine Einzelbeobachtung" ist hier
# domain-gestützt, weil die generischen Pfad-Muster (s.o.) das reale Format
# dieser konkreten Seite nicht zuverlässig treffen (kein festes Schlüsselwort wie
# 'kraftstoff'/'gebrauchtwagen' im Pfad, sondern freie Marke/Modell-Segmente).
_BEKANNTE_AGGREGATOR_DOMAINS = frozenset({"12gebrauchtwagen.de"})


def ist_generische_suchseite(url: str, title: str | None = None) -> bool:
    """Domain-UNABHÄNGIGE Erkennung einer Kategorie-/Such-/Filter-/Ratgeberseite
    (§Phase 1). Ergänzt `ist_kategorieseite` (die nur die vier bekannten
    Marktplätze abdeckt) um generische Pfad-/Query-/Titel-Signale, die auf JEDER
    Domain gelten — z.B. 12gebrauchtwagen.de/kraftstoff/diesel/opel/insignia oder
    zweispurig.at/opel-insignia/gebrauchtwagen/liste?marke=48&modell=800.

    Konservativ: eine URL mit einer langen (>=6-stelligen) ID-Ziffernfolge im Pfad
    gilt als potenzielle Detailseite und wird NICHT als Kategorie eingestuft, auch
    wenn ein generisches Pfadwort vorkommt — im Zweifel keine Kategorie-Aussage
    treffen (bleibt dann `source_type="unknown"`, siehe marktvergleich.py)."""
    if not url:
        return False
    domain = _domain_von(url)
    try:
        pfad_und_query = url.split(domain, 1)[1] if domain else url
    except IndexError:
        pfad_und_query = url
    if _HAT_LANGE_ID.search(pfad_und_query):
        return False
    if domain and _enthaelt_domain(domain, _BEKANNTE_AGGREGATOR_DOMAINS):
        return True
    if _GENERISCHE_KATEGORIE_PFAD.search(pfad_und_query) or _GENERISCHE_KATEGORIE_QUERY.search(pfad_und_query):
        return True
    if title and _KATEGORIE_TITEL_MUSTER.search(title) and not re.search(r"\d[.,]?\d{3}\s*(?:€|eur|km)", title, re.I):
        return True
    return False


def ist_marktplatz_domain(url: str) -> bool:
    """True, wenn die URL zu einem der bekannten echten Fahrzeugmarktplätze gehört
    (mobile.de, autoscout24, autouncle, kleinanzeigen.de — inkl. Subdomains und
    Länder-TLDs).

    Fachlicher Unterschied zu einer beliebigen Domain (Marktanalyse-Sprint §3): eine
    SUCHERGEBNIS-Seite eines echten Marktplatzes listet einzelne, real inserierte
    Fahrzeugkarten. Eine Kategorie-/Filterseite einer Aggregator-/Ratgeberdomain
    (12gebrauchtwagen.de u.ä.) zeigt dagegen aufbereitete Sammelangaben ohne einzeln
    geprüfte Inserate. Nur der erste Fall darf einzelne Marktbeobachtungen liefern.

    §Source-Policy: Eine ausdrücklich für die Marktpreisbildung FREIGEGEBENE Quelle
    zählt hier ebenfalls als Marktplatz. Ohne das blieben Freigabeliste und
    Seitenklassifikation zwei getrennte Listen — eine in einer späteren Etappe neu
    qualifizierte Quelle wäre zwar "erlaubt", würde aber als Aggregator-/
    Kategorieseite (source_type="category") eingestuft und damit weiterhin aus der
    Preisstatistik gefiltert. Im Production-Default ist die Freigabeliste leer;
    dort ändert diese Regel nichts.
    """
    domain = _domain_von(url)
    if not domain:
        return False
    return (_enthaelt_domain(domain, _ALLOWED_MARKET_SOURCES)
            or _enthaelt_domain(domain, _MARKTPLATZ_DOMAINS))


# ── §Source-Policy: Freigabe fuer die automatische Marktpreisbildung ─────────
# Technisch erreichbar ist nicht dasselbe wie freigegeben. Eine Quelle darf nur
# dann automatisiert Median, Marktspanne und Marktabdeckung tragen, wenn sie
# ausdruecklich freigegeben wurde. Alle uebrigen bleiben auffindbar und
# diagnostisch sichtbar — nur eben nicht preisbildend.
#
# ALLOWLIST, nicht Blocklist (Etappe-1-Abschluss): Frueher stand hier eine Liste
# GESPERRTER Domains; alles andere galt implizit als erlaubt. Damit haette jede
# neue oder unbekannte Marktplatz-Domain automatisch den Marktpreis bestimmt,
# ohne je qualifiziert worden zu sein. Der Default ist deshalb umgekehrt: LEER.
#
# WICHTIG: Das ist eine PRODUKT-/FREIGABE-Entscheidung, keine Rechtsbewertung und
# keine Qualitaetsaussage ueber die Inserate. Die Ablehnung wird im Marktvergleich
# bewusst getrennt begruendet und nicht mit "falsches Modell", "ungeeignetes
# Fahrzeug" oder "schlechte Datenqualitaet" vermischt.
#
# Konfiguration: app/config.ALLOWED_MARKET_SOURCES (Env
# AUTO_KI_ALLOWED_MARKET_SOURCES). Zentral genau hier ausgewertet, damit kein
# verstreutes `if "..." in url` durch die Pipeline wandert.
_ALLOWED_MARKET_SOURCES: frozenset[str] = ALLOWED_MARKET_SOURCES

# Begruendungstext fuer den Marktvergleich — eine Stelle, ein Wortlaut.
SOURCE_POLICY_GRUND = "Quelle für automatische Marktpreisbildung nicht freigegeben"


def erlaubte_marktquellen() -> frozenset[str]:
    """Aktuell fuer die automatische Marktpreisbildung freigegebene Domains."""
    return _ALLOWED_MARKET_SOURCES


# ── Abrufsperre fuer Fahrzeugmarktplaetze (VerkaufsCheck RC1) ────────────────
# Produktentscheidung: ENFAL liest Fahrzeugboersen NICHT automatisiert aus. Die
# offiziellen Such-APIs (mobile.de, AutoScout24) wurden angefragt und sind
# wirtschaftlich nicht tragbar; eine Suchmaschine ist kein Ersatz dafuer.
#
# Root Cause (Audit 2026-09-22): Die Source-Allowlist oben sperrte nur die
# PREISBILDUNG. Abgerufen wurden die Portale trotzdem, und zwar gezielt:
# marktrecherche.baue_deep_queries schickte Tavily `include_domains` =
# mobile.de/autoscout24.de/autouncle.de/kleinanzeigen.de mit `raw_content`
# (voller Seiteninhalt), die Extract-Nachladung holte fehlende Inhalte nach, und
# die allgemeinen Preisqueries lieferten dieselben Portale als Quellenchips aus.
#
# Die Sperre sitzt deshalb am einzigen Nadeloehr aller Websuchen
# (`_tavily_search_intern` + `hole_raw_content`) und gilt fuer JEDEN Pfad:
#   * Portale werden aus `include_domains` entfernt; bleibt nichts uebrig,
#     entfaellt der Call ganz (kostet dann auch keinen Credit),
#   * ohne Positivliste stehen sie in `exclude_domains`,
#   * was trotzdem zurueckkommt (Subdomain, Laender-TLD), wird verworfen,
#   * Extract laedt ihre Seiten nie nach.
# Die Freigabeliste AUTO_KI_ALLOWED_MARKET_SOURCES hebt diese Sperre NICHT auf:
# eine lizenzierte Marktquelle gehoert hinter einen eigenen API-Adapter
# (vgl. app/mobile_de_provider.py), nicht in eine Websuche.
_ABRUF_GESPERRT: frozenset[str] = frozenset({
    "mobile.de", "autoscout24", "autouncle", "kleinanzeigen.de",
    "ebay-kleinanzeigen.de", "12gebrauchtwagen.de", "heycar.de", "autohero.com",
    "pkw.de", *_CLASSIC_AUKTION_DOMAINS,
})
# Tavily verlangt Domains mit gueltiger TLD (siehe _MARKTPLATZ_DOMAINS_MIT_TLD).
ABRUF_GESPERRT_TAVILY: list[str] = sorted({
    "mobile.de", "suchen.mobile.de",
    "autoscout24.de", "autoscout24.at", "autoscout24.ch", "autoscout24.com",
    "autoscout24.it", "autoscout24.fr", "autoscout24.nl", "autoscout24.be",
    "autouncle.de", "autouncle.at", "autouncle.ch", "autouncle.com",
    "kleinanzeigen.de", "ebay-kleinanzeigen.de", "12gebrauchtwagen.de",
    "heycar.de", "autohero.com", "pkw.de", *_CLASSIC_AUKTION_DOMAINS,
})


def ist_abruf_gesperrt(url_oder_domain: str | None) -> bool:
    """True, wenn die URL/Domain zu einem gesperrten Fahrzeugmarktplatz gehoert.

    Anders als `_enthaelt_domain` (Teilstring) wird hier auf Domain-Grenzen
    geprueft: "automobile.de" ist nicht "mobile.de". Eintraege ohne Punkt
    ("autoscout24") treffen ein ganzes Label, also jede Laender-TLD.
    """
    roh = (url_oder_domain or "").strip().lower()
    if not roh:
        return False
    if "/" in roh:
        domain = _domain_von(roh if "://" in roh else "https://" + roh)
    else:
        domain = roh[4:] if roh.startswith("www.") else roh
    if not domain:
        return False
    labels = domain.split(".")
    for ausnahme in _ABRUF_SPERRE_AUSNAHME:      # nur Test-/Replay-Harnesse
        if domain == ausnahme or domain.endswith("." + ausnahme):
            return False
    for eintrag in _ABRUF_GESPERRT:
        if "." in eintrag:
            if domain == eintrag or domain.endswith("." + eintrag):
                return True
        elif eintrag in labels:
            return True
    return False


def ohne_gesperrte_quellen(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Verwirft Treffer gesperrter Marktplaetze (letzte Sicherung nach dem Abruf)."""
    return [r for r in results or [] if not ist_abruf_gesperrt(r.get("url"))]


# Test-/Replay-Ausnahme, exakt wie `setze_marktquellen_freigabe` fuer die
# Source-Policy: mehrere Engine-Tests und die historischen Diagnose-Mitschnitte
# bestehen aus echten Portalseiten (Kartensegmentierung, Extract-Fallback,
# Teilausfaelle). Sie pruefen die AUSWERTUNG dieser Seiten, nicht die Frage, ob
# ENFAL sie abrufen darf. Produktionscode ruft das hier nie auf; ohne diesen
# Aufruf bleibt die Sperre vollstaendig.
_ABRUF_SPERRE_AUSNAHME: frozenset[str] = frozenset()


def setze_abruf_sperre_ausnahme(domains) -> frozenset[str]:
    """NUR fuer Test-/Replay-Harnesse. Gibt die vorherige Ausnahmeliste zurueck."""
    global _ABRUF_SPERRE_AUSNAHME
    vorher = _ABRUF_SPERRE_AUSNAHME
    _ABRUF_SPERRE_AUSNAHME = frozenset(
        str(d).strip().lower() for d in (domains or ()) if str(d).strip())
    return vorher


def setze_marktquellen_freigabe(domains) -> frozenset[str]:
    """Setzt die Freigabeliste und gibt die VORHERIGE zurueck.

    Ausschliesslich fuer Test- und Replay-Harnesse gedacht (siehe
    `marktquellen_freigabe`). Produktionscode konfiguriert ueber
    AUTO_KI_ALLOWED_MARKET_SOURCES und ruft dies nie auf.
    """
    global _ALLOWED_MARKET_SOURCES
    vorher = _ALLOWED_MARKET_SOURCES
    _ALLOWED_MARKET_SOURCES = frozenset(
        str(d).strip().lower() for d in (domains or ()) if str(d).strip())
    return vorher


@contextmanager
def marktquellen_freigabe(domains):
    """Kontextmanager fuer Tests/Replays: gibt `domains` NUR innerhalb des Blocks
    frei und stellt danach den vorherigen Zustand wieder her.

    Damit koennen historische Replays (deren Mitschnitte reale Domains enthalten)
    weiter als Regressionstest der ANALYSE-ENGINE dienen, ohne dass im
    Produktionscode eine reale Quelle freigeschaltet wird. Eine so erzeugte
    Freigabe belegt ausdruecklich KEINE produktive Qualifikation der Quelle.
    """
    vorher = setze_marktquellen_freigabe(domains)
    try:
        yield
    finally:
        setze_marktquellen_freigabe(vorher)


def darf_preisbildend_sein(url: str) -> bool:
    """Darf ein Treffer dieser Domain in den finalen Preis-Pool einfliessen?

    True NUR fuer ausdruecklich freigegebene Quellen. Unbekannte Domains sind
    damit per Default nicht preisbildend — ueber die fachliche Eignung eines
    freigegebenen Treffers entscheiden danach weiterhin die Pruefungen im
    Marktvergleich.
    """
    if not _ALLOWED_MARKET_SOURCES:
        return False
    domain = _domain_von(url)
    return bool(domain) and _enthaelt_domain(domain, _ALLOWED_MARKET_SOURCES)


def ist_einzelinserat(url: str, title: str | None = None) -> bool:
    """True für eine URL, die strukturell auf EIN konkretes Fahrzeuginserat zeigt
    (§11). False für Kategorie-/Such-/Info-Seiten oder wenn unklar (konservativ:
    im Zweifel KEIN Einzelinserat — zählt dann nicht Richtung HIGH, bleibt aber als
    Hintergrundquelle erhalten, siehe marktvergleich.py)."""
    if not url:
        return False
    domain = _domain_von(url)
    if not domain or not _enthaelt_domain(domain, _MARKTPLATZ_DOMAINS):
        # Nur für bekannte Fahrzeugmarktplätze bewertbar — alles andere (Foren,
        # Presseartikel, ...) ist per Definition kein Marktplatz-Einzelinserat.
        return False
    try:
        pfad_und_query = url.split(domain, 1)[1]
    except IndexError:
        pfad_und_query = url
    if any(m.search(pfad_und_query) for m in _KATEGORIESEITE_URL_MUSTER):
        return False
    if title and _KATEGORIE_TITEL_MUSTER.search(title) and not re.search(r"\d[.,]?\d{3}\s*(?:€|eur|km)", title, re.I):
        return False
    return any(m.search(url) for m in _EINZELINSERAT_URL_MUSTER)


def ist_kategorieseite(url: str, title: str | None = None) -> bool:
    """True für eine erkennbare Kategorie-/Such-/Übersichts-/Ratgeberseite (§Phase 1)
    — Gegenstück zu `ist_einzelinserat`. Deckt sowohl die vier bekannten Marktplätze
    (marktplatzspezifische URL-/Titel-Muster) als auch JEDE ANDERE Domain ab
    (generische, domain-unabhängige Signale via `ist_generische_suchseite` — §Phase
    1: "keine Domain pauschal sperren, aber Seitentyp klassifizieren")."""
    if not url:
        return False
    if ist_generische_suchseite(url, title):
        return True
    domain = _domain_von(url)
    if not domain or not _enthaelt_domain(domain, _MARKTPLATZ_DOMAINS):
        return False
    if ist_einzelinserat(url, title):
        return False
    try:
        pfad_und_query = url.split(domain, 1)[1]
    except IndexError:
        pfad_und_query = url
    if any(m.search(pfad_und_query) for m in _KATEGORIESEITE_URL_MUSTER):
        return True
    if title and _KATEGORIE_TITEL_MUSTER.search(title):
        return True
    return False


def _ist_herstellerseite(domain: str) -> bool:
    """Prüft ob eine Domain zu einer bekannten Automarke gehört (z.B. bmw.de,
    media.bmw.com, newsroom.lexus.eu).

    F17-Fix (RC-F-Ursachenanalyse, 2026-10-25): der frühere naive
    `domain.split(".")[0]`-Vergleich hatte zwei reale Fehlrichtungen:
      * er erkannte eine echte Hersteller-SUBDOMAIN nicht ("newsroom.lexus.eu"
        -> Kern "newsroom", nicht "lexus"), weil er immer das ERSTE Label
        nimmt, unabhängig davon, wo die eigentliche Marken-/Suffixgrenze
        liegt;
      * er hätte umgekehrt eine TÄUSCHENDE Subdomain unter einer FREMDEN
        registrierbaren Domain fälschlich als Hersteller gewertet
        ("toyota.fake-seite.com" -> Kern "toyota"), weil er nie prüfte, ob
        "toyota" wirklich das registrierbare Label ist oder nur eine
        beliebige Subdomain.
    Beides löst dieselbe PSL-basierte Zerlegung (`_psl_teile`, bereits an
    anderer Stelle in diesem Modul produktiv genutzt): nur das ECHTE,
    registrierbare Label zählt, nie eine Subdomain und nie der erste
    Punkt-Teil. Ein Markenname im URL-PFAD (nicht in der Domain) war nie
    Teil dieser Prüfung und bleibt es.
    """
    teile = _psl_teile(domain)
    kern = (teile.domain or "").replace("-", "")
    if any(kern == marke.replace("-", "") for marke in _HERSTELLER_MARKEN):
        return True
    # Eigenständig benannte, einzeln belegte Presse-Domain (siehe
    # `_HERSTELLER_PRESSEDOMAINS` oben) -- kein Markenname-im-Domainnamen-
    # Pauschalabgleich, sondern eine explizite, kuratierte Zuordnung.
    return registrable_domain(domain) in _HERSTELLER_PRESSEDOMAINS


def _enthaelt_domain(domain: str, gruppe: frozenset[str]) -> bool:
    """
    Teilstring-Match statt exaktem Vergleich — deckt Subdomains (z.B.
    'suchen.mobile.de' für 'mobile.de') und länderspezifische TLD-Varianten
    (z.B. 'autoscout24.at' für den Kern-Token 'autoscout24') gleichermaßen ab.
    """
    return any(eintrag in domain for eintrag in gruppe)


# ---------- Themen-Kategorien ----------
# Bestimmt, welche Domain-Gruppen für eine Fragestellung zusätzlich geboostet
# werden (z.B. Marktplätze bei Preisfragen, KBA/Hersteller bei Rückrufen).
KATEGORIE_TECHNISCHE_DATEN = "technische_daten"
KATEGORIE_MARKTPREISE      = "marktpreise"
KATEGORIE_RUECKRUFE        = "rueckrufe"
KATEGORIE_SCHWACHSTELLEN   = "schwachstellen"
KATEGORIE_WARTUNG          = "wartung"
KATEGORIE_DIAGNOSE         = "diagnose"

# Kategorie -> zusätzlich geboostete Domain-Gruppen (siehe Anforderung: Quellen
# sollen thematisch passend ausgewählt werden, nicht pauschal gleich behandelt).
_KATEGORIE_BOOST: dict[str, tuple[frozenset[str], ...]] = {
    KATEGORIE_TECHNISCHE_DATEN: (_TECHNIK_DOMAINS,),
    KATEGORIE_MARKTPREISE:      (_MARKTPLATZ_DOMAINS,),
    KATEGORIE_RUECKRUFE:        (_AMTLICH_DOMAINS,),
    KATEGORIE_SCHWACHSTELLEN:   (_FACHMEDIEN_DOMAINS, _COMMUNITY_DOMAINS),
    KATEGORIE_WARTUNG:          (_TECHNIK_DOMAINS,),
    KATEGORIE_DIAGNOSE:         (_TECHNIK_DOMAINS, _FACHMEDIEN_DOMAINS),
}
_KATEGORIE_BOOST_WERT = 15


def score_domain(url: str, kategorie: str | None = None) -> int:
    """Bewertet die Vertrauenswürdigkeit/Offizialität einer Quelle. Höher = besser."""
    domain = _domain_von(url)
    if not domain:
        return _TIER_UNBEKANNT

    if any(sperr in domain for sperr in SOCIAL_MEDIA_AUSSCHLUSS):
        return _TIER_GESPERRT

    if _enthaelt_domain(domain, _AMTLICH_DOMAINS):
        score = _TIER_AMTLICH
    elif _ist_herstellerseite(domain):
        score = _TIER_HERSTELLER
    elif _enthaelt_domain(domain, _FACHMEDIEN_DOMAINS):
        score = _TIER_FACHMEDIEN
    elif _enthaelt_domain(domain, _TECHNIK_DOMAINS):
        score = _TIER_TECHNIK
    elif _enthaelt_domain(domain, _MARKTPLATZ_DOMAINS):
        score = _TIER_MARKTPLATZ
    elif _enthaelt_domain(domain, _NACHSCHLAGEWERK_DOMAINS):
        score = _TIER_NACHSCHLAGEWERK
    elif _enthaelt_domain(domain, _COMMUNITY_DOMAINS):
        score = _TIER_COMMUNITY
    elif _enthaelt_domain(domain, _NACHRICHTEN_DOMAINS):
        score = _TIER_NACHRICHTEN
    else:
        score = _TIER_UNBEKANNT

    if kategorie:
        for gruppe in _KATEGORIE_BOOST.get(kategorie, ()):
            if _enthaelt_domain(domain, gruppe):
                score += _KATEGORIE_BOOST_WERT
                break

    return score


def _normalisiere_url(url: str) -> str:
    """Für Duplikat-Erkennung: ohne Query-String/Fragment/trailing Slash."""
    try:
        p = urlparse(url)
        pfad = p.path.rstrip("/")
        return f"{p.netloc.lower()}{pfad}".removeprefix("www.")
    except Exception:
        return url


# F5: unzulässige Steuerzeichen am Provider-Eingang entfernen. PDF-/Extractor-Text enthält gelegentlich
# Steuerzeichen (real: U+0007 an einer Aufzählungsstelle der Serviceheft-PDF), die sonst unverändert bis in
# sichtbare Fragen, Nachweise und den Bericht wandern. Erhalten bleiben Zeilenumbruch, Wagenrücklauf und Tab
# (Tabellen-/Zeilenstruktur); Vertikal-Tab und Seitenvorschub sind Zeilengrenzen und werden zu "\n". Alle
# anderen C0-/C1-Steuerzeichen und DEL werden durch EIN Leerzeichen ersetzt (Wortgrenzen bleiben) und
# anschließend unmittelbar doppelte Leerzeichen derselben Ersetzung zusammengezogen.
_STEUERZEICHEN = re.compile("[\x00-\x08\x0e-\x1f\x7f-\x9f]+")
_ZEILENGRENZE_STEUER = re.compile("[\x0b\x0c]")


def bereinige_steuerzeichen(text):
    """Entfernt unzulässige Steuerzeichen; `None`/Nicht-Text bleibt unverändert."""
    if not isinstance(text, str) or not text:
        return text
    if text.isprintable() and "\n" not in text:
        return text
    text = _ZEILENGRENZE_STEUER.sub("\n", text)
    return _STEUERZEICHEN.sub(" ", text)


def bereinige_treffer(results):
    """Steuerzeichen aus title/content/raw_content jedes Treffers entfernen (Kopien, Original unverändert)."""
    out = []
    for r in results or []:
        if isinstance(r, dict) and any(isinstance(r.get(k), str) for k in ("title", "content", "raw_content")):
            r = {**r, **{k: bereinige_steuerzeichen(r[k]) for k in ("title", "content", "raw_content")
                         if isinstance(r.get(k), str)}}
        out.append(r)
    return out


def curate_results(
    results: list[dict[str, Any]],
    kategorie: str | None = None,
    max_results: int = 5,
    score_fn: Callable[[str], int] | None = None,
    ausschluss: list | None = None,
) -> list[dict[str, Any]]:
    """
    `score_fn` (optional): kategoriespezifische Bewertung für die SORTIERUNG (Default: `score_domain(url, kategorie)`).
    `ausschluss` (optional, nur Diagnose): erhält je NICHT übernommenem Treffer {"url", "grund"} mit dem tatsächlichen
    Grund dieser Funktion ("social_media", "url_duplikat", "domain_titel_duplikat", "rang_ueber_limit"). Auswahl und
    Reihenfolge bleiben unverändert.
    Zentrale Nachbearbeitung roher Tavily-Treffer für alle vier Flows
    (Chat, Diagnose, Kaufcheck, Verkaufscheck):

      1. Social Media hart herausfiltern (unabhängig von exclude_domains,
         als zweites Sicherheitsnetz — siehe SOCIAL_MEDIA_AUSSCHLUSS)
      2. Exakte URL-Duplikate entfernen
      3. Near-Duplikate entfernen (gleiche Domain + gleicher Titel)
      4. Nach Quellenqualität sortieren (score_domain, thematisch geboostet)
      5. Auf max_results kürzen (Standard 5 — "nicht mehr Quellen als nötig")

    Ändert NICHT den Inhalt (title/content/url) einzelner Treffer — nur
    Auswahl und Reihenfolge.
    """
    if not results:
        return []

    gesehen_urls: set[str] = set()
    gesehen_domain_titel: set[tuple[str, str]] = set()
    bereinigt: list[dict[str, Any]] = []

    def _aus(r, grund):
        if ausschluss is not None:
            # `_id`: Objektkennung des Treffers im Aufrufer (doppelte URLs bleiben unterscheidbar), nur Diagnose.
            ausschluss.append({"url": r.get("url", ""), "grund": grund, "_id": id(r)})

    for r in results:
        url = r.get("url", "")
        domain = _domain_von(url)
        if not domain or any(sperr in domain for sperr in SOCIAL_MEDIA_AUSSCHLUSS):
            _aus(r, "social_media")
            continue

        url_key = _normalisiere_url(url)
        if url_key in gesehen_urls:
            _aus(r, "url_duplikat")
            continue

        titel_key = (domain, (r.get("title") or "").strip().lower())
        if titel_key in gesehen_domain_titel:
            _aus(r, "domain_titel_duplikat")
            continue

        gesehen_urls.add(url_key)
        gesehen_domain_titel.add(titel_key)
        bereinigt.append(r)

    # Stabile Sortierung nach Score (bei Gleichstand bleibt Tavily-Relevanz-
    # Reihenfolge erhalten, da Python sort() stabil ist).
    bereinigt.sort(key=lambda r: (score_fn(r.get("url", "")) if score_fn
                                  else score_domain(r.get("url", ""), kategorie)), reverse=True)

    for r in bereinigt[max_results:]:
        _aus(r, "rang_ueber_limit")
    return bereinigt[:max_results]

# Retry mit Exponential Backoff — nur für transiente Fehler (429 Rate-Limit, 5xx
# Server-Fehler). Andere Fehler (400 ungültige Anfrage, 401 falscher Key etc.)
# werden sofort aufgegeben, ein Retry würde dort ohnehin nie erfolgreich sein.
_MAX_RETRIES = TAVILY_MAX_ATTEMPTS
_BACKOFF_BASIS_S = TAVILY_RETRY_BASE_SECONDS

# Kurzlebiger In-Memory-Cache für IDENTISCHE Suchanfragen (gleicher Query-String +
# Domain-Filter). Fängt den häufigen Fall ab, dass dieselbe Baureihe innerhalb
# kurzer Zeit mehrfach gesucht wird (z.B. mehrere Nutzer fragen zeitnah nach
# demselben Auto, oder eine Folgefrage im selben Gespräch löst dieselbe Query
# erneut aus). TTL bewusst kurz (5 Minuten) — Marktpreise/Web-Inhalte ändern sich
# nicht innerhalb weniger Minuten, Ergebnis bleibt für den Nutzer identisch.
_CACHE_TTL_S = 300.0
_cache: dict[tuple, tuple[float, list[dict]]] = {}


# Query-Version (§Phase 5): bei Änderungen an der Extraktions-/Klassifikations-
# Logik (z.B. neue source_type-Kategorien), die dieselbe Tavily-Antwort anders
# bewerten würden, hochzählen — damit alte Cache-Einträge aus VOR der Änderung
# nicht unbemerkt weiterverwendet werden, obwohl sie heute anders klassifiziert
# würden. Fließt in den Cache-Key ein (siehe _cache_key).
# 3: VerkaufsCheck RC1, Abrufsperre fuer Fahrzeugmarktplaetze.
QUERY_VERSION = 3


def _cache_key(query: str, count: int, include_domains, exclude_domains,
               include_raw_content=False, search_depth: str = "basic") -> tuple:
    return (
        QUERY_VERSION,
        query,
        count,
        tuple(include_domains) if include_domains else None,
        tuple(exclude_domains) if exclude_domains else None,
        bool(include_raw_content),
        search_depth,
    )


async def _tavily_search_intern(
    query: str,
    count: int = 5,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    include_raw_content: bool = False,
    bypass_cache: bool = False,
    search_depth: str = "basic",
) -> tuple[list[dict[str, Any]], bool]:
    """Interner Kern von `tavily_search`/`tavily_search_mit_status` (Reliability-
    Sprint 3, §21/§22). Gibt (ergebnisse, hatte_technischen_fehler) zurück —
    `hatte_technischen_fehler=True` NUR bei echtem Netzwerk-/API-Ausfall (nach
    Ausschöpfen der Retries), NICHT bei einer legitim leeren Trefferliste (200 OK,
    einfach nichts gefunden). Diese Unterscheidung ist die Grundlage für
    `research_status`s technical_failure- vs. data_exhausted-Semantik (§21).

    `bypass_cache=True` (Retry, §22): überspringt NUR das Cache-LESEN — ein frischer
    Request wird ausgeführt und das Ergebnis danach normal gecacht (kommt allen
    späteren, nicht-bypassenden Aufrufern zugute). Verhindert, dass ein Retry exakt
    dieselbe (ggf. dünne) gecachte Antwort wiederverwendet.
    """
    if not TAVILY_API_KEY:
        log.debug("Websuche übersprungen: TAVILY_API_KEY nicht gesetzt.")
        _diagnose_eintrag(query, cache=False, roh=None, nach_filter=0, fehler=True)
        return [], True   # kein API-Key = technischer Ausfall, keine Datenknappheit

    # Social Media grundsätzlich ausschließen (spart Tavily-Ergebnis-Slots für
    # tatsächlich brauchbare Quellen) — zusätzlich zu vom Aufrufer übergebenen
    # Domains, unabhängig davon ob der Aufrufer daran denkt. curate_results()
    # filtert sie zur Sicherheit trotzdem nochmal heraus.
    exclude_domains = list({*(exclude_domains or []), *SOCIAL_MEDIA_AUSSCHLUSS})

    # VerkaufsCheck RC1: Abrufsperre fuer Fahrzeugmarktplaetze (siehe
    # _ABRUF_GESPERRT). Eine Positivliste, die nur aus Portalen bestand, faellt
    # komplett weg: kein Call, kein Credit, kein technischer Fehler.
    if include_domains:
        erlaubt = [d for d in include_domains if not ist_abruf_gesperrt(d)]
        if not erlaubt:
            log.info("Websuche uebersprungen: Positivliste bestand nur aus gesperrten Marktplaetzen.")
            return [], False
        include_domains = erlaubt
    else:
        exclude_domains = sorted({*exclude_domains, *ABRUF_GESPERRT_TAVILY})

    key = _cache_key(query, count, include_domains, exclude_domains, include_raw_content, search_depth)
    if not bypass_cache:
        cached = _cache.get(key)
        if cached is not None and (time.monotonic() - cached[0]) < _CACHE_TTL_S:
            log.debug("provider_event provider=tavily feature=cache status=hit")
            _diagnose_eintrag(query, cache=True, roh=None, nach_filter=len(cached[1]), fehler=False)
            return cached[1], False

    count = max(1, min(int(count), TAVILY_MAX_RESULTS))
    body: dict[str, Any] = {
        "api_key":      TAVILY_API_KEY,
        "query":        query,
        # search_depth: "basic" (1 Credit) ist der Produktions-Default (Sprint-3-
        # Messung: advanced brachte für populäre Fahrzeuge keinen Mehrwert). Ein
        # Aufrufer kann gezielt "advanced" anfordern (Diagnose-Skript, ggf. eine
        # spätere validierende Such-Stufe je Phase-0/13-Entscheidung).
        "search_depth": search_depth,
        "max_results":  count,
        "include_answer":     False,
        "include_images":     False,
        # Raw-Content nur wenn explizit angefordert (§2 Punkt 8): liefert mehr Text
        # pro Treffer -> mehr extrahierbare Preis-Datenpunkte, wenn die Snippets für
        # eine belastbare Marktbasis nicht reichen.
        "include_raw_content": bool(include_raw_content),
    }
    if include_domains:
        body["include_domains"] = include_domains
    # `exclude_domains` NUR ohne `include_domains` senden.
    #
    # Gemessen (BMW-320d-Livelauf, identische Query und Trefferzahl):
    #   include_domains + exclude_domains -> 16 kleinanzeigen-Treffer,  1 mit raw_content
    #   include_domains allein            -> 16 kleinanzeigen-Treffer, 16 mit raw_content
    # Beide Parameter gemeinsam unterdrücken bei Tavily also den raw_content — und
    # damit ausgerechnet die Seiteninhalte, aus denen die Fahrzeugkarten des
    # Marktvergleichs stammen. Ohne sie liefert die gesamte Marktanalyse null
    # Datenpunkte (real beobachtet: dreimal research_failed in Folge).
    #
    # Fachlich ist die Kombination ohnehin redundant: `include_domains` ist eine
    # Positivliste. Wer die Suche auf mobile.de/autoscout24.de/autouncle.de/
    # kleinanzeigen.de beschränkt, hat US-Quellen bereits ausgeschlossen. Der
    # Ausschluss bleibt für alle Suchen OHNE Positivliste unverändert wirksam.
    elif exclude_domains:
        body["exclude_domains"] = exclude_domains

    results: list[dict[str, Any]] = []
    roh_anzahl: int | None = None          # nur Diagnose: Trefferzahl der Providerantwort vor dem Nachfilter
    hatte_fehler = False
    timeout = httpx.Timeout(
        connect=TAVILY_CONNECT_TIMEOUT_SECONDS,
        read=TAVILY_READ_TIMEOUT_SECONDS,
        write=TAVILY_CONNECT_TIMEOUT_SECONDS,
        pool=TAVILY_CONNECT_TIMEOUT_SECONDS,
    )
    for versuch in range(_MAX_RETRIES):
        call_started = time.monotonic()
        try:
            # 20s (statt vorheriger 10s): search_depth="advanced" mit raw_content
            # braucht real gemessen bis zu ~10s (siehe scripts/diagnose_provider_
            # matrix.py) — 10s war zu knapp und riskierte einen unfairen Timeout
            # allein durch das Zeitlimit, nicht durch einen echten Tavily-Fehler.
            claim_call("tavily", retry=versuch > 0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await asyncio.wait_for(
                    client.post(_ENDPOINT, json=body),
                    timeout=TAVILY_TOTAL_TIMEOUT_SECONDS,
                )
                resp.raise_for_status()
                data = resp.json()
                if not isinstance(data, dict) or not isinstance(data.get("results", []), list):
                    raise ValueError("ungueltige_provider_antwort")
                roh_anzahl = len(data.get("results", []))
                results = bereinige_treffer(ohne_gesperrte_quellen(data.get("results", [])))
                log_provider_event("tavily", status="success", attempt=versuch + 1,
                                   started=call_started)
                hatte_fehler = False
                break

        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            response_hint = (exc.response.text or "").lower()
            quota = status_code == 429 and any(
                marker in response_hint for marker in ("quota", "credit", "usage limit", "monthly")
            )
            transient = (status_code == 429 and not quota) or status_code >= 500
            hatte_fehler = True
            error_class = "quota_exhausted" if quota else (
                "rate_limit" if status_code == 429 else (
                    "provider_5xx" if status_code >= 500 else "permanent_http"
                )
            )
            log_provider_event("tavily", status="error", error_class=error_class,
                               attempt=versuch + 1, started=call_started)
            if transient and versuch < _MAX_RETRIES - 1:
                delay = _BACKOFF_BASIS_S * (2 ** versuch)
                log.warning("provider_retry provider=tavily class=%s attempt=%d/%d delay_s=%.2f",
                            error_class, versuch + 1, _MAX_RETRIES, delay)
                await asyncio.sleep(delay)
                continue
            break
        except (httpx.RequestError, asyncio.TimeoutError) as exc:
            hatte_fehler = True
            error_class = "timeout" if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)) else "network"
            log_provider_event("tavily", status="error", error_class=error_class,
                               attempt=versuch + 1, started=call_started)
            if versuch < _MAX_RETRIES - 1:
                delay = _BACKOFF_BASIS_S * (2 ** versuch)
                log.warning("provider_retry provider=tavily class=%s attempt=%d/%d delay_s=%.2f",
                            error_class, versuch + 1, _MAX_RETRIES, delay)
                await asyncio.sleep(delay)
                continue
            break
        except ProviderCallLimitExceeded:
            hatte_fehler = True
            break
        except (ValueError, TypeError, KeyError) as exc:
            hatte_fehler = True
            log_provider_event("tavily", status="error", error_class="invalid_response",
                               attempt=versuch + 1, started=call_started)
            log.warning("Tavily lieferte eine ungueltige Antwort (%s).", type(exc).__name__)
            break
        except Exception as exc:
            hatte_fehler = True
            log_provider_event("tavily", status="error", error_class="internal",
                               attempt=versuch + 1, started=call_started)
            log.warning("Tavily interner Aufruffehler (%s).", type(exc).__name__)
            break

    _diagnose_eintrag(query, cache=False, roh=roh_anzahl, nach_filter=len(results), fehler=hatte_fehler)
    if results:
        # Größe begrenzen (Long-Running-Prozess) — bei Überschreitung einfach den
        # ältesten Eintrag verdrängen statt eine komplexe LRU-Struktur zu pflegen;
        # bei realistischer Anfragevielfalt wird dieses Limit kaum je erreicht.
        if len(_cache) >= 500:
            aeltester = min(_cache, key=lambda k: _cache[k][0])
            del _cache[aeltester]
        _cache[key] = (time.monotonic(), results)
    return results, hatte_fehler


async def tavily_search(
    query: str,
    count: int = 5,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    include_raw_content: bool = False,
    bypass_cache: bool = False,
    search_depth: str = "basic",
) -> list[dict[str, Any]]:
    """
    Ruft die Tavily Search API auf (POST, JSON-Body).

    Gibt [] zurück wenn:
      - TAVILY_API_KEY nicht gesetzt (Websuche deaktiviert)
      - Netzwerkfehler oder API-Fehler (nie weitergeworfen)

    search_depth="basic" (Default, 1 Credit): Produktions-Standard. "advanced"
    (2 Credits) kann gezielt angefordert werden — siehe Provider-Messung
    (scripts/diagnose_recherche.py) für die Entscheidungsgrundlage.
    include_domains: optional — beschränkt die Suche auf bestimmte Shops/Quellen.
    exclude_domains: optional — blendet z.B. US-zentrierte Auto-Portale aus,
      deren Modelljahre/Ausstattungen vom europäischen Markt abweichen.
    bypass_cache: optional (§22) — überspringt das Cache-Lesen für einen echten
      Retry statt derselben (ggf. dünnen) gecachten Antwort.

    Für die feinere technical_failure-/data_exhausted-Unterscheidung (§21) siehe
    `tavily_search_mit_status`.
    """
    ergebnisse, _hatte_fehler = await _tavily_search_intern(
        query, count, include_domains, exclude_domains, include_raw_content, bypass_cache, search_depth)
    return ergebnisse


async def tavily_search_mit_status(
    query: str,
    count: int = 5,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    include_raw_content: bool = False,
    bypass_cache: bool = False,
    search_depth: str = "basic",
) -> tuple[list[dict[str, Any]], bool]:
    """Wie `tavily_search`, gibt zusätzlich zurück, ob ein ECHTER technischer Fehler
    auftrat (API-Key fehlt, Netzwerk-/HTTP-Fehler nach Retries) — im Unterschied zu
    einer legitim leeren Trefferliste. Nutzt die adaptive Marktrecherche (§21), um
    `research_status` sauber zwischen "technical_failure" und "data_exhausted" zu
    trennen."""
    return await _tavily_search_intern(
        query, count, include_domains, exclude_domains, include_raw_content, bypass_cache, search_depth)


_ENDPOINT_EXTRACT = "https://api.tavily.com/extract"

# ── Extract-Nachladung: Cache und Batching ───────────────────────────────────
# Tavilys Suche liefert `raw_content` nur unzuverlässig mit — über vier gemessene
# Live-Läufe kamen 0, 7, 11 und 11 von 15-17 gefundenen Marktplatz-Suchseiten mit
# Inhalt zurück. Fehlt er, fehlen die Fahrzeugkarten und damit die halbe
# Marktanalyse. Die dedizierte Extract-API lieferte dieselben Seiten dagegen
# vollständig. Sie wird deshalb als FALLBACK eingesetzt: sie holt nur den fehlenden
# Seiteninhalt nach, die Auswertung bleibt unverändert dieselbe.
_EXTRACT_CACHE_VERSION = "basic-v1"      # Teil des Cache-Keys: andere Extract-Tiefe -> anderer Eintrag
_EXTRACT_CACHE_TTL_S = 900.0             # länger als die Suche (300s): ein Seiteninhalt
                                         # ändert sich langsamer als ein Ranking, und eine
                                         # Marktanalyse läuft über mehrere Query-Stufen.
_EXTRACT_CACHE_MAX = 300
# Batchgröße: die Extract-API nimmt mehrere URLs pro Aufruf. Fünf ist der Kompromiss
# aus wenigen Roundtrips und begrenztem Schaden bei einem Timeout — schlägt ein
# Aufruf ganz fehl, sind höchstens fünf Seiten betroffen und der Rest läuft weiter.
_EXTRACT_BATCH_SIZE = 5
# Ab wann gilt vorhandener raw_content als brauchbar? Tavily liefert gelegentlich
# leere oder Stummel-Inhalte; darauf lohnt kein Verzicht auf den Extract.
_MIN_RAW_CONTENT_LEN = 400

_extract_cache: dict[tuple[str, str], tuple[float, str]] = {}


def hat_brauchbaren_raw_content(result: dict[str, Any]) -> bool:
    """True, wenn der Suchtreffer bereits genug Seiteninhalt mitbringt."""
    return len((result.get("raw_content") or "").strip()) >= _MIN_RAW_CONTENT_LEN


def _extract_cache_key(url: str) -> tuple[str, str]:
    """URL + Extract-Version. Die Kanonisierung fasst dieselbe Seite zusammen, die
    über mehrere Query-Stufen mit unterschiedlichen Tracking-Parametern auftaucht."""
    try:
        p = urlparse(url or "")
        kanon = f"{p.netloc.lower().removeprefix('www.')}{p.path.rstrip('/')}"
        if p.query:
            kanon += f"?{p.query}"
    except Exception:
        kanon = (url or "").strip().lower()
    return (kanon, _EXTRACT_CACHE_VERSION)


async def hole_raw_content(urls: list[str]) -> tuple[dict[str, str], dict[str, int]]:
    """Lädt fehlenden Seiteninhalt per Extract-API nach (Batch + Cache + Teilausfall).

    Rein mechanisch: WELCHE URLs nachgeladen werden, entscheidet der Aufrufer
    (app/marktrecherche.py) — hier passiert keine fachliche Relevanzbewertung.

    Rückgabe: ({url: raw_content} nur für Erfolge, Statistik). Ein Fehlschlag ist
    KEIN Fehler des Checks: die betroffene URL fehlt einfach im Ergebnis-Dict, der
    Aufrufer behält seinen bisherigen Suchtreffer und macht weiter.
    """
    statistik = {"angefragt": 0, "aus_cache": 0, "extract_calls": 0,
                 "extract_urls": 0, "erfolge": 0, "fehler": 0}
    if not urls:
        return {}, statistik

    jetzt = time.monotonic()
    out: dict[str, str] = {}
    offen: list[str] = []
    gesehen: set[tuple[str, str]] = set()
    # VerkaufsCheck RC1: Seiten gesperrter Marktplaetze werden nie nachgeladen.
    urls = [u for u in urls if not ist_abruf_gesperrt(u)]
    for url in urls:
        key = _extract_cache_key(url)
        if key in gesehen:              # §3: dieselbe Seite nur einmal nachladen
            continue
        gesehen.add(key)
        statistik["angefragt"] += 1
        treffer = _extract_cache.get(key)
        if treffer and (jetzt - treffer[0]) < _EXTRACT_CACHE_TTL_S:
            out[url] = treffer[1]
            statistik["aus_cache"] += 1
            continue
        offen.append(url)

    for i in range(0, len(offen), _EXTRACT_BATCH_SIZE):
        batch = offen[i:i + _EXTRACT_BATCH_SIZE]
        statistik["extract_calls"] += 1
        statistik["extract_urls"] += len(batch)
        try:
            ergebnisse = await tavily_extract(batch)
        except Exception as exc:        # §5: nie bis zum Nutzer durchreichen
            log.warning("Extract-Batch fehlgeschlagen (%s): %s", type(exc).__name__, exc)
            statistik["fehler"] += len(batch)
            continue
        for e in ergebnisse:
            inhalt = (bereinige_steuerzeichen(e.get("raw_content")) or "").strip()
            if not e.get("erfolg") or len(inhalt) < _MIN_RAW_CONTENT_LEN:
                statistik["fehler"] += 1
                continue
            out[e["url"]] = inhalt
            statistik["erfolge"] += 1
            if len(_extract_cache) >= _EXTRACT_CACHE_MAX:
                _extract_cache.pop(min(_extract_cache, key=lambda k: _extract_cache[k][0]), None)
            _extract_cache[_extract_cache_key(e["url"])] = (time.monotonic(), inhalt)

    log.info("Extract-Nachladung: %d angefragt, %d aus Cache, %d Calls, %d Erfolge, %d Fehler",
             statistik["angefragt"], statistik["aus_cache"], statistik["extract_calls"],
             statistik["erfolge"], statistik["fehler"])
    return out, statistik


async def tavily_extract(urls: list[str], *, advanced: bool = False) -> list[dict[str, Any]]:
    """Ruft die Tavily Extract API für konkrete URLs auf (Provider-Messung §Phase 0
    /13 — voller Seiteninhalt statt nur Snippet). NUR für das Diagnose-Skript und
    eine spätere, explizit entschiedene Produktions-Integration (§13) — nicht
    standardmäßig in der Kaufcheck-/Verkaufscheck-Pipeline verdrahtet.

    Gibt eine Liste von {"url", "raw_content", "erfolg"} zurück; fehlgeschlagene
    URLs liefern "raw_content": None statt eine Exception zu werfen (Aufrufer
    entscheidet selbst, wie streng er mit Teilausfällen umgeht).
    """
    gesperrt = [u for u in urls or [] if ist_abruf_gesperrt(u)]
    urls = [u for u in urls or [] if not ist_abruf_gesperrt(u)]
    if not TAVILY_API_KEY or not urls:
        return [{"url": u, "raw_content": None, "erfolg": False} for u in gesperrt]
    body: dict[str, Any] = {
        "api_key":       TAVILY_API_KEY,
        "urls":          urls,
        "extract_depth": "advanced" if advanced else "basic",
    }
    data: dict[str, Any] | None = None
    timeout = httpx.Timeout(
        connect=TAVILY_CONNECT_TIMEOUT_SECONDS,
        read=TAVILY_READ_TIMEOUT_SECONDS,
        write=TAVILY_CONNECT_TIMEOUT_SECONDS,
        pool=TAVILY_CONNECT_TIMEOUT_SECONDS,
    )
    for versuch in range(_MAX_RETRIES):
        call_started = time.monotonic()
        try:
            claim_call("tavily", retry=versuch > 0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await asyncio.wait_for(
                    client.post(_ENDPOINT_EXTRACT, json=body),
                    timeout=TAVILY_TOTAL_TIMEOUT_SECONDS,
                )
                resp.raise_for_status()
                parsed = resp.json()
                if not isinstance(parsed, dict):
                    raise ValueError("ungueltige_provider_antwort")
                data = parsed
            log_provider_event("tavily", status="success", attempt=versuch + 1,
                               started=call_started)
            break
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            hint = (exc.response.text or "").lower()
            quota = status_code == 429 and any(m in hint for m in ("quota", "credit", "usage limit", "monthly"))
            retryable = (status_code == 429 and not quota) or status_code >= 500
            klass = "quota_exhausted" if quota else ("rate_limit" if status_code == 429 else
                    ("provider_5xx" if status_code >= 500 else "permanent_http"))
            log_provider_event("tavily", status="error", error_class=klass,
                               attempt=versuch + 1, started=call_started)
            if retryable and versuch < _MAX_RETRIES - 1:
                await asyncio.sleep(_BACKOFF_BASIS_S * (2 ** versuch))
                continue
            break
        except (httpx.RequestError, asyncio.TimeoutError) as exc:
            klass = "timeout" if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)) else "network"
            log_provider_event("tavily", status="error", error_class=klass,
                               attempt=versuch + 1, started=call_started)
            if versuch < _MAX_RETRIES - 1:
                await asyncio.sleep(_BACKOFF_BASIS_S * (2 ** versuch))
                continue
            break
        except ProviderCallLimitExceeded:
            break
        except Exception as exc:
            log_provider_event("tavily", status="error", error_class="invalid_response",
                               attempt=versuch + 1, started=call_started)
            log.warning("Tavily Extract ungueltige Antwort (%s).", type(exc).__name__)
            break
    if data is None:
        return [{"url": u, "raw_content": None, "erfolg": False} for u in urls]

    ok = {r.get("url"): r.get("raw_content") for r in data.get("results", [])}
    failed = {r.get("url") for r in data.get("failed_results", [])}
    out = []
    for u in urls:
        if u in ok:
            out.append({"url": u, "raw_content": ok[u], "erfolg": True})
        else:
            out.append({"url": u, "raw_content": None, "erfolg": u not in failed})
    return out


async def tavily_search_with_fallback(
    queries: list[str],
    count: int = 5,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Probiert mehrere Suchanfragen der Reihe nach, bis eine Ergebnisse liefert.

    Macht die Marktpreis-/Informationssuche robuster: liefert die spezifischste
    Query (z.B. mit Motor + Baujahr + Kilometerstand) nichts, wird automatisch
    mit einer breiteren Query (z.B. nur Marke + Modell) nachgesucht — damit auch
    für seltene/exotische Fahrzeuge möglichst immer eine Marktpreisspanne entsteht.
    """
    for q in queries:
        if not q or not q.strip():
            continue
        results = await tavily_search(q, count=count, include_domains=include_domains, exclude_domains=exclude_domains)
        if results:
            return results
    return []


def results_to_context(results: list[dict]) -> str:
    """
    Wandelt Tavily-Suchergebnisse in einen LLM-Kontext-Block um.

    Bewusst als "ungeprüft" markiert — das LLM soll Web-Daten nicht
    mit geprüften DB-Daten gleichsetzen.
    """
    if not results:
        return ""

    lines = [
        "=== AKTUELLE WEB-ERGEBNISSE (Tavily Search — ungeprüft, kritisch verwenden) ===",
        "Diese Daten stammen aus dem Web und sind NICHT redaktionell geprüft.",
        "Preise sind Marktorientierungen, keine garantierten Angebote.",
        "",
    ]
    for i, r in enumerate(results, 1):
        title   = r.get("title", "Ohne Titel")
        url     = r.get("url", "")
        content = (r.get("content") or "").strip()
        pub     = r.get("published_date", "")
        lines.append(f"[{i}] {title}")
        if url:
            lines.append(f"    Quelle: {url}")
        if content:
            lines.append(f"    {content}")
        if pub:
            lines.append(f"    Datum: {pub}")
        lines.append("")

    return "\n".join(lines)


def _qualitaets_label(url: str, marke: str | None = None) -> str:
    """Kurzes, nutzerverständliches Label für die Quellenanzeige (kein
    Entwicklerbegriff wie 'Tier 1' — siehe Chat-Stilregeln).

    `marke` optional (Default None, rückwärtskompatibel für Aufrufer ohne
    Zielmarke): ENFAL-Produktionsbefund (01.11.2026, L4) -- `_ist_herstellerseite()`
    kennt nur die geschlossene `_HERSTELLER_MARKEN`-Liste und erkennt z.B.
    "lexus.ch" nicht, obwohl `_marke_eigene_domain()` (dieselbe Funktion, die
    bereits die Identitäts-Vertrauensschwelle fürs Feld korrekt anhebt) die
    angefragte Marke generisch zuordnet. Ergänzt die bestehende Prüfung additiv
    -- KEINE neue Markenliste, KEINE Änderung an Schwelle/Tier/Confidence:
    reine Anzeige-Konsistenz."""
    domain = _domain_von(url)
    if _enthaelt_domain(domain, _AMTLICH_DOMAINS):
        return "Amtlich/Prüforganisation"
    if _ist_herstellerseite(domain) or _marke_eigene_domain(url, marke):
        return "Hersteller"
    if _enthaelt_domain(domain, _FACHMEDIEN_DOMAINS):
        return "Fachmedien"
    if _enthaelt_domain(domain, _TECHNIK_DOMAINS):
        return "Technik-Hersteller"
    if _enthaelt_domain(domain, _MARKTPLATZ_DOMAINS):
        return "Marktplatz"
    if _enthaelt_domain(domain, _NACHSCHLAGEWERK_DOMAINS):
        return "Nachschlagewerk"
    if _enthaelt_domain(domain, _COMMUNITY_DOMAINS):
        return "Community/Erfahrungsbericht"
    if _enthaelt_domain(domain, _NACHRICHTEN_DOMAINS):
        return "Nachrichten"
    return "Sonstige Quelle"


def results_to_belege(results: list[dict]) -> list[dict]:
    """
    Erstellt die `belege`-Liste für die API-Antwort.

    Jeder Beleg enthält typ="web", titel, url, snippet, abgerufen, qualitaet.
    Das Frontend kann diese URLs direkt als klickbare Quell-Links anzeigen;
    `qualitaet` erlaubt eine professionellere Darstellung (z.B. Badge/Icon
    statt einer undifferenzierten URL-Liste).
    """
    heute = date.today().isoformat()
    return [
        {
            "typ":       "web",
            "titel":     (r.get("title") or "")[:120],
            "url":       r.get("url", ""),
            "snippet":   (r.get("content") or "")[:200],
            "abgerufen": heute,
            "qualitaet": _qualitaets_label(r.get("url", "")),
        }
        for r in results
        if r.get("url")
    ]


def build_price_query(marke: str, modell: str, generation: str, nutzer_frage: str) -> str:
    """
    Baut eine zielgerichtete Suchanfrage für Marktpreis-/Rückruf-Abfragen.

    Nutzt die Originalfrage als Basis, ergänzt Fahrzeugname und "Deutschland"
    wenn nicht bereits enthalten.
    """
    fahrzeug    = f"{marke} {modell} {generation}".strip()
    frage_lower = nutzer_frage.lower()

    if fahrzeug.lower() in frage_lower or modell.lower() in frage_lower:
        query = nutzer_frage
    else:
        query = f"{fahrzeug} {nutzer_frage}"

    if "deutschland" not in frage_lower and ".de" not in frage_lower:
        query = f"{query} Deutschland"

    return query
