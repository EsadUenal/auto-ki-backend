from __future__ import annotations

from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Any
import json

from app.config import NACHRICHT_MAX_ZEICHEN
from app.autofinder_norm import KAROSSERIE_KLASSEN, GETRIEBE_KLASSEN
from app.autofinder import KRAFTSTOFF_WERTE, ANTRIEB_WERTE

# ---------- Input-Limits (Sicherheitsnetz gegen DOS/Kostenmissbrauch) ----------
# Ohne Obergrenzen kann ein einzelner Request beliebig große Strings/Listen an
# Gemini durchreichen (Kosten- und Latenzmissbrauch) oder den Server-Speicher
# mit einer riesigen JSON-Payload belasten. Werte großzügig genug für jede
# legitime Nutzung (Inserat-Volltext, langer Chat-Verlauf), aber endlich.
_MAX_TEXT_LEN      = 8_000       # einzelne Freitext-/Nachrichtenfelder
_MAX_BILD_B64_LEN  = 6_000_000   # Screenshot als Base64 (~4.5 MB Bilddatei)
_MAX_VERLAUF_LEN   = 100         # Anzahl Nachrichten im Chat-Verlauf pro Request


# ---------- Request ----------

class FahrzeugRequest(BaseModel):
    marke: str
    modell: str
    generation: str


class ChatMessage(BaseModel):
    rolle: str = Field(max_length=20)   # "user" | "ki"
    # Muss mindestens so gross sein wie das Persistenzlimit einer gespeicherten
    # Nachricht (NACHRICHT_MAX_ZEICHEN). Bei 8_000 hier gegen 20_000 dort wurde
    # eine lange, korrekt gespeicherte Antwort beim naechsten Turn als Verlauf
    # abgelehnt (422) — die Folgefrage verlor ihren Kontext, obwohl er in der DB
    # stand.
    text: str = Field(max_length=NACHRICHT_MAX_ZEICHEN)


class ChatRequest(BaseModel):
    message: str = Field(max_length=_MAX_TEXT_LEN)
    verlauf: list[ChatMessage] = Field(default_factory=list, max_length=_MAX_VERLAUF_LEN)
    bild_base64: str | None = Field(default=None, max_length=_MAX_BILD_B64_LEN)
    stream: bool = True
    # Discover-Fast-Path: auf der Entdecken-Seite ist das Fahrzeug bereits gewählt.
    # Das Frontend übergibt es hier (z.B. "BMW 3er G20"), damit das Backend die
    # Baureihe deterministisch übernimmt statt sie bei jeder Nachricht neu aus dem
    # Text zu erraten. Per-Request übergeben -> KEIN geteilter Cache, kein Leak
    # zwischen Fahrzeugen/Nutzern.
    fahrzeug_kontext: str | None = Field(default=None, max_length=120)


class AnalyseFrageRequest(BaseModel):
    """Kontextgebundene Rückfrage zu einem gespeicherten, bezahlten Check.

    Security Block 3 (P2-6): Der Client schickt KEINEN Analysetext mehr, sondern
    nur die ID seines Checks. Der Server prueft Eigentum und Lauf-Nachweis und
    baut den Kontext aus dem gespeicherten Ergebnis — frueher war das Feld
    `analyse_kontext` ein freier Texteingang und damit ein zweiter, faktisch
    kostenloser LLM-Kanal. `check_typ` entfaellt aus demselben Grund: er steht
    am Check.

    Multi-Turn laeuft weiterhin zustandslos ueber ``verlauf``.
    """
    check_id: int = Field(ge=1)
    frage: str = Field(max_length=2_000)
    verlauf: list[ChatMessage] = Field(default_factory=list, max_length=_MAX_VERLAUF_LEN)


# ---------- Response ----------

class FehlerDetail(BaseModel):
    code: str
    nachricht: str


class FehlerResponse(BaseModel):
    fehler: FehlerDetail


class ChatResponse(BaseModel):
    answer: str
    quelle: str          # "datenbank" | "web" | "gemischt"
    fahrzeug_referenz: list[str] = Field(default_factory=list)
    vertrauen: str       # "hoch" | "mittel" | "niedrig"
    belege: list[Any] = Field(default_factory=list)
    # True, wenn das Modell am Output-Limit gestoppt hat. Ohne dieses Feld endete
    # eine zu lange Antwort lautlos mitten im Satz und sah vollstaendig aus.
    abgeschnitten: bool = False


# ---------- Kauf-Check ----------

# ---------- HIST-2A: Laufkennung + Anzeigeformular (KaufCheck/VerkaufsCheck) ----------

_LAUF_ID_MUSTER = r"^[0-9a-f]{32}$"


class LaufFelder(BaseModel):
    """Gemeinsame, optionale Felder der beiden Check-Laeufe (HIST-2A).

    `lauf_id`: vom Client VOR dem Lauf erzeugte Kennung (32 Hex-Zeichen). Der
    Server legt den Lauf darunter an, bevor kostenpflichtig gearbeitet wird; ein
    Client kennt sie also auch dann, wenn die Antwort verloren geht.
    `formular`: die Anzeigeform der Eingabe, wie sie bisher als `checks.eingabe`
    gespeichert wurde. Nur wenn sie mitkommt, speichert der Server den Check
    selbst (neuer Client). Alte Clients senden beides nicht: Vertrag wie bisher.
    Beide Felder gehen NIE an Analyse oder Sprachmodell (Router entfernt sie).
    """
    lauf_id: str | None = Field(default=None, pattern=_LAUF_ID_MUSTER)
    formular: dict | None = None

    @field_validator("formular")
    @classmethod
    def _formular_groesse(cls, v: dict | None) -> dict | None:
        if v is None:
            return v
        from app.config import CHECK_EINGABE_MAX_ZEICHEN
        if len(json.dumps(v, ensure_ascii=False)) > CHECK_EINGABE_MAX_ZEICHEN:
            raise ValueError("formular ist zu groß")
        return v


class KaufCheckRequest(LaufFelder):
    antrieb: str | None = Field(default=None, max_length=40)
    powertrain: str | None = Field(default=None, max_length=40)
    tuning: str | None = Field(default=None, max_length=500)
    # Strukturierte Inserat-Felder
    marke: str | None = Field(default=None, max_length=100)
    modell: str | None = Field(default=None, max_length=100)
    baujahr: int | None = None
    kilometerstand: int | None = None
    motor: str | None = Field(default=None, max_length=200)   # z.B. "320d", "2.0 TDI 150 PS"
    kraftstoff: str | None = Field(default=None, max_length=100)
    # Motorleistung in PS. Optional, weil viele Inserate sie nicht klar nennen
    # und niemand raten soll. Ist sie da, wirkt sie HART: sie loest die
    # Motorvariante mit auf (app/car_lookup.py) und verwirft im Marktvergleich
    # Angebote mit abweichender Leistung (app/marktvergleich.py). Genau dafuer
    # hat die Nutzerangabe dort Vorrang vor der ungeprueften DB-Variante.
    # Grenzen wie im Textparser `_ps_im_text`: alles ausserhalb waere Tippfehler.
    leistung_ps: int | None = Field(default=None, ge=30, le=1500)
    preis_eur: int | None = None
    ausstattung: list[str] = Field(default_factory=list, max_length=100)
    beschreibung: str | None = Field(default=None, max_length=_MAX_TEXT_LEN)   # Freitext-Beschreibung aus dem Inserat

    # Zusätzliche Angaben — deutlich relevant für die Risikoeinschätzung
    unfallfrei: str | None = Field(default=None, max_length=20)      # "ja" | "nein" | "unbekannt"
    vorbesitzer: int | None = None     # Anzahl Vorbesitzer laut Inserat
    tuev_bis: str | None = Field(default=None, max_length=20)        # z.B. "06/2027"
    # LEGACY (bleibt erhalten): die alte Scheckheft-Checkbox. Sie ist aus der
    # Oberfläche verschwunden, aber gespeicherte Checks und ältere Clients senden
    # sie weiter. `app/servicehistorie.status()` bildet sie auf den neuen Status ab.
    scheckheftgepflegt: bool | None = None

    # ── Strukturierte Angaben, die im KaufCheck fachlich wirken ───────────────
    # Alle drei additiv mit Default None: ältere Clients und gespeicherte Formulare
    # laden unverändert. Auswahlwerte werden an der Eingabegrenze auf einen
    # kanonischen Wert normalisiert; ein unbekannter Wert wird None statt 422
    # (dieselbe Konvention wie bei den optionalen VerkaufsCheck-Feldern).
    #
    # `getriebe` wirkt auf die Probefahrt-Prüftexte (Kupplung vs. Fahrstufen,
    # app/kaufaktionen.py) und auf die Widerspruchsprüfung gegen Inseratstext und
    # erkannte Motorvariante. Es wirkt NICHT auf die Variantenauflösung: die
    # Getriebe-Optionen der Tabelle `motorvariante` trennen keine einzige
    # Variantengruppe (gemessen, siehe app/getriebe.py).
    getriebe: str | None = Field(default=None, max_length=40)
    # `verkaeuferart` wirkt AUSSCHLIESSLICH auf Unterlagen- und Nachfrage-Aktionen.
    # Keine technische Wirkung, keine Rechtsaussage (siehe app/verkaeuferart.py).
    verkaeuferart: str | None = Field(default=None, max_length=30)
    # `servicehistorie` ersetzt die Aussagekraft der alten Checkbox durch vier
    # Zustände. Immer eine ANGABE des Inserats, nie ein geprüfter Befund
    # (siehe app/servicehistorie.py).
    servicehistorie: str | None = Field(default=None, max_length=40)
    # GAS-1: Gasantrieb als eigene Angabe ("CNG" | "LPG" | "GAS_UNBEKANNT"). Additiv mit Default None:
    # aeltere Clients und gespeicherte Formulare laden unveraendert. Ein Gaswert im Feld `kraftstoff`
    # ("CNG", "Erdgas", "LPG", "Autogas", "Gas") wird an der Eingabegrenze hierher uebernommen, statt in
    # den Kraftstoff-Normalisierungen zu verpuffen. Ein unbekannter Wert wird None (wie `getriebe`).
    # Eine Angabe bleibt Angabe: sie belegt weder Gasart noch Werksausfuehrung (app/gasantrieb.py).
    antriebsgas: str | None = Field(default=None, max_length=40)

    @field_validator("antriebsgas")
    @classmethod
    def _antriebsgas_normalisieren(cls, v):
        from app.gasantrieb import normalisiere_angabe
        return normalisiere_angabe(v)

    @model_validator(mode="after")
    def _gas_aus_kraftstoff(self) -> "KaufCheckRequest":
        from app.gasantrieb import normalisiere_angabe
        gas = normalisiere_angabe(self.kraftstoff)
        if gas is not None:
            # Der Gaswert ist keine Kraftstoffart der bestehenden Achse (Benzin/Diesel/Elektro): er wandert
            # vollstaendig in `antriebsgas`. Nennen beide Felder VERSCHIEDENE Gasarten, wird keine
            # gewaehlt: die Gasart bleibt unbekannt (GAS_UNBEKANNT).
            if self.antriebsgas is None or self.antriebsgas == "GAS_UNBEKANNT":
                self.antriebsgas = gas if self.antriebsgas is None or gas != "GAS_UNBEKANNT" else self.antriebsgas
            elif gas not in ("GAS_UNBEKANNT", self.antriebsgas):
                self.antriebsgas = "GAS_UNBEKANNT"
            self.kraftstoff = None
        return self

    @field_validator("tuev_bis")
    @classmethod
    def _hu_normalisieren(cls, v):
        # RC1: "092028" kam ungeparst im Prompt und in der Checkliste an.
        # An der Eingabegrenze auf "MM/JJJJ" bringen; Unlesbares bleibt unverändert.
        from app.hu_termin import normalisiere_hu
        return normalisiere_hu(v)

    @field_validator("getriebe")
    @classmethod
    def _getriebe_normalisieren(cls, v):
        from app.getriebe import normalisiere
        return normalisiere(v)

    @field_validator("verkaeuferart")
    @classmethod
    def _verkaeuferart_normalisieren(cls, v):
        from app.verkaeuferart import normalisiere
        return normalisiere(v)

    @field_validator("servicehistorie")
    @classmethod
    def _servicehistorie_normalisieren(cls, v):
        from app.servicehistorie import normalisiere
        return normalisiere(v)

    # Alternativ: Volltext des Inserats (Copy-Paste von mobile.de / AutoScout)
    freitext: str | None = Field(default=None, max_length=_MAX_TEXT_LEN)

    # Optional: Screenshot des Inserats
    bild_base64: str | None = Field(default=None, max_length=_MAX_BILD_B64_LEN)


# ---------- Provenance / Evidence (Phase 1: Vertrauen & Nachvollziehbarkeit) ----------

class EvidenceQuelle(BaseModel):
    """Eine konkrete Quelle, die eine Erkenntnis (Insight) stützt.

    `typ` benennt die HERKUNFT und darf nur gesetzt werden, wenn diese Quelle die
    Aussage tatsächlich gestützt hat (keine Fake-Quellen):
    "datenbank" | "motorvarianten" | "schwachstellen" | "rueckruf_kba" |
    "web" | "marktvergleich" | "inserat" | "ki_ableitung"
    """
    typ: str
    ref: str | None = None            # z.B. KBA-Referenz, Bauteil, Baureihen-/Varianten-ID
    url: str | None = None
    titel: str | None = None
    qualitaet: str | None = None      # z.B. Web-Qualitätslabel ("Marktplatz", "Amtlich/Prüforganisation", ...)


class Preisbeobachtung(BaseModel):
    """Ein einzelner, aus einem Web-Treffer EXTRAHIERTER Preis-Datenpunkt
    (Marktvergleich 2.0).

    WICHTIG (Ehrlichkeit / keine Halluzination): Tavily liefert überwiegend
    Such-/Übersichtsseiten, KEINE sauberen Einzelinserate je URL. Deshalb ist dies
    bewusst KEIN vollständiges Fahrzeugobjekt mit eigener Inserats-URL, sondern eine
    aus dem Snippet-Text herausgelöste Preis-Beobachtung. Es wird ausschließlich
    gespeichert, was wirklich extrahierbar war (fehlende Felder bleiben None) — und
    `quelle_url` ist die RECHERCHE-Seite, aus deren Text der Datenpunkt stammt, nicht
    ein einzelnes Fahrzeuginserat.
    """
    preis_eur: int
    kilometerstand: int | None = None
    baujahr: int | None = None
    quelle_domain: str | None = None
    quelle_url: str | None = None
    vergleichbarkeit: str             # "sehr_aehnlich" | "aehnlich" | "bedingt" | "ungeeignet"
    # NACH der Bewertung: die menschenlesbaren Gruende fuer `vergleichbarkeit`.
    #
    # VOR der Bewertung nutzt `marktvergleich._bewerte` dasselbe Feld intern
    # anders: liegt in `gruende[0]` ein `\x00`-Praefix, ist das der ROHTEXT, aus
    # dem die Karosserie-/Motor-/Kraftstoff-Evidenz gelesen wird (gesetzt von
    # `_roh_beobachtung` fuer Websuch-Treffer, von `app/mobile_de_provider.py`
    # fuer API-Treffer). `_bewerte` UEBERSCHREIBT `gruende` am Ende immer mit
    # den echten Gruenden — der Rohtext verlaesst `_bewerte` nie und erreicht
    # nie Bericht/Frontend. Es ist die einzige Textquelle, die es dafuer gibt;
    # kein separates Rohtext-Feld existiert (Stand Etappe 3).
    gruende: list[str] = Field(default_factory=list)
    # Reliability-Sprint 3 (§10-§13): Herkunftsart der Recherche-Seite, aus der dieser
    # Datenpunkt extrahiert wurde — "listing" (konkretes Einzelinserat) | "category"
    # (Such-/Übersichtsseite) | "unknown" (nicht klassifizierbar). NUR "listing" zählt
    # in Richtung Quellenvielfalt/HIGH (siehe marktvergleich._datenqualitaet). Additiv,
    # Default "unknown" -> alte gespeicherte Checks bleiben ladbar.
    source_type: str = "unknown"

    # ── Marktanalyse-Sprint (§3): eine MarketObservation MUSS ein Fahrzeug sein ──
    # Alle Felder additiv mit Default -> alte gespeicherte Checks bleiben ladbar.
    #
    # `listing_key` ist der STABILE Dedup-Schlüssel (§4). Er wird in dieser
    # Reihenfolge gebildet: (1) Inserats-ID aus der URL, (2) kanonisierte
    # Detail-URL, (3) Fahrzeugdaten + Preis + Kilometer. Die dritte Stufe ist
    # bewusst grob genug, um dasselbe Inserat über mehrere Rechercheseiten hinweg
    # zusammenzuführen, und gleichzeitig fein genug, um zwei tatsächlich
    # verschiedene Fahrzeuge NICHT zu verschmelzen (Preis UND km UND Baujahr
    # müssten identisch sein).
    listing_key: str | None = None
    listing_id: str | None = None
    detail_url: str | None = None       # nur gesetzt, wenn die Quelle ein Einzelinserat ist
    # Fahrzeugidentität, soweit AUS DEM PREISUMFELD belegbar (nie geraten, nie vom
    # Zielfahrzeug übernommen — ein None heißt "im Text nicht nachweisbar").
    make: str | None = None
    model: str | None = None
    generation: str | None = None
    # Woher der Generationscode stammt:
    #   "explicit_card"      — die Fahrzeugkarte nennt ihn selbst
    #   "explicit_detail"    — die Detailseite des Inserats nennt ihn
    #   "inferred_database"  — aus der geprüften Chassiscode/Karosserie-Zuordnung
    #                          der Baureihenfamilie abgeleitet (app/chassis_codes.py)
    #   "unknown"            — nicht belegbar
    # Eine EXPLIZITE Angabe schlägt immer die Ableitung.
    generation_evidence: str = "unknown"
    generation_inference_reason: str | None = None
    body: str | None = None
    # Woher die Karosserie stammt — bewusst PARALLEL zu `generation_evidence`
    # geführt statt als neues Schema-Konstrukt:
    #   "card"            — der eigene, strukturell abgegrenzte Kartentext nennt sie
    #   "detail"          — die eigene Detailseite des Inserats nennt sie
    #   "page_context"    — NUR aus dem Kontext der Suchseite (URL-Filter wie
    #                       "autos.typ_s:limousine" oder Seitentitel). Bleibt als
    #                       Kontext erhalten, ist aber KEINE Listing-Identität.
    #   "window_fallback" — aus einem bloßen Zeichenfenster ohne Kartengrenze
    #   "unknown"         — nicht belegbar
    # Nur "card" und "detail" dürfen Generation-Inference und Karosserie-Bestätigung
    # tragen (siehe marktvergleich._identitaets_body).
    body_evidence: str = "unknown"
    fuel: str | None = None
    engine_variant: str | None = None   # Verkaufsbezeichnung im Text, z.B. "320d"
    horsepower: int | None = None
    transmission: str | None = None
    # Feinkörniger Ähnlichkeitswert 0.0-1.0 (Abstand zu Baujahr/km fließt ein) —
    # ergänzt die grobe Stufe in `vergleichbarkeit`, ersetzt sie nicht.
    similarity: float = 0.0
    # Woraus der Datenpunkt stammt: "title" | "snippet" | "raw_content" — oder
    # "window_fallback", wenn er nicht aus einer strukturell bestätigten Karte,
    # sondern nur aus einem Zeichenfenster um den Preis stammt.
    #
    # Etappe 3 ergänzt "api": der Datenpunkt stammt aus einem strukturierten
    # Feld einer Marktplatz-API (app/market_data_provider.py), wurde also weder
    # aus einem Snippet gelesen noch aus HTML segmentiert. Ihn stattdessen als
    # "raw_content" auszugeben wäre eine falsche Herkunftsangabe in genau dem
    # Feld, das die Belegkette tragen soll.
    extraction_source: str = "snippet"
    # ── Kartensegmentierung (app/market_card_segmenter.py) ───────────────────
    # Wie wurde die Fahrzeugkarte abgegrenzt, aus der dieser Datenpunkt stammt?
    # "detail_link" | "block_structure" | "title_anchor" | "single_card"
    # | "window_fallback". Nur die ersten vier sind strukturell bestätigt.
    #
    # Etappe 3 ergänzt "api_structured": bei einem API-Datensatz gab es gar
    # keinen Text zu segmentieren — ein Ad-Objekt IST bereits genau ein
    # Fahrzeug. Zählt als strukturell bestätigt.
    segmentation_method: str = "window_fallback"
    structural_confidence: str = "low"   # "high" | "medium" | "low"
    start_offset: int | None = None      # Kartengrenzen im zusammengesetzten Treffertext
    end_offset: int | None = None
    # True, wenn die Karte NICHT strukturell abgegrenzt werden konnte und das alte
    # Zeichenfenster einsprang. Solche Punkte sind höchstens "bedingt" (§1/§5) und
    # dürfen die Preisstatistik nie als hochwertiger Vergleich tragen.
    window_fallback_used: bool = True
    # Kurzbegründung der Annahme-/Ablehnungsentscheidung (Diagnose §13).
    acceptance_reason: str = ""


class Marktanalyse(BaseModel):
    """Deterministisch berechneter Marktvergleich (Median + robuste Spanne) aus den
    extrahierten Preis-Beobachtungen. Ersetzt die früher rein LLM-erfundene Spanne.

    Confidence/Datenqualität wird NICHT allein aus der Anzahl abgeleitet, sondern
    auch aus der Match-Qualität — und ist bewusst konservativ, weil die Datenpunkte
    aus Snippet-Text heuristisch extrahiert sind (keine verifizierten Einzelinserate).
    """
    gefunden: int = 0                 # extrahierte Datenpunkte insgesamt
    verwendet: int = 0                # tatsächlich für Median/Spanne verwendete
    anzahl_sehr_aehnlich: int = 0
    anzahl_aehnlich: int = 0
    anzahl_bedingt: int = 0
    median_eur: int | None = None
    spanne_min_eur: int | None = None   # typischer Marktbereich (unteres Quartil, robust)
    spanne_max_eur: int | None = None   # typischer Marktbereich (oberes Quartil, robust)
    angebot_eur: int | None = None      # Angebots-/Wunschpreis des Nutzers
    differenz_eur: int | None = None    # angebot - median (negativ = unter Markt)
    differenz_pct: float | None = None
    datenqualitaet: str = "niedrig"     # "niedrig" | "mittel" | "hoch"
    methode: str | None = None          # kurze Dokumentation der Berechnungsmethode
    quellen_domains: list[str] = Field(default_factory=list)
    beobachtungen: list[Preisbeobachtung] = Field(default_factory=list)  # nur verwendete
    # Reliability-Sprint 4 (§Phase 3): Domains, aus denen NUR Kategorie-/Such-/
    # Aggregatorseiten-Preispunkte stammten (source_type=="category") — diese haben
    # den Median/die Quartile/die Datenqualität NICHT beeinflusst, dienen aber als
    # transparent ausgewiesene Hintergrund-/Discovery-Quelle. Additiv, Default leer
    # -> alte gespeicherte Checks bleiben ladbar.
    hintergrund_domains: list[str] = Field(default_factory=list)
    # ── Marktanalyse-Sprint (§2): Datenqualität und Marktabdeckung sind NICHT
    # dasselbe. `datenqualitaet` beschreibt, wie zuverlässig und wie ähnlich die
    # einzelnen Fahrzeugbeobachtungen sind (8 eindeutig validierte 320d-G20-
    # Angebote EINER Plattform sind eine bessere Basis als 8 gemischte 3er-
    # Angebote aus vier Domains). `marktabdeckung` beschreibt getrennt davon, wie
    # viele unabhängige Plattformen tatsächlich beigetragen haben. Additiv,
    # Defaults entsprechen dem alten Verhalten -> alte Checks bleiben ladbar.
    marktabdeckung: str = "eingeschraenkt"   # "eingeschraenkt" | "gut" | "breit"
    anzahl_domains: int = 0
    # True, wenn die Preisstatistik mangels ausreichend guter Beobachtungen auf nur
    # "bedingt" passende Vergleiche zurückgreifen musste (§B). Deckelt das
    # Gesamtvertrauen auf completed_medium (marktrecherche.research_status).
    fallback_bedingt: bool = False
    # Nur "bedingt" passende Beobachtungen, die die Preisstatistik NICHT beeinflusst
    # haben (§A) — reiner Kontext/Transparenz, damit nachvollziehbar bleibt, was
    # gefunden, aber bewusst nicht eingerechnet wurde. Additiv, Default leer.
    kontext_beobachtungen: list[Preisbeobachtung] = Field(default_factory=list)


class PriceAssessment(BaseModel):
    """Kanonisches, DETERMINISTISCHES Preisurteil (§6/§7/§13).

    Genau EINE Quelle der Wahrheit für die Preisbewertung. Alle Ausgabebereiche
    (obere Zusammenfassung, Key Findings, "Warum?", Langbericht, Risiko, Handlung)
    leiten ihre Preisaussage aus DIESEM Objekt ab — es gibt keine getrennte
    LLM-Neubewertung derselben Zahlen. Median/Spanne/Verdikt/Confidence stammen
    ausschließlich aus der deterministischen Marktanalyse.

    Zentraler Grundsatz (§6): Innerhalb einer breiten Spanne zu liegen bedeutet
    NICHT automatisch "marktgerecht" — Medianabweichung UND Lage in der Spanne
    werden gemeinsam berücksichtigt.
    """
    # deutlich_unter | unter | marktgerecht | oberes_segment | ueber | deutlich_ueber | unbekannt
    verdict: str = "unbekannt"
    label: str = "Preis nicht bewertbar"          # nutzerlesbares Kurzlabel
    median_eur: int | None = None
    lower_bound_eur: int | None = None            # typischer Marktbereich (unteres Quartil)
    upper_bound_eur: int | None = None            # typischer Marktbereich (oberes Quartil)
    difference_eur: int | None = None             # Angebot − Median (negativ = unter Median)
    difference_percent: float | None = None
    # unter_spanne | unteres_drittel | mittig | oberes_drittel | ueber_spanne | unbekannt
    position_in_range: str = "unbekannt"
    confidence: str = "niedrig"                   # = Datenqualität der Marktanalyse
    recommendation: str = ""                      # konkrete Handlungsempfehlung (deterministisch)
    begruendung: str = ""                         # ein Satz: Median-Lage + Spannen-Lage kombiniert


class Insight(BaseModel):
    # Applicability never proves VIN affectedness or an outstanding campaign.
    recall_status: dict | None = None
    risk_type: str | None = None
    """Eine nachvollziehbare Erkenntnis mit Herkunft (Provenance).

    Wiederverwendbar für Kauf- und Verkaufscheck. `confidence` ist bewusst dreistufig
    ("hoch" | "mittel" | "niedrig") — KEINE scheinpräzisen Prozentwerte.
    """
    id: str
    # "schwachstelle" | "rueckruf" | "motorproblem" | "marktvergleich" | "wartung" | ...
    # "wartung" (kritischer Wartungspunkt der erkannten Motorvariante) wird bewusst
    # als LETZTE Sektion erzeugt, damit die fortlaufenden IDs aller übrigen
    # Kategorien unverändert bleiben — siehe app/evidence.py::build_insights.
    kategorie: str
    # KaufCheck RC1: kurze, verständliche Überschrift (Rückrufe). Der volle
    # amtliche Text bleibt unverändert in `beschreibung`.
    kurztitel: str | None = None
    titel: str
    beschreibung: str
    quellen_typen: list[str] = Field(default_factory=list)   # abgeleitet aus quellen[].typ
    quellen: list[EvidenceQuelle] = Field(default_factory=list)
    # confidence = WIE BELASTBAR die Aussage ist (Provenance: Zuordnung, Baujahr-
    # Deckung, Quellenart) — hängt NIE vom Schweregrad ab.
    confidence: str                   # "hoch" | "mittel" | "niedrig"
    # schweregrad = WIE SCHLIMM das Problem ist (nur wo aus der DB vorhanden).
    # Bewusst ein EIGENES Feld, damit "wie schlimm" und "wie belastbar" strikt
    # getrennt bleiben. Fließt NICHT in confidence ein.
    schweregrad: str | None = None    # z.B. "gering" | "mittel" | "hoch" (nur Schwachstelle Baureihe)
    # applicability = WIE SICHER die Erkenntnis GENAU DIESES Fahrzeug betrifft
    # (nur Rückrufe). Strikt getrennt von confidence (Beleglage) und schweregrad
    # (wie schlimm). Reliability-Sprint 3 (§27/§28), VIER produzierbare Stufen +
    # eine fünfte, aktuell UNERREICHBARE (keine VIN-Erfassung im System):
    #   "confirmed_by_vin" | "variant_match" | "series_only" | "unclear" | "incompatible"
    # Ohne echte VIN-Prüfung wird applicability NIEMALS "confirmed_by_vin" — die
    # stärkste tatsächlich erreichbare Stufe ("variant_match") bedeutet "KANN diese
    # Variante betreffen, per FIN prüfen", NICHT "betrifft dein Fahrzeug garantiert".
    # "incompatible" (Antriebs-/Variantenwiderspruch) wird vollständig ausgeblendet.
    applicability: str | None = None
    # trust = WOHER die Aussage stammt und ob sie eine HARTE Wirkung tragen darf
    # (DATA-SAFETY-RUNTIME-GATE). Vierte, strikt getrennte Achse neben confidence
    # (Beleglage), schweregrad (wie schlimm) und applicability (betrifft dieses
    # Fahrzeug). Sie beantwortet genau eine Frage: darf dieser Fakt allein die
    # Kaufempfehlung verschärfen?
    #
    #   "verified"       — DB-Fakt, dessen Baureihe für diese Faktenart in
    #                      `verification` ausdrücklich als verified+source
    #                      hinterlegt ist (app/verification.py). NUR diese Stufe
    #                      ist floor-fähig.
    #   "unverified_db"  — DB-Fakt ohne gespeicherte Provenance. Darf als Hinweis
    #                      erscheinen und Prüfpunkte erzeugen, aber NIE allein die
    #                      Empfehlung verschärfen.
    #   "web"            — aus der technischen Webrecherche, mit URL + Qualitäts-
    #                      stufe. Trägt eigene Confidence, aber keinen Schweregrad.
    #   "user"           — Angabe aus dem Inserat/vom Nutzer.
    #   "abgeleitet"     — deterministisch berechnet (Marktvergleich).
    #
    # Der Default ist bewusst "unverified_db": eine Evidence, die ihre Herkunft
    # nicht ausdrücklich setzt, darf nicht versehentlich hart wirken.
    trust: str = "unverified_db"
    einfluss: str | None = None       # Einfluss auf die Empfehlung / Preis / Strategie
    # Nur Web-Insights: Beleglage des zugrunde liegenden WebFakts (z. B. "begrenzter_bericht"); None = Normalfall.
    beleglage: str | None = None
    # N21-T: KURZE, verständliche Begründung (nur Wartungs-Insights, aus der strukturierten Kurzform des zugehörigen
    # Wartungshinweises, Zuordnung über die evidence_id). `beschreibung` (voller Quellenwortlaut) bleibt unverändert.
    # None/leer = ältere Antwort oder keine eindeutige Zuordnung -> bisherige Darstellung.
    kurzbegruendung: str | None = None
    # Nur beim Marktvergleich-Insight gesetzt: der strukturierte, deterministisch
    # berechnete Marktvergleich (Median, robuste Spanne, verwendete Datenpunkte).
    marktanalyse: Marktanalyse | None = None
    # ── KaufCheck Root-Cause-Closing: technische Identität und Herkunft ───────
    # Alle additiv mit Default: gespeicherte Checks laden unverändert.
    #
    # Das Bauteil, über das die Aussage spricht. Vorher musste es jeder
    # Konsument aus dem Titel zurückgewinnen, und jeder tat es anders.
    bauteil: str | None = None
    # Herkunftszeile in der Fahrzeugdatenbank, z.B. "schwachstelle_motor#6".
    fakt_ref: str | None = None
    # Nur Wartungseinträge: "regulaer" | "vorbeugend" | "zustand" | "modifikation"
    # (app/risikothemen.py). Entscheidet, welche Frage der Prüfplan stellt.
    wartungsart: str | None = None
    # Aussagen zum SELBEN technischen Thema aus anderen Datenpfaden, die in
    # dieses Insight zusammengeführt wurden (app/risikothemen.py::kanonisiere),
    # als nachvollziehbare Herkunft, z.B. ["wartung:kritische_wartung#2"].
    zusammengefuehrt: list[str] = Field(default_factory=list)
    # Die zusammengeführten Insights selbst, nur für die Verarbeitung im selben
    # Lauf (z.B. ein geprüftes Wartungsintervall für den Laufleistungskontext).
    # Nicht Teil der Antwort: sichtbar ist die zusammengeführte Aussage.
    nebenbelege: list["Insight"] = Field(default_factory=list, exclude=True)
    # ── KaufCheck-Final-Stabilization (additiv, Default = altes Verhalten) ────
    # Präsenz einer abhängigen Komponente (app/ausstattung_praesenz.py):
    # "confirmed_present" | "unknown" | None (keine Abhängigkeit). "unknown"
    # heißt: Titel und jede abgeleitete Aktion sind bedingt ("Falls … vorhanden").
    presence_state: str | None = None
    equipment_dependency: str | None = None
    # Rückrufe: expliziter Zustand der Betroffenheit (app/recall_filter.py):
    # SERIES_RELEVANT | VARIANT_POSSIBLE | VEHICLE_POSSIBLE | UNKNOWN.
    # NOT_APPLICABLE erscheint nie am sichtbaren Insight (es wird entfernt).
    recall_state: str | None = None
    # F6: nur Rückrufe. True = ENFAL-Baureihen-Katalogeintrag vorhanden
    # (`baureihe_id` bekannt). False = canonical-only (RC-W6, Marke+Nameplate
    # ohne ENFAL-Katalogeintrag). None = nicht gesetzt (andere Kategorien, oder
    # ein Rückruf-Pfad, der dieses Feld noch nicht befüllt). Der Wortlaut darf
    # "Baureihe" nur behaupten, wo dieses Feld True ist — sonst "Modell".
    rueckruf_baureihe_bekannt: bool | None = None
    # Web-Fakten: Geltungsbereich laut Quelle (z.B. "frühe Baujahre") und ob er
    # für DIESES Fahrzeug belegt ist ("covered" | "unresolved").
    geltungsbereich: str | None = None
    geltung_fuer_fahrzeug: str | None = None
    # ENFAL-Folgeauftrag ("regionale Evidenz aus dem Dokument statt aus der
    # Domainendung", 2026-11): EIGENE Achse, getrennt von
    # `geltungsbereich`/`geltung_fuer_fahrzeug` (die beschreiben BAUJAHR-
    # Fenster, nicht Region). `herkunftsregion` benennt NUR einen im
    # DOKUMENTTEXT selbst gefundenen, ausdrücklichen Marktvorbehalt (z.B.
    # "Die Quelle schränkt sich selbst ein (...)") -- NIE die Domain/TLD
    # (eine ccTLD belegt weder Dokumentkontext noch Übertragbarkeit; auch
    # `.de`/`.eu` belegen keine Zielgültigkeit) und NIE ein geratenes Land.
    # `regionale_geltung` ist bewusst NUR "unresolved" (das Dokument schränkt
    # sich selbst ein, Übertragbarkeit auf das deutsche Zielfahrzeug bleibt
    # offen) oder None (kein belastbarer Beleg im Dokumenttext -- KEINE
    # geratene Zuordnung). Kein "incompatible"/"invalid": ein Marktvorbehalt
    # begründet nach Auftragslage niemals Ungeeignetheit.
    herkunftsregion: str | None = None
    regionale_geltung: str | None = None
    # N12-Fix (ENFAL-Testabsicherung, 2026-11): DRITTE, von Baujahr- und
    # Regions-Geltung unabhängige Achse -- EINE im Dokumenttext selbst
    # gefundene TECHNISCHE Bedingung ("nur Hybrid- und Hybrid Plug-in-
    # Modelle", "außer ... Dieselmotoren"), deren Zutreffen auf dieses
    # Fahrzeug NICHT aufgelöst werden konnte (Kraftstoff-/Elektrifizierungs-
    # Zielachse unbekannt; s. `app.technical_research._zeilen_scope_passt()`).
    # `technische_bedingung_status` ist bewusst NUR "unresolved" (ungeklärt,
    # bleibt zugelassen) oder `None` (keine Bedingung bzw. bereits aufgelöst)
    # -- ein nachgewiesener WIDERSPRUCH erzeugt gar keinen Fakt/Insight mehr
    # (wird vorher abgelehnt) und braucht deshalb keinen dritten Wert hier.
    technische_bedingung: str | None = None
    technische_bedingung_status: str | None = None
    # N13-Fix (ENFAL-Testabsicherung, 2026-11): belegte Tätigkeit laut
    # Quelltext -- "ersetzen" (Wechsel/Austausch) | "pruefen" (Kontrolle/
    # Inspektion) | `None` (aus dem Text nicht ableitbar; s.
    # `app.technical_research._wartung_aktion()`). Bewusst KEIN Rückschluss
    # aus dem Bauteilnamen allein ("Bremsen" ist weder automatisch ein
    # Wechsel noch automatisch eine Prüfung) -- nur das, was der Quellsatz
    # selbst durch ein Verb/eine Formulierung tatsächlich belegt.
    taetigkeit: str | None = None
    # KCR-07: nur Web-Rückrufe. "serviceaktion" = die Quelle ordnet die Aktion ausdrücklich als freiwillige
    # Service-/Kundendienstmaßnahme ein, nicht als behördlich angeordneten Rückruf. None = keine solche Einordnung.
    aktionsart: str | None = None
    # KCR-07 (Nachauftrag): nur Web-Rückrufe. Variantenwiderspruch, der nur auf der Angabe beruht (Formular/Inserat,
    # am Fahrzeug nicht belegt): die Aktion bleibt sichtbar, Anwendbarkeit offen; hier steht der Konflikt.
    variantenkonflikt: str | None = None
    # Nur DB-Wartungs-Insights: der Intervalltext der DB-Zeile (`kritische_wartung.intervall`) UNVERÄNDERT, als
    # strukturierter Träger. Die Laufleistungsauswertung liest ihn von hier und nicht aus dem nutzerseitigen
    # Formulierungstext der `beschreibung` (der je nach Prüfstatus anders lautet). None = ältere Antwort oder
    # kein Intervall; dann gilt der bisherige Rückgriff auf den Text.
    wartung_intervall: str | None = None


Insight.model_rebuild()


class KeyFinding(BaseModel):
    """Phase 2 — verdichtete Kern-Erkenntnis ("Das solltest du wissen").

    Ein KeyFinding erzeugt KEINE neue Wahrheit: es fasst bereits vorhandene,
    deterministisch abgeleitete Daten (Marktanalyse, Rückruf-Applicability,
    Schwachstellen, Inserat-Widersprüche) zu einer sofort verständlichen Aussage
    zusammen. Passt eine Evidence dazu, referenziert `evidence_ids` deren EXISTIERENDE
    Insight-IDs (kein Erfinden). Bewusst KEINE scheinpräzisen Prozentwerte im Text.
    """
    id: str
    kategorie: str        # "preis" | "betrug" | "rueckruf" | "schwachstelle" | "motorproblem" |
                          # "widerspruch" | "vorteil" | "marktposition" | "angaben" |
                          # "ausstattung" | "datenqualitaet"
    # stufe = Dringlichkeit/Ton (KEINE Angstmache): "kritisch" | "warnung" | "chance" | "info".
    stufe: str
    icon: str | None = None            # dezentes Emoji für die Karte
    titel: str
    beschreibung: str
    wert: str | None = None            # kompakte Kennzahl, z.B. "↓ 3.010 € · ca. 11,4 %"
    aktion: str | None = None          # konkrete Handlungsempfehlung
    # Nur EXISTIERENDE Insight-IDs (siehe `insights`) — leer, wenn keine passende
    # Evidence existiert (z.B. rein aus Inserat-Daten abgeleiteter Widerspruch).
    evidence_ids: list[str] = Field(default_factory=list)
    prioritaet: int = 0                # Sortierwert (höher = wichtiger); Cap 5 nach Sortierung


class Kaufaktion(BaseModel):
    """P1-3 — EINE konkrete, deterministisch abgeleitete Handlung vor dem Kauf.

    Eine Kaufaktion erzeugt KEINE neue Wahrheit. Sie übersetzt bereits vorhandene,
    geprüfte Evidence (Baureihen-Schwachstelle, Motorproblem, KBA-Rückruf) bzw. eine
    Angabe aus dem Inserat in einen Prüfschritt. KEIN LLM ist beteiligt — weder als
    Generator noch als Quelle (der Markdown-Bericht wird NICHT ausgewertet).

    Grundsätze:
    - Fahrzeugspezifisch vor generisch: eine Aktion existiert nur, weil für DIESES
      Fahrzeug eine passende Evidence/Angabe vorliegt — nie, weil etwas "bei
      Gebrauchtwagen generell sinnvoll" ist.
    - `evidence_ids` referenzieren ausschließlich EXISTIERENDE Insight-IDs. Leer ist
      erlaubt und ehrlich (Inserat-/Wartungsangaben haben keine Insight-ID) —
      erfundene IDs gibt es nicht.
    - Vollständig marktpreis-unabhängig: keine Preisaktion, keine Nachverhandlungs-
      Aktion, keine "günstig/teuer"-Aussage (§15 P1-3).
    """
    id: str                            # stabil & inhaltsbasiert, z.B. "besichtigung-bremsen"
    bereich: str                       # "besichtigung" | "probefahrt" | "verkaeuferfragen" | "dokumente"
    # typ trennt die BEIDEN EBENEN des Prüfplans strikt voneinander:
    #   "fahrzeugspezifisch" — entstanden aus echter Evidence zu DIESEM Fahrzeug
    #                          (Schwachstelle, Motorproblem, Rückruf, Wartungspunkt)
    #                          oder aus einer ausdrücklichen Angabe im Inserat.
    #   "basis"              — allgemeiner professioneller Prüfstandard, der für jeden
    #                          Gebrauchtwagenkauf gilt. Behauptet NICHTS über dieses
    #                          Fahrzeug ("sieh nach Rost", nicht "hier ist Rost") und
    #                          hat deshalb korrekterweise keine evidence_ids.
    # Das Frontend kann damit "Bei diesem Fahrzeug besonders wichtig" von
    # "Allgemeine Checkliste" eindeutig unterscheiden.
    typ: str = "fahrzeugspezifisch"
    # Kurze Überschrift; bei bereich="verkaeuferfragen" die KONKRETE Frage.
    titel: str
    aktion: str                        # konkrete, ausführbare Beschreibung
    # "kritisch" | "hoch" | "mittel" für fahrzeugspezifische Punkte, "basis" für den
    # allgemeinen Prüfstandard — eine normale Basisprüfung wird bewusst NIE künstlich
    # zu "kritisch" hochgestuft.
    prioritaet: str
    # Abschnittsüberschrift für Anzeige und Ausdruck (z.B. "Bremsen",
    # "Vor Fahrtbeginn", "Fahrzeugpapiere"). Rein strukturell, keine Aussage.
    gruppe: str | None = None
    # Optionaler kurzer Zusatz — vor allem Sicherheits-/Rahmenhinweise
    # ("Nur wenn kein Fahrzeug folgt und der Verkehr es sicher zulässt.").
    hinweis: str | None = None
    # Nur EXISTIERENDE Insight-IDs (siehe `insights`).
    evidence_ids: list[str] = Field(default_factory=list)
    # Herkunft: "schwachstelle" | "motorproblem" | "rueckruf" | "wartung" | "inserat"
    kategorie: str | None = None
    schweregrad: str | None = None     # nur wo aus der DB vorhanden (Baureihen-Schwachstelle)
    kostenhinweis: str | None = None   # nur wo `kosten_ca` einen echten Betrag enthält
    rang: int = 0                      # deterministischer Sortierwert (höher = wichtiger)
    # UI-03: True, wenn Titel/Text auf einer ausdrücklichen Inseratangabe beruhen -- auch wenn die Aktion an einem
    # Datenbank-Wartungspunkt hängt ("Gibt es eine Rechnung zum laut Inserat ... angegebenen Wechsel ..."). Die
    # Herkunftsanzeige nennt dann die Inseratangabe statt nur den Datenbankabgleich.
    inseratangabe: bool = False


class Pruefliste(BaseModel):
    """EINE der vier Checklisten — ein eigenständiges, für sich druckbares Arbeitsblatt.

    Bewusst zwei getrennte Listen statt einer gemischten (§12): fahrzeugspezifische
    Punkte stehen im Produkt ZUERST ("Bei diesem Fahrzeug besonders wichtig"), der
    allgemeine Prüfstandard danach. Sie werden NICHT vorab zusammengeworfen — die
    Trennung ist die eigentliche Aussage.

    Print-/PDF-Bereitschaft: Diese Klasse trägt alles, was ein Renderer für EIN
    Arbeitsblatt braucht (Bereich, Titelzeile, Fahrzeugbezeichnung, Punkte). Es gibt
    bewusst KEIN übergeordnetes Sammel-Exportobjekt und keine kombinierte Liste: das
    Produktkonzept sind vier getrennte praktische Arbeitsblätter, die einzeln
    ausgedruckt und einzeln abgehakt werden. Ein gemeinsamer Export könnte später
    zusätzlich entstehen, ist hier aber ausdrücklich nicht vorbereitet.
    """
    bereich: str                       # "besichtigung" | "probefahrt" | "verkaeuferfragen" | "dokumente"
    export_title: str                  # Überschrift des Arbeitsblatts, z.B. "Besichtigungs-Checkliste"
    # Kurzbezeichnung des Fahrzeugs für die Kopfzeile des Ausdrucks, z.B.
    # "BMW 3er G20 (2020)". None, wenn nicht einmal Marke/Modell bekannt sind.
    fahrzeug: str | None = None
    fahrzeugspezifisch: list[Kaufaktion] = Field(default_factory=list)
    basis: list[Kaufaktion] = Field(default_factory=list)


class Kaufaktionen(BaseModel):
    """P1-3 — der vollständige Prüfplan: vier eigenständige Checklisten.

    Additiv: alte gespeicherte Checks ohne dieses Feld bleiben gültig (dann vier
    leere Prüflisten). Leere Listen sind ein zulässiges, ehrliches Ergebnis — ohne
    belastbare Evidence wird kein fahrzeugspezifischer Punkt erfunden; die
    Basis-Checkliste steht trotzdem zur Verfügung.
    """
    besichtigung: Pruefliste = Field(
        default_factory=lambda: Pruefliste(bereich="besichtigung",
                                           export_title="Besichtigungs-Checkliste"))
    probefahrt: Pruefliste = Field(
        default_factory=lambda: Pruefliste(bereich="probefahrt",
                                           export_title="Probefahrt-Checkliste"))
    verkaeuferfragen: Pruefliste = Field(
        default_factory=lambda: Pruefliste(bereich="verkaeuferfragen",
                                           export_title="Fragen an den Verkäufer"))
    dokumente: Pruefliste = Field(
        default_factory=lambda: Pruefliste(bereich="dokumente",
                                           export_title="Dokumenten-Checkliste"))


class WebVehicleIdentity(BaseModel):
    """Technischer Web-Fallback — die per Webrecherche BELEGTE Fahrzeugidentität.

    Entsteht nur, wenn der DB-Pfad kein belastbares Profil liefert (echter Miss oder
    Identity-Trust-Gate schlägt an) UND die Recherche das Fahrzeug als reales
    Serienfahrzeug bestätigt.

    Abgrenzung zur DB-Baureihe: Hier gibt es KEINE `baureihe_id`. Ein reales
    Fahrzeug, das VIRA nicht kennt, bekommt auch keine erfundene lokale ID — es
    wird für DIESEN Check temporär beschrieben, nicht in den Bestand aufgenommen.
    `belegt=False` heißt ausdrücklich: die Eingabe ließ sich NICHT als reales
    Fahrzeug bestätigen (Fantasiebezeichnung) — dann bleiben alle Detailfelder leer
    und es entsteht keine fahrzeugspezifische Aussage.
    """
    belegt: bool = False
    marke: str | None = None
    modell: str | None = None
    generation: str | None = None
    bauzeitraum_von: int | None = None
    bauzeitraum_bis: int | None = None
    motor: str | None = None
    kraftstoff: str | None = None
    leistung_ps: int | None = None
    confidence: str = "niedrig"          # "hoch" | "mittel" | "niedrig"
    # Wie viele UNABHÄNGIGE Domains die Identität gestützt haben — die Grundlage
    # der `confidence` und zugleich der Schutz gegen eine einzelne SEO-Seite.
    belegende_domains: int = 0
    quellen: list[EvidenceQuelle] = Field(default_factory=list)
    # Identity-Hardening (Folgeauftrag): welcher Beleg-Pfad griff —
    # "zwei_domain" (bestehend) | "primaerquelle" (neu, NUR Marke+Modell,
    # siehe app/technical_research.py `_identitaet_belegt()`) | None (nicht belegt).
    identitaets_pfad: str | None = None
    # Identitäts-Diagnose (nur Log, nie serialisiert): je Feld die bereits berechneten Quellen-/Konsensentscheidungen dieser
    # Auswertung (`werte_identitaet_aus`), damit `_log_identitaet_felder` sie ohne zweite Extraktion protokollieren kann.
    diagnose: dict | None = Field(default=None, exclude=True)
    # ── KaufCheck-Final-Stabilization: Identität aus Quellentexten ───────────
    # Generationsnummer ("4. Generation") getrennt vom Code ("ND").
    generation_nummer: str | None = None
    # `generation` bleibt der EINE, chassiscode-förmige Anzeigewert, den
    # bestehende Verbraucher (`_fremde_generation()`, `empfehlungs_policy.py`)
    # erwarten -- NIE eine Ordinalangabe.
    # `generation_cluster`/`generation_nachweisweg`: ein früherer
    # Nachweisweg B (`_generation_cluster_ableiten()`) führte mehrere
    # unterschiedlich geschriebene Codes ohne positiven Verknüpfungsbeleg zu
    # EINEM Cluster zusammen, sobald kein Beleg sie zeitlich ausschloss --
    # Abwesenheit eines Widerspruchs als Zugehörigkeitsbeleg behandelt. Per
    # ENFAL-Korrektur ("Ableitung braucht positive Zuordnung, nicht nur
    # fehlenden Widerspruch", 2026-11) ENTFERNT: `generation_cluster` trägt
    # seither nie mehr als `[generation]` (wenn gesetzt) bzw. `[]`;
    # `generation_nachweisweg` nie mehr als "quelle" (Nachweisweg C, exakte
    # Zeichenkette) oder None. Beide Felder bleiben als Schnittstelle für
    # `_fremde_generation()` erhalten, falls ein künftiger, auf echtem
    # Verknüpfungsbeleg beruhender Nachweisweg entsteht.
    # `generation_nutzerabgleich`: NUR Transparenz, NIE Evidenz --
    # "uebereinstimmend" | "abweichend" | None, ob eine rein formbasiert aus
    # dem Modellfeld abgetrennte Nutzerangabe (`auxiliary_code`) zu einer
    # bereits UNABHÄNGIG (Nachweisweg C) bestätigten Generation passt. Eine
    # bloß übereinstimmende Nutzerangabe bestätigt für sich allein NIE etwas.
    generation_cluster: list[str] = Field(default_factory=list)
    generation_nachweisweg: str | None = None
    generation_nutzerabgleich: str | None = None
    # ENFAL-Folgeauftrag ("belegte Herstellerkennung gegenüber abweichenden
    # Drittbezeichnungen einordnen", 2026-11): wenn `generation_nachweisweg`
    # den neuen Wert "herstelleridentifikation" trägt (s.
    # `_generation_herstelleridentifikation_vorrang()`), listet dieses Feld
    # die exakt anderen, nicht gewählten Codestrings mit ihrer Herkunft
    # (Domains) auf -- NIEMALS in `generation_cluster` übernommen (keine
    # Codegleichsetzung). Reine Transparenz: welche abweichende
    # Drittbezeichnung existiert, woher sie stammt -- nicht, dass sie falsch
    # oder dasselbe Fahrzeug wäre.
    generation_abweichende_kennungen: list[dict] = Field(default_factory=list)
    # N16: nur bei Herstellerdokument + unabhängigem Rollenbeleg. Je Eintrag
    # {"rolle": "kennung_herstellerdokument" | "baureihe_rollenbeleg", "domain", "url"}.
    # Ältere gespeicherte Ergebnisse haben das Feld nicht (Default leer).
    generation_belege: list[dict] = Field(default_factory=list)
    antrieb: str | None = None
    # Release-Hardening (Root Cause 5, Stufe 2): Elektrifizierungsgrad ("ICE" |
    # "MHEV" | "PHEV" | "BEV" | "HEV", app/kraftstoff_powertrain.py) — NUR aus
    # ausdrücklichen Elektrifizierungswörtern einer Quelle (nie aus `kraftstoff`
    # abgeleitet: "Benzin" sagt nichts über Hybridisierung). Getrennt von
    # `antrieb` (Front/Heck/Allrad — eine andere Achse).
    powertrain: str | None = None
    getriebe: str | None = None
    getriebe_detail: str | None = None
    motorcode: str | None = None
    # Per Konsens akzeptierte Feldwerte für die kanonische Identität:
    # {feld: {"value", "confidence", "domains", "detail"}} — nur aus
    # Quellentexten extrahiert, nie aus der Nutzereingabe kopiert.
    feldwerte: dict = Field(default_factory=dict)
    # "hoch" | "mittel" | "niedrig": wie gut die Identität INSGESAMT belegt ist
    # (Marke/Modell + Generation + Motorisierung).
    identitaet_konfidenz: str = "niedrig"
    akzeptierte_claims: list[dict] = Field(default_factory=list)
    abgelehnte_claims: list[dict] = Field(default_factory=list)


class WebFakt(BaseModel):
    """Ein EINZELNER, quellengebundener technischer Fakt aus der Webrecherche.

    Kein Fakt ohne Quelle: `quellen` ist für jeden hier entstehenden Eintrag
    verpflichtend befüllt (der Provider verwirft Kandidaten ohne belastbare URL).
    Das unterscheidet diese Schicht von einer bloßen LLM-Erinnerung.

    `kategorie` bleibt bewusst getrennt von den DB-Kategorien (siehe
    app/technical_research.py): eine Web-Schwachstelle wird nie als
    DB-Schwachstelle ausgegeben.
    """
    kategorie: str                       # "schwachstelle" | "rueckruf" | "wartung"
    bauteil: str | None = None           # normalisiertes Bauteil, wenn erkennbar
    aussage: str                         # der konkrete Fakt in einem Satz
    confidence: str = "niedrig"          # "hoch" | "mittel" | "niedrig"
    # Nur bei Rückrufen: dieselbe konservative Semantik wie app/recall_filter.py —
    # ohne FIN-Prüfung nie "betrifft dieses Fahrzeug".
    applicability: str | None = None
    quellen: list[EvidenceQuelle] = Field(default_factory=list)
    # Geltungsbereich laut Quelle ("frühe Baujahre", "2015-2017") und ob er
    # DIESES Fahrzeug abdeckt: "covered" | "unresolved" (None = ohne Einschränkung).
    geltungsbereich: str | None = None
    geltung_fuer_fahrzeug: str | None = None
    # Release-Hardening: nur bei kategorie=="rueckruf" befuellt. Alle
    # betroffenheits-tragenden Saetze des Quellartikels (nicht nur der eine Satz
    # in `aussage`) — die normalisierte Scope-Grundlage, die
    # app.recall_filter.rueckruf_scope liest (`scope_text`). Ohne dieses Feld
    # sah die zentrale Applicability-Policy nur den EINEN gewaehlten
    # Anzeige-Satz; ein Kraftstoff-/Leistungs-/Motorcode-Scope im NACHBARSATZ
    # desselben Artikels blieb fuer sie unsichtbar.
    scope_text: str | None = None
    # Nur bei einem Rückruf aus einem STRUKTURIERTEN Rückrufdatensatz (z.B. ADAC-Tabelle):
    # die Rohfelder genau dieses Datensatzes (datum, anlass, modelle, variante, bauzeitraum,
    # anzahl, ...). Grundlage für den strukturierten Abgleich mit einem amtlichen Eintrag
    # (app/rueckruf_abgleich.py) -- nie für eine Betroffenheits- oder Durchführungsaussage.
    rueckruf_datensatz: dict | None = None
    # Adaptive-Evidence-Research (Folgeauftrag): optionale, zusätzliche
    # Beleglage-Kennzeichnung NEBEN `confidence` -- `confidence` bleibt die
    # bestehende dreistufige Quellenlage-Achse (hoch/mittel/niedrig), dieses
    # Feld markiert NUR den einen Spezialfall "mehrere unabhängige Quellen,
    # aber kein Herstellerbeleg" (>=3 Source Families, s.
    # app/technical_research.py `_wartung_candidate_fakten`/
    # `_schwachstelle_candidate_fakten`), damit der Bericht die exakte,
    # vom Produkt vorgegebene Formulierung zeigen kann ("mehrfach aus
    # unabhängigen Quellen berichtet"/"...genannt") -- NIE "verifiziert".
    # None = normaler Pfad (Haupt-Fakt oder Candidate-Anreicherung).
    beleglage: str | None = None
    # ENFAL-Folgeauftrag ("regionale Evidenz aus dem Dokument statt aus der
    # Domainendung", 2026-11): s. Insight-Feld gleichen Namens -- nur hier
    # erstmals BEFÜLLT (app/technical_research.py `_wartung_marktvorbehalt()`,
    # ausschließlich kategorie=="wartung"), von app/evidence.py unverändert
    # an das Insight durchgereicht.
    herkunftsregion: str | None = None
    regionale_geltung: str | None = None
    # N12-Fix: s. Insight-Feld gleichen Namens -- nur hier erstmals BEFÜLLT
    # (app/technical_research.py `_extrahiere_fakten()`, ausschließlich
    # kategorie=="wartung"), von app/evidence.py unverändert an das Insight
    # durchgereicht.
    technische_bedingung: str | None = None
    technische_bedingung_status: str | None = None
    # N13-Fix: s. Insight-Feld gleichen Namens -- nur hier erstmals BEFÜLLT
    # (app/technical_research.py `_extrahiere_fakten()`, ausschließlich
    # kategorie=="wartung"), von app/evidence.py unverändert an das Insight
    # durchgereicht.
    taetigkeit: str | None = None
    # KCR-07: s. Insight-Feld gleichen Namens (nur kategorie=="rueckruf").
    aktionsart: str | None = None


class TechnischeRecherche(BaseModel):
    """Ergebnis EINES technischen Web-Fallback-Laufs — rein request-bezogen.

    Wird NICHT persistiert und ändert nichts an der Datenbank (kein Baureihen-
    Import, kein Überschreiben, kein `verification`-Upgrade). Der Kontext gilt
    ausschließlich für den laufenden Check.
    """
    # Warum der Fallback lief — einer der TRIGGER_*-Werte aus
    # app/technical_research.py ("db_miss", "identitaet_unsicher", "motor_fehlt",
    # "konflikt"). Leer, wenn kein Fallback stattfand.
    ausgeloest_durch: str | None = None
    identitaet: WebVehicleIdentity | None = None
    fakten: list[WebFakt] = Field(default_factory=list)
    # True, wenn der Provider technisch ausgefallen ist (Netzwerk/API). Dann gilt
    # das Ergebnis als unvollständig — es wird aber NIE eine Exception nach oben
    # gereicht, die den Kaufcheck abbrechen würde.
    provider_fehler: bool = False
    # Final-Stabilization: tatsächlich gelaufene Phasen in Reihenfolge
    # ("identitaet", "rueckruf", "technik") und verworfene Web-Fakten mit Grund.
    phasen: list[str] = Field(default_factory=list)
    abgelehnte_fakten: list[dict] = Field(default_factory=list)
    anfragen: int = 0
    # Release-Hardening (Root Cause 6): je Phase ("identitaet"/"rueckruf"/
    # "technik") einer von PHASE_SUCCESS/PHASE_PARTIAL/PHASE_FAILED/
    # PHASE_NOT_RUN (app/technical_research.py). Hält auseinander, was
    # `provider_fehler` (EIN geteiltes Bool über die GANZE Recherche) nicht
    # konnte: "Rückrufrecherche lief, keine Treffer" (SUCCESS, 0 Fakten) vs.
    # "Rückrufrecherche konnte nicht ausgeführt werden" (FAILED) sahen bisher
    # identisch aus — beide "keine Rückruf-Fakten, provider_fehler evtl.
    # False". Additiv: ein leeres Dict (ältere/gefixte Aufrufer) ist ein
    # gültiges, nur unbekanntes Ergebnis — kein Konsument darf ein fehlendes
    # Feld als FAILED lesen.
    phasen_status: dict[str, str] = Field(default_factory=dict)
    # N19 (additiv): Nachsuchen, die wegen des Provider-Budgets NICHT ausgeführt wurden,
    # z.B. [{"kategorie": "schwachstelle", "runde": 2, "geplant": 2, "ausgefuehrt": 1,
    # "budget_uebersprungen": 1}]. Weder leeres Suchergebnis noch Providerfehler: die
    # Abdeckung dieser Kategorie ist unvollständig. Leer = nichts übersprungen.
    nachsuche_uebersprungen: list[dict] = Field(default_factory=list)
    # SW-Diagnose (nur Log-Korrelation): Kennung des Recherchelaufs, mit der der KaufCheck seine Insight-/Ausgabe-
    # Diagnose denselben `sw_diagnose`-Zeilen zuordnet. Nie serialisiert (keine API-/Speicheränderung).
    diagnose_lauf: str | None = Field(default=None, exclude=True)


class Fahrzeugkontext(BaseModel):
    """P1-4 — ergänzender Fahrzeugkontext aus der VIRA-Fahrzeugdatenbank.

    Zweck: Felder nutzbar machen, die im Datenbestand seit jeher gepflegt werden,
    den Kaufcheck aber bislang gar nicht erreicht haben.

    ABGRENZUNG ZU EVIDENCE (der wichtigste Punkt): Dies ist ausdrücklich KEINE
    Evidence. Ein Insight (siehe `insights`) ist eine geprüfte Aussage ÜBER DIESES
    FAHRZEUG mit Herkunft und Confidence — eine Schwachstelle, ein KBA-Rückruf, ein
    Wartungspunkt. Der Fahrzeugkontext hier beschreibt dagegen die BAUREIHE
    allgemein: wie man die Generation erkennt, in welchem Segment sie liegt, welches
    Ölwechsel-Intervall der Hersteller vorsieht. Er begründet keine Aussage über den
    Zustand des Fahrzeugs und taucht deshalb bewusst nicht in `insights` auf und wird
    von keiner Kaufaktion referenziert.

    Vertrauensstufen der Felder (siehe app/fahrzeugkontext.py):
      strukturiert  — `segment`, `wartung_oel_km`
      Freitext      — `erkennung_generation`, `facelift_merkmale`,
                      `wartung_hu_intervall`, `vorgaenger`

    BEWUSST NICHT ENTHALTEN: `kaufberatung`. Das Feld ist nur bei 22 % der Baureihen
    befüllt und werblich formuliert — es wird weder hier ausgegeben noch in den
    Prompt kopiert.

    Alle Felder sind optional und werden nur gesetzt, wenn ein echter Wert vorliegt.
    Es gibt keine Platzhalter und keine "nicht erfasst"-Werte.

    Enthält KEINE berechnete Wartungsfälligkeit (P2-5): `wartung_oel_km` ist das
    Herstellerintervall, nicht die Aussage, dass ein Service ansteht.
    """
    baureihe_id: str | None = None
    generation: str | None = None            # z.B. "G20/G21"
    segment: str | None = None               # z.B. "Mittelklasse" (strukturiert)
    vorgaenger: str | None = None            # aufgelöster Klarname, z.B. "Opel Insignia A"
    erkennung_generation: str | None = None  # Freitext, gekürzt
    facelift_merkmale: str | None = None     # Freitext, gekürzt
    wartung_oel_km: int | None = None        # Richtwert in km aus der Fahrzeugdatenbank
    # RC1: viele Hersteller rechnen das Serviceintervall fahrzeugabhaengig (BMW:
    # Condition Based Service). Der DB-Wert ist dann nur eine Orientierung und
    # darf nicht als starre Herstellervorgabe erscheinen.
    wartung_system: str | None = None        # z.B. "Condition Based Service (CBS)"
    wartung_oel_hinweis: str | None = None   # nutzertauglicher Einordnungssatz
    wartung_hu_intervall: str | None = None  # Freitext, zeitbezogen — NIE gegen km rechnen

    def hat_inhalt(self) -> bool:
        """True, sobald mindestens ein inhaltliches Feld belegt ist.

        `baureihe_id` und `generation` zählen bewusst NICHT mit: beide stehen bereits
        an anderer Stelle in der Antwort (`baureihe_erkannt`) und wären allein kein
        Grund, dem Frontend einen ansonsten leeren Kontextblock zu schicken.
        """
        return any((self.segment, self.vorgaenger, self.erkennung_generation,
                    self.facelift_merkmale, self.wartung_oel_km,
                    self.wartung_hu_intervall))


class Wartungshinweis(BaseModel):
    """P2-5 — EIN Wartungspunkt, dessen hinterlegtes Intervall in der Nähe der
    tatsächlichen Laufleistung dieses Fahrzeugs liegt.

    DER ZENTRALE PUNKT: Dies ist ausdrücklich KEINE Fälligkeitsaussage. VIRA weiß
    NICHT, wann die Arbeit zuletzt durchgeführt wurde — es gibt im gesamten System
    kein Feld dafür (weder im Inserat-Request noch in der Fahrzeugdatenbank; siehe
    app/laufleistung.py, Abschnitt "Was NICHT bekannt ist"). Ein Hinweis sagt
    deshalb immer nur: an dieser Stelle des Fahrzeuglebens ist dieser Wartungspunkt
    RELEVANT, lass dir den Nachweis zeigen. Er sagt nie "fällig", "überfällig" oder
    "nicht gemacht".

    Entsteht ausschließlich aus einer EXISTIERENDEN Evidence (kritischer
    Wartungspunkt der erkannten Motorvariante oder quellengebundener Web-Fakt) mit
    einem konkret auswertbaren Kilometer-Intervall. `wartung_oel_km` aus dem
    Fahrzeugkontext (P1-4) erzeugt NIEMALS einen Wartungshinweis — das Feld ist
    unverified, liegt auf Baureihen- statt Motorebene und trägt keine Quelle.
    """
    bauteil: str
    # "naehert_sich" | "im_bereich" | "darueber" | "entfernt" | "unbewertet". "unbewertet": die Angabe nennt mehrere
    # alternative Kilometerwerte ohne belegte Auswahl -- es wird weder ein Wert gewählt noch "erreicht" ausgegeben.
    # "entfernt" erzeugt einen Hinweis NUR, wenn allein die
    # ZEITFRAGE offen ist (Kilometerpunkt weit entfernt, oder reine Zeitregel mit unbekanntem Alter / an der
    # Altersgrenze) -- sonst GAR KEINEN Hinweis (keine Warnung ohne Anlass).
    status: str
    # Reine ZEIT-Regel (kein Kilometerpunkt in der Quelle): `punkt_km` und `differenz_km` sind dann null -- nie 0, nie
    # ein erfundener Wert. Der Status ist bei einer Zeitregel kein Kilometerstatus: "darueber" = Zeitgrenze nach dem
    # Baujahr belegbar erreicht, "entfernt" = nur die Zeitfrage ist offen (Alter unbekannt oder an der Grenze).
    punkt_km: int | None = None        # unterer/erster Wert des hinterlegten Intervalls
    punkt_bis_km: int | None = None    # oberer Wert, nur bei einer Spanne ("150.000 - 250.000 km")
    # Kilometerstand minus `punkt_km`. Negativ = der Punkt liegt noch voraus.
    differenz_km: int | None = None
    intervall_text: str                # der unveränderte Originaltext der Evidence
    hinweis: str                       # ausformulierter Satz — nie eine Fälligkeitsbehauptung
    herkunft: str                      # "db_wartung" | "web_wartung"
    evidence_id: str                   # IMMER eine existierende Insight-ID (§12)
    quellen: list[EvidenceQuelle] = Field(default_factory=list)
    # N12/N13-Fix (ENFAL-Testabsicherung, 2026-11): von der ursprünglichen
    # Insight unverändert übernommen (s. Insight-Felder gleichen Namens) --
    # dieselbe Tätigkeits-/Anwendbarkeits-Information, die `_aus_wartung()`/
    # `_aus_web_evidence()` (app/kaufaktionen.py) direkt am Insight läsen,
    # steht hier auch für den laufleistungsbezogenen Pfad zur Verfügung, der
    # ausschließlich mit `Wartungshinweis`-Objekten arbeitet.
    taetigkeit: str | None = None
    technische_bedingung: str | None = None
    technische_bedingung_status: str | None = None
    # N21 (Lesbarkeit): strukturierte KURZFORM, aus denselben Regelfeldern erzeugt wie `hinweis` (keine Kappung).
    # `hinweis`, `status` und `intervall_text` bleiben unverändert (Vollansicht, Bericht, ältere Verbraucher).
    # Ältere Antworten tragen diese Felder nicht: Verbraucher fallen dann auf `status`/`hinweis` zurück und
    # erfinden keinen Zeitstatus.
    # `km_status`: "naehert_sich" | "im_bereich" | "darueber" | "entfernt" | "bedingt" (nur unter ungeklärter
    # Voraussetzung, nicht bewertet) | "keine_kmregel" (reine Zeitregel).
    km_status: str | None = None
    km_text: str | None = None
    # `zeit_status`: "erreicht" | "grenzwertig" | "unbekannt" (Baujahr fehlt) | "nicht_erreicht" | "bedingt" |
    # "uneindeutig" (mehrere verschiedene Angaben) | "keine_zeitregel". "erreicht" heißt NUR: die Zeitschwelle ist
    # nach dem Baujahr rechnerisch überschritten -- kein Versäumnis, kein Rückstand.
    zeit_status: str | None = None
    zeit_text: str | None = None
    intervall_kurz: str | None = None        # nur Tätigkeit + Erst-/Folgeintervall (Standardzeile der Karte)
    # N22: die Kurzform beruht auf einer wiederkehrenden Regel ("alle ..."); Karte/Chips sprechen dann nicht von einem
    # "Erstpunkt". None bei älteren Antworten.
    wiederkehrend: bool | None = None
    kurz: str | None = None                  # Tätigkeit, Erst-/Folgeintervall, km-/Zeitstatus in 1-2 Sätzen
    handlung: str | None = None              # konkrete Handlung (Nachweis verlangen), keine Bewertung
    grenzen: list[str] = Field(default_factory=list)   # Marktvorbehalt, ungeklärte Bedingungen, Anwendbarkeit
    regeln: list["WartungsRegelInfo"] = Field(default_factory=list)   # strukturierte Fundstellen (Details)


class WartungsRegelInfo(BaseModel):
    """N21: EINE Fundstelle einer Wartungsaussage in strukturierter Form -- Erst- und Folgeintervall sowie die
    Verknüpfung von Kilometer und Zeit bleiben getrennt, eine bedingte Regel wird nie mit der Grundregel verschmolzen."""
    art: str                                  # "grund" | "bedingt"
    erstintervall: str | None = None          # z. B. "15.000 km oder 1 Jahr"
    folgeintervall: str | None = None         # nur, wenn die Fundstelle ein "Danach ..." nennt und es auswertbar ist
    folge_genannt: bool = False               # die Fundstelle nennt ein Folgeintervall (auch wenn nicht auswertbar)
    # N22: das Intervall ist laut Wortlaut eine Wiederholung ("Alle 60.000 km / 4 Jahre") ohne gesondertes Folge-
    # intervall. `erstintervall` trägt dann den wiederkehrenden Abstand. Default False: ältere Antworten bleiben gültig.
    wiederkehrend: bool = False
    verknuepfung: str | None = None           # "oder" | "und" | "unklar" | None
    einsatz: str | None = None                # "normal" | "erschwert" | "gemischt" | None
    wortlaut: str                             # Wortlaut der Fundstelle (Details)


Wartungshinweis.model_rebuild()


class Laufleistungskontext(BaseModel):
    """P2-5 — Kilometerstand und Fahrzeugalter eingeordnet, plus die daraus
    relevanten Wartungspunkte.

    ABGRENZUNGEN, die dieses Modell trägt:

    * KEINE Preisaussage (§13). Das Modul bekommt weder Marktanalyse noch Preis;
      eine "deswegen günstig/teuer"-Aussage ist strukturell nicht konstruierbar.
      Der Kontext ist bei `completed_no_market` identisch (§14).
    * KEINE Modulo-Fälligkeit (§2). Es wird nie `kilometerstand % intervall`
      gerechnet. Berechnet wird ausschließlich der Abstand zum ERSTEN hinterlegten
      Wartungspunkt.
    * KEINE Scheinpräzision (§4/§5). `fahrzeugalter_jahre` ist ein ganzzahliger
      Näherungswert aus dem Baujahr (kein Erstzulassungsmonat im System),
      `km_pro_jahr` ein auf 100 km gerundeter DURCHSCHNITT seit dem Baujahr — nicht
      die tatsächliche Fahrleistung eines Vorbesitzers in einem einzelnen Jahr.

    Alle Felder sind optional, weil jede Zutat einzeln fehlen kann: ohne Baujahr
    kein Alter, ohne Alter keine km/Jahr, ohne Kilometerstand keine
    Wartungshinweise.

    BEWUSST KEINE qualitative Einordnung von `km_pro_jahr` (z.B. "niedrig" /
    "durchschnittlich" / "erhöht"): im Projekt existiert dafür keine belastbare
    fachliche Schwellenbasis (kein ADAC-/DAT-/KBA-Referenzwert, keine zitierte
    Quelle) — nur zwei interne Heuristik-Literale aus Phase 2
    (app/key_findings.py, für eine einzelne "unterdurchschnittlich"-Meldung).
    Eine dritte, daraus gespiegelte Grenze für "erhöht" wäre eine frei
    erfundene Universalgrenze gewesen. Ausgegeben wird nur die berechnete
    Zahl — siehe app/laufleistung.py.
    """
    kilometerstand: int | None = None
    fahrzeugalter_jahre: int | None = None
    km_pro_jahr: int | None = None
    wartungshinweise: list[Wartungshinweis] = Field(default_factory=list)
    # Ehrlichkeits-Marker und zugleich die wichtigste Einzelaussage dieses Modells:
    # Der letzte tatsächliche Service ist VIRA nicht bekannt. Das Feld ist
    # aktuell IMMER False — es existiert keine Datenquelle, die es True machen
    # könnte (siehe Wartungshinweis). Es steht trotzdem explizit da, damit
    # Frontend und Prompt die Unwissenheit ausdrücken können, statt sie zu
    # verschweigen.
    letzter_service_bekannt: bool = False
    # Die Servicehistorie-ANGABE des Inserats (app/servicehistorie.py) — der einzige
    # Hinweis, den es auf den Wartungsstand überhaupt gibt. Sie macht
    # `letzter_service_bekannt` NICHT True: eine Behauptung im Inserat ist kein
    # Servicedatum. Sie steuert aber, wie streng die Wartungsbewertung formuliert
    # werden darf (siehe app/laufleistung.py::prompt_block).
    servicehistorie: str | None = None
    # Eine im Inseratstext AUSDRÜCKLICH genannte letzte Wartung
    # (app/wartungsangabe.py), z.B. "bei rund 72.000 km". Wie `servicehistorie`
    # eine Angabe des Inserats: sie macht `letzter_service_bekannt` NICHT True,
    # verschiebt aber die Grenze des Sagbaren.
    letzte_wartung_angabe: str | None = None

    def hat_inhalt(self) -> bool:
        # `servicehistorie` steht hier BEWUSST nicht: allein aus einer Angabe zur
        # Servicehistorie entsteht kein Laufleistungskontext. Sie schärft einen
        # vorhandenen Kontext, sie erzeugt keinen neuen.
        return any((self.kilometerstand, self.fahrzeugalter_jahre,
                    self.km_pro_jahr, self.wartungshinweise))


# ---------- Kauf-Check ----------

class KaufCheckResponse(BaseModel):
    vehicle_identity: dict | None = None
    accident_status: str | None = None
    datenbasis: list[str] = Field(default_factory=list)
    # KaufCheck-Final-Stabilization (additiv; alte Checks laden weiter):
    # EINE Empfehlungsentscheidung (app/empfehlungs_policy.py) und EINE
    # deduplizierte Fahrzeugbezeichnung (app/anzeige.py) — das Frontend rendert,
    # interpretiert nicht neu.
    recommendation_state: str | None = None       # "NORMAL" | "LIMITED_ANALYSIS" | "INSUFFICIENT_IDENTITY"
    empfehlung_anzeige: str | None = None
    empfehlung_hinweis: str | None = None
    # N18 (additiv; ältere Checks besitzen das Feld nicht): Datenarten, zu denen die
    # Technikrecherche lief, aber nichts Belastbares lieferte (z.B. ["Schwachstellen",
    # "Wartung"]). Nicht leer = die Empfehlung ist KEINE Freigabe zu diesen Themen;
    # das Frontend zeigt dann eine neutrale Hinweisbox statt der Kauf-Optik.
    technik_datenluecke: list[str] | None = None
    # N19 (additiv): wegen des Provider-Budgets nicht ausgeführte Nachsuchen
    # (Kategorie, Runde, geplant/ausgeführt/übersprungen). Leer = nichts übersprungen.
    nachsuche_uebersprungen: list[dict] = Field(default_factory=list)
    identitaet_aufloesung: dict | None = None
    anzeige_titel: str | None = None
    risiko_titel: str = "Relevante Risiken und Hinweise"
    bericht: str                                   # Markdown-Bericht
    empfehlung: str                                # "kaufen" | "kaufen_nach_besichtigung" | "nur_mit_werkstattpruefung" | "preis_nachverhandeln" | "hohes_risiko" | "finger_weg" | "unbekannt"
    preis_bewertung: str                           # "extrem_guenstig" | "guenstig" | "marktgerecht" | "teuer" | "extrem_teuer" | "unbekannt"
    marktpreis_min: int | None = None              # EUR
    marktpreis_max: int | None = None              # EUR
    baureihe_erkannt: str | None = None            # DB-ID der erkannten Baureihe
    motor_erkannt: str | None = None               # DB-ID der erkannten Motorvariante
    quelle: str                                    # "datenbank" | "web" | "gemischt"
    vertrauen: str                                 # "hoch" | "mittel" | "niedrig"
    belege: list[Any] = Field(default_factory=list)
    # Phase 1: strukturierte, nachvollziehbare Erkenntnisse (additiv, backward-compatible).
    insights: list[Insight] = Field(default_factory=list)
    # Phase 1 Schicht B: welche vorhandenen Insight-IDs (siehe `insights`) die jeweilige
    # LLM-Entscheidung stützen. Backend-validiert — enthält nur existierende IDs.
    empfehlung_evidence_ids: list[str] = Field(default_factory=list)
    # RC1: deterministische Begründung der Empfehlung — getrennt von den Risiken.
    empfehlung_gruende: list[str] = Field(default_factory=list)
    # RC1: HU-Termin, datumssicher gegen "heute" bewertet (app/hu_termin.py).
    hu_pruefung: dict | None = None
    preis_evidence_ids: list[str] = Field(default_factory=list)
    risiko_evidence_ids: list[str] = Field(default_factory=list)
    # Phase 2: verdichtete Kern-Erkenntnisse ("Das solltest du wissen"), max. 5,
    # deterministisch aus den obigen Daten. Additiv -> alte Checks ohne dieses Feld
    # laden weiter (Default []).
    key_findings: list[KeyFinding] = Field(default_factory=list)
    # Reliability-Sprint: kanonisches, deterministisches Preisurteil (§6/§7/§13).
    # Alle Preis-Ausgaben leiten sich hieraus ab. None nur bei Alt-Checks.
    price_assessment: PriceAssessment | None = None
    # Ergebnis des KAUFCHECKS (nicht der Marktrecherche — die bewertet
    # app/marktrecherche.research_status separat und unverändert weiter):
    #   "completed_high"       — Normalfall, belastbarer Marktvergleich
    #   "completed_medium"     — belastbar, aber eingeschränkte Marktabdeckung
    #   "completed_no_market"  — P0-1: Check fachlich VOLLSTÄNDIG abgeschlossen
    #                            (Fahrzeug, Schwachstellen, Rückrufe, Insights,
    #                            Empfehlung), aber KEIN belastbarer Marktpreis.
    #                            Preisfelder sind dann zwingend leer:
    #                            marktpreis_min/max = None, preis_bewertung =
    #                            "unbekannt", price_assessment.verdict =
    #                            "unbekannt". Das ist KEIN Fehler und löst KEINE
    #                            Kontingent-Rückerstattung aus.
    # Identity-Trust-Gate: wie verlässlich die erkannte Baureihe ist.
    #   "hoch"    — exakter Modelltreffer, exakter Motor-/Verkaufsbezeichnungs-
    #               treffer, genannte Generation, oder Substring mit ausschließlich
    #               bekannten Aufbauwörtern ("3er Touring"). Voller Funktionsumfang.
    #   "niedrig" — nur ein Teiltreffer, mehrdeutig, oder das Baujahr widerspricht
    #               dem Bauzeitraum. Dann entstehen KEINE fahrzeugspezifischen
    #               Aussagen: `baureihe_erkannt` bleibt leer, `insights`,
    #               `key_findings` und die fahrzeugspezifischen Kaufaktionen sind
    #               ohne DB-Befund. Die Basis-Checklisten bleiben vollständig.
    # Unterscheidet sich von `vertrauen`: das bewertet die Quellenlage
    # (DB/Web/gemischt), dies die Fahrzeug-Zuordnung selbst.
    identitaet_konfidenz: str = "hoch"
    # Warum die Zuordnung so bewertet wurde — eine der MATCH_*-Konstanten aus
    # app/car_lookup.py ("exact", "motor_alias", "generation_match", "strong",
    # "ambiguous", "substring_only", "token_inner", "marke_only", "no_match").
    identitaet_match_art: str | None = None
    # Technischer Web-Fallback: woher die TECHNISCHEN Fahrzeugdaten dieses Checks
    # stammen. Bewusst getrennt von `quelle` (das bewertet die Gesamtlage inkl.
    # Marktdaten) und von `vertrauen`:
    #   "db"          — belastbares DB-Profil, kein technischer Fallback nötig
    #   "db_plus_web" — DB-Profil vorhanden UND gezielt per Web ergänzt
    #   "web"         — kein DB-Profil, Fahrzeug per Webrecherche belegt
    #   "partial"     — weder belastbares DB-Profil noch belegte Web-Identität;
    #                   der Check läuft mit Nutzerangaben + Basis-Prüfplänen weiter
    # Das Frontend kann daraus später "Daten aus der VIRA-Datenbank" vs. "durch
    # aktuelle Webrecherche ergänzt" transparent machen.
    technical_coverage: str = "db"
    # Die per Webrecherche belegte Identität, falls ein Fallback lief. None, wenn
    # kein Fallback nötig war oder nichts belegt werden konnte.
    web_identitaet: WebVehicleIdentity | None = None
    # P1-4: ergänzender Fahrzeugkontext aus der Fahrzeugdatenbank (Segment,
    # Generations-/Facelift-Merkmale, Vorgänger, Wartungsintervalle). Additiv und
    # optional -> alte Checks ohne dieses Feld laden weiter (Default: None).
    # Ausdrücklich KEINE Evidence und keine Wartungsfälligkeit — siehe Fahrzeugkontext.
    fahrzeugkontext: Fahrzeugkontext | None = None
    # P2-5: Laufleistungs- und Wartungskontext (Alter, km/Jahr, relevante
    # Wartungspunkte). Additiv und optional -> alte Checks ohne dieses Feld laden
    # weiter (Default: None). Enthält KEINE Fälligkeitsaussage und KEINE
    # Preisaussage — siehe Laufleistungskontext.
    laufleistungskontext: Laufleistungskontext | None = None
    # P1-3: deterministische Kaufaktionen (Besichtigung/Probefahrt/Verkäuferfragen/
    # Dokumente), abgeleitet aus denselben Insights/Inserat-Daten wie key_findings.
    # Additiv -> alte Checks ohne dieses Feld laden weiter (Default: vier leere Listen).
    kaufaktionen: Kaufaktionen = Field(default_factory=Kaufaktionen)
    # "research_failed" wird vom Kaufcheck NICHT mehr ausgeliefert (der
    # Verkaufscheck nutzt es weiterhin — dort IST der Marktpreis das Produkt).
    # Default für Alt-Checks: completed_high.
    research_status: str = "completed_high"
    # Grobe KI-Preisschätzung (app/ki_preisschaetzung.py): {von_eur, bis_eur, label, quelle}
    # oder None. KEIN Marktpreis, kein Urteil; Altberichte ohne das Feld bleiben gültig.
    ki_preisschaetzung: dict[str, Any] | None = None
    # Security Block 2 (P1-4): serverseitig ausgestellter Nachweis, dass DIESER
    # Lauf wirklich stattgefunden hat. Das Frontend reicht ihn beim Speichern an
    # POST /checks zurueck; nur damit gilt ein gespeicherter Check als echt.
    lauf_id: str | None = None
    # HIST-2A: ID des serverseitig gespeicherten Checks (None = nicht gespeichert)
    # und der Speicherzustand: "gespeichert" | "ausstehend" | "fehlgeschlagen".
    check_id: int | None = None
    speicher_status: str | None = None


# ---------- Verkaufs-Check ----------

class VerkaufsCheckRequest(LaufFelder):
    marke: str | None = Field(default=None, max_length=100)
    modell: str | None = Field(default=None, max_length=100)
    baujahr: int | None = None
    kilometerstand: int | None = None
    motor: str | None = Field(default=None, max_length=200)
    kraftstoff: str | None = Field(default=None, max_length=100)
    getriebe: str | None = Field(default=None, max_length=60)        # "Automatik" | "Schaltgetriebe" | ...
    farbe: str | None = Field(default=None, max_length=60)
    ausstattung: list[str] = Field(default_factory=list, max_length=100)
    beschreibung: str | None = Field(default=None, max_length=_MAX_TEXT_LEN)        # Zustand, Besonderheiten (Nichtraucher, Scheckheft, ...)
    # Phase 4: der tatsächliche, vom Verkäufer eingegebene Inserats-Beschreibungstext
    # (Freitext). Getrennt von `beschreibung` (Zustands-Label) und `freitext`
    # (Alt-Feld, das die strukturierten Felder ERSETZT — siehe _format_fahrzeug).
    # Wird für die Widerspruchsprüfung (Beschreibung vs. Strukturdaten) genutzt.
    inserat_text: str | None = Field(default=None, max_length=_MAX_TEXT_LEN)
    inserat_titel: str | None = Field(default=None, max_length=200)                 # vom Nutzer eingegebener Titel (optional)
    maengel: list[str] = Field(default_factory=list, max_length=100)  # bekannte Mängel / anstehende Reparaturen
    preis_vorstellung: int | None = None   # eigene Preisvorstellung des Verkäufers (optional)

    # Zusätzliche Angaben — verbessern die Preiseinschätzung deutlich
    unfallfrei: str | None = Field(default=None, max_length=20)      # "ja" | "nein" | "unbekannt"
    vorbesitzer: int | None = None
    tuev_bis: str | None = Field(default=None, max_length=20)        # z.B. "06/2027"
    scheckheftgepflegt: bool | None = None

    @field_validator("tuev_bis")
    @classmethod
    def _hu_normalisieren(cls, v):
        from app.hu_termin import normalisiere_hu
        return normalisiere_hu(v)

    # ── VerkaufsCheck RC1: weitere OPTIONALE Angaben ("verbessern dein Ergebnis").
    # Alle additiv mit Default None: alte Clients und gespeicherte Checks laden
    # unveraendert. Strukturierte Felder sind KANONISCH; der Beschreibungstext
    # ueberschreibt sie nie (Widersprueche werden nur gemeldet, app/inserat.py).
    # Auswahlwerte bleiben bewusst tolerante Strings (unbekannter Wert -> ignoriert,
    # kein 422 fuer aeltere Frontends); normalisiert in app/verkaufsplan.py.
    erstzulassung: str | None = Field(default=None, max_length=20)   # "MM/JJJJ"
    variante: str | None = Field(default=None, max_length=100)       # Ausstattungslinie, z.B. "GTI"
    karosserie: str | None = Field(default=None, max_length=60)
    antrieb: str | None = Field(default=None, max_length=30)         # "Front" | "Heck" | "Allrad"
    schluessel_anzahl: int | None = Field(default=None, ge=0, le=10)
    letzter_service_datum: str | None = Field(default=None, max_length=20)
    letzter_service_km: int | None = Field(default=None, ge=0, le=2_000_000)
    wartungsnachweise: str | None = Field(default=None, max_length=20)  # "vollstaendig" | "teilweise" | "keine"
    zweiter_radsatz: bool | None = None
    reifen_zustand: str | None = Field(default=None, max_length=20)  # "neuwertig" | "gut" | "mittel" | "abgefahren"
    import_status: str | None = Field(default=None, max_length=20)   # "nein" | "import" | "reimport"
    tuning: str | None = Field(default=None, max_length=500)          # Umbauten/Tuning, frei
    vorschaeden: str | None = Field(default=None, max_length=500)     # Nachlackierungen/Vorschaeden, frei
    zustand_innen: str | None = Field(default=None, max_length=20)   # "sehr_gut" | "gut" | "gebrauchsspuren" | "maengel"
    zustand_aussen: str | None = Field(default=None, max_length=20)
    technische_maengel: list[str] = Field(default_factory=list, max_length=50)
    optische_maengel: list[str] = Field(default_factory=list, max_length=50)
    plz: str | None = Field(default=None, max_length=10)
    verkaufsziel: str | None = Field(default=None, max_length=20)     # "schnell" | "ausgewogen" | "maximal"
    preis_untergrenze: int | None = Field(default=None, ge=0, le=10_000_000)

    @field_validator("erstzulassung", "letzter_service_datum")
    @classmethod
    def _monat_jahr(cls, v):
        from app.hu_termin import normalisiere_hu
        return normalisiere_hu(v)

    @model_validator(mode="after")
    def _maengel_zusammenfuehren(self):
        """Getrennt erfasste technische/optische Mängel zusätzlich in `maengel`
        führen: Faktenschutz der Inseratsoptimierung (`_maengel_ehrlich`),
        Inseratsanalyse und Prompt lesen weiterhin dieses eine Feld."""
        bekannt = {m.strip().lower() for m in self.maengel}
        for m in [*self.technische_maengel, *self.optische_maengel]:
            if m.strip() and m.strip().lower() not in bekannt:
                self.maengel.append(m.strip())
                bekannt.add(m.strip().lower())
        return self

    freitext: str | None = Field(default=None, max_length=_MAX_TEXT_LEN)            # alternative Freitexteingabe
    bild_base64: str | None = Field(default=None, max_length=_MAX_BILD_B64_LEN)


# ---------- Phase 4: Inseratsanalyse & -optimierung (Seller-Tools) ----------

class FehlendeAngabe(BaseModel):
    """Eine im Inserat fehlende Angabe, nach Wichtigkeit kategorisiert.

    `wichtigkeit` ist deterministisch vergeben (kein LLM): "kritisch" | "wichtig" |
    "optional". `feld` ist der nutzerlesbare Name (z.B. "TÜV/HU").
    """
    feld: str
    wichtigkeit: str                  # "kritisch" | "wichtig" | "optional"


class ListingAnalyse(BaseModel):
    """Deterministische Qualitätsanalyse des Inserats (Phase 4).

    Erzeugt KEINE neue Wahrheit und KEINEN erfundenen KI-Score: Vollständigkeit ist
    ein transparenter Zählwert (`vorhanden`/`gesamt`), das Label leitet sich fest
    daraus ab. Alle Listen enthalten nur, was aus den Eingaben oder den geprüften
    Strukturdaten belegbar ist. Additiv/backward-compatible — alte Checks besitzen
    das Feld nicht (Default None).
    """
    qualitaet: str                    # "sehr_gut" | "gut" | "verbesserbar" | "unvollstaendig"
    vorhanden: int                    # Anzahl vorhandener wichtiger Angaben
    gesamt: int                       # Gesamtzahl geprüfter wichtiger Angaben
    staerken: list[str] = Field(default_factory=list)          # Vertrauensfaktoren (belegt)
    verkaufsargumente: list[str] = Field(default_factory=list) # aus Ausstattung/Daten (max ~6)
    fehlende_angaben: list[FehlendeAngabe] = Field(default_factory=list)
    probleme: list[str] = Field(default_factory=list)          # Widersprüche / schwache Angaben
    verbesserungen: list[str] = Field(default_factory=list)    # konkrete Handlungsempfehlungen
    preis_hinweis: str | None = None
    titel_vorschlag: str | None = None                         # deterministisch aus Strukturdaten
    # Nur EXISTIERENDE Insight-IDs (Marktvergleich) — leer, wenn keine passt.
    evidence_ids: list[str] = Field(default_factory=list)


class InseratOptimierung(BaseModel):
    """LLM-erzeugte, FAKTEN-GEPRÜFTE optimierte Inseratsversion (Phase 4).

    Der LLM ist ausschließlich Textersteller. Vor der Rückgabe wird der Text gegen
    die Eingangsdaten geprüft (`pruefe_fakten`): unbelegte Positiv-Behauptungen
    (unfallfrei, Scheckheft, TÜV neu, Vorbesitzer, nicht genannte Ausstattung)
    werden entfernt/neutralisiert, bekannte Mängel bleiben ehrlich enthalten.
    """
    titel: str
    beschreibung: str
    generiert_am: str | None = None   # ISO-Zeitstempel (für Anzeige/Persistenz)
    # Transparenz: welche Aussagen der Fakten-Schutz entfernt/neutralisiert hat.
    entfernte_behauptungen: list[str] = Field(default_factory=list)


class VerkaufsCheckResponse(BaseModel):
    bericht: str                                   # Markdown-Bericht
    schnellverkaufs_preis: int | None = None       # unteres Ende — zügiger Verkauf (= Marktvergleich-Untergrenze)
    maximal_preis: int | None = None               # oberes realistisches Ende (= Marktvergleich-Obergrenze)
    empfohlener_preis: int | None = None           # empfohlene Mitte (= Marktmedian)
    # §11: KEINE scheinpräzisen Tageszahlen mehr, wenn keine belastbaren historischen
    # Standzeitdaten vorliegen — bleiben None. Stattdessen Vermarktungs-KATEGORIEN.
    verkaufsdauer_tage_schnell: int | None = None
    verkaufsdauer_tage_maximal: int | None = None
    # §11: Vermarktungsdauer als Kategorie ("voraussichtlich schneller" |
    # "durchschnittliche Vermarktungsdauer" | "wahrscheinlich längere Vermarktung").
    verkaufsdauer_schnell: str | None = None
    verkaufsdauer_empfohlen: str | None = None
    verkaufsdauer_maximal: str | None = None
    marktpreis_min: int | None = None              # Markt-Untergrenze aus Web
    marktpreis_max: int | None = None              # Markt-Obergrenze aus Web
    baureihe_erkannt: str | None = None
    motor_erkannt: str | None = None
    quelle: str
    vertrauen: str
    belege: list[Any] = Field(default_factory=list)
    # Phase 1: strukturierte, nachvollziehbare Erkenntnisse (additiv, backward-compatible).
    insights: list[Insight] = Field(default_factory=list)
    # Phase 1 Schicht B: welche vorhandenen Insight-IDs (siehe `insights`) die jeweilige
    # LLM-Entscheidung stützen. Backend-validiert — enthält nur existierende IDs.
    preis_evidence_ids: list[str] = Field(default_factory=list)
    strategie_evidence_ids: list[str] = Field(default_factory=list)
    argument_evidence_ids: list[str] = Field(default_factory=list)
    # Phase 2: verdichtete Kern-Erkenntnisse ("Das solltest du wissen"), max. 5,
    # deterministisch. Additiv -> alte Checks laden weiter (Default []).
    key_findings: list[KeyFinding] = Field(default_factory=list)
    # Phase 4: deterministische Inseratsanalyse (Qualität, fehlende Angaben,
    # Verkaufsargumente). Additiv -> alte Checks ohne dieses Feld laden weiter.
    listing_analyse: ListingAnalyse | None = None
    # Phase 4: optimierte Inseratsversion — NICHT bei jedem Check erzeugt, sondern
    # on-demand über einen separaten Endpoint. Beim erneuten Öffnen eines
    # gespeicherten Checks liegt eine bereits erzeugte Version hier (persistiert)
    # vor -> kein neuer LLM-Call.
    inserat_optimierung: InseratOptimierung | None = None
    # Reliability-Sprint: kanonisches, deterministisches Preisurteil (§6/§7/§13) —
    # dieselbe Quelle für obere Zusammenfassung, Bericht, Key Findings und Strategie.
    price_assessment: PriceAssessment | None = None
    # Reliability-Sprint: Quality-Gate-Ergebnis (§1/§14). "completed_high" |
    # "completed_medium" | "completed_no_market" (P1 #2 — Check fachlich vollständig,
    # aber kein belastbarer Marktpreis: alle Preisfelder None, price_assessment.
    # verdict = "unbekannt"; KEIN Fehler, KEINE Kontingent-Rückerstattung).
    # "research_failed" wird weiterhin nicht als fertiger Check geliefert.
    research_status: str = "completed_high"
    # Grobe KI-Preisschätzung (app/ki_preisschaetzung.py): {von_eur, bis_eur, label, quelle}
    # oder None. KEIN Marktpreis, kein Urteil; Altberichte ohne das Feld bleiben gültig.
    ki_preisschaetzung: dict[str, Any] | None = None
    # Security Block 2 (P1-4): serverseitig ausgestellter Nachweis, dass DIESER
    # Lauf wirklich stattgefunden hat. Das Frontend reicht ihn beim Speichern an
    # POST /checks zurueck; nur damit gilt ein gespeicherter Check als echt.
    lauf_id: str | None = None
    # HIST-2A: ID des serverseitig gespeicherten Checks (None = nicht gespeichert)
    # und der Speicherzustand: "gespeichert" | "ausstehend" | "fehlgeschlagen".
    check_id: int | None = None
    speicher_status: str | None = None
    # P1 #1: Verlässlichkeit der Fahrzeug-Zuordnung (analog KaufCheckResponse).
    #   "hoch"    — exakter Modell-/Motor-/Generationstreffer oder Substring mit
    #               ausschließlich bekannten Aufbauwörtern ("3er Touring"). Voller
    #               Funktionsumfang, fahrzeugspezifische DB-Fakten möglich.
    #   "niedrig" — nur Teiltreffer, mehrdeutig, oder Baujahr widerspricht dem
    #               Bauzeitraum. Dann bleibt `baureihe_erkannt` leer und es
    #               entstehen KEINE fahrzeugspezifischen Aussagen; Inseratsanalyse,
    #               Key-Findings und Bericht laufen ohne DB-Befund weiter.
    identitaet_konfidenz: str = "hoch"
    # Eine der MATCH_*-Konstanten aus app/car_lookup.py.
    identitaet_match_art: str | None = None
    # VerkaufsCheck RC1: deterministischer Verkaufsfahrplan (app/verkaufsplan.py).
    # Bewusst als dict: die Abschnitte sind reine Anzeige-Strukturen, der Aufbau
    # ist in app/verkaufsplan.py dokumentiert und im Frontend typisiert. Additiv:
    # alte gespeicherte Checks besitzen das Feld nicht.
    verkaufsplan: dict[str, Any] | None = None


# ---------- Phase 5: VIRA Dealer (Händler-Bestand) ----------

DEALER_STATUS = ("beobachtung", "einkauf_geplant", "im_bestand", "verkauft")


class DealerVehicleCreate(BaseModel):
    """Manuelles Anlegen eines Händler-Fahrzeugs (ohne vorherigen Check).

    Alle Preise/Kilometer werden auf >= 0 validiert. Fahrzeug-Kerndaten optional —
    ein Händler darf auch mit minimalen Angaben eine Akte anlegen und später ergänzen.
    """
    marke: str | None = Field(default=None, max_length=100)
    modell: str | None = Field(default=None, max_length=100)
    baureihe: str | None = Field(default=None, max_length=100)
    motor: str | None = Field(default=None, max_length=200)
    baujahr: int | None = Field(default=None, ge=1900, le=2100)
    kilometerstand: int | None = Field(default=None, ge=0)
    status: str = Field(default="beobachtung")
    einkaufspreis: int | None = Field(default=None, ge=0)
    nebenkosten: int | None = Field(default=None, ge=0)
    geplanter_verkaufspreis: int | None = Field(default=None, ge=0)
    interne_notiz: str | None = Field(default=None, max_length=_MAX_TEXT_LEN)

    @field_validator("status")
    @classmethod
    def _status(cls, v: str) -> str:
        if v not in DEALER_STATUS:
            raise ValueError(f"status muss einer von {DEALER_STATUS} sein")
        return v


class DealerVehicleUpdate(BaseModel):
    """Teilweises Update eines Händler-Fahrzeugs (PATCH). Alle Felder optional —
    nur gesetzte Felder werden geändert. `tatsaechlicher_verkaufspreis` typischerweise
    beim Wechsel auf status='verkauft'."""
    marke: str | None = Field(default=None, max_length=100)
    modell: str | None = Field(default=None, max_length=100)
    baureihe: str | None = Field(default=None, max_length=100)
    motor: str | None = Field(default=None, max_length=200)
    baujahr: int | None = Field(default=None, ge=1900, le=2100)
    kilometerstand: int | None = Field(default=None, ge=0)
    status: str | None = None
    einkaufspreis: int | None = Field(default=None, ge=0)
    nebenkosten: int | None = Field(default=None, ge=0)
    geplanter_verkaufspreis: int | None = Field(default=None, ge=0)
    tatsaechlicher_verkaufspreis: int | None = Field(default=None, ge=0)
    interne_notiz: str | None = Field(default=None, max_length=_MAX_TEXT_LEN)
    verkaufscheck_id: int | None = None   # bestehenden Verkaufscheck verknüpfen

    @field_validator("status")
    @classmethod
    def _status(cls, v: str | None) -> str | None:
        if v is not None and v not in DEALER_STATUS:
            raise ValueError(f"status muss einer von {DEALER_STATUS} sein")
        return v


class DealerFinance(BaseModel):
    """Deterministischer Margenrechner. KEINE Steuer-/Gewinn-/Gewährleistungs-/
    Finanzierungsannahmen — nur die vom Nutzer eingegebenen Zahlen.

    Marge-Prozent bezieht sich auf den VERKAUFSPREIS (Marge / Verkaufspreis).
    Fehlende Grundwerte -> None (Frontend zeigt "–", niemals eine erfundene 0-€-Marge).
    """
    einkaufspreis: int | None = None
    nebenkosten: int | None = None
    gesamteinsatz: int | None = None
    geplanter_verkaufspreis: int | None = None
    moegliche_bruttomarge: int | None = None
    moegliche_marge_pct: float | None = None
    tatsaechlicher_verkaufspreis: int | None = None
    realisierte_bruttomarge: int | None = None
    realisierte_marge_pct: float | None = None
    hinweis: str = ("Bruttomarge vor Steuern, Gewährleistung, Finanzierung und sonstigen "
                    "Betriebskosten. Marge-% bezogen auf den Verkaufspreis.")


class DealerViraKauf(BaseModel):
    """Aus dem verknüpften KAUFCHECK übernommene VIRA-Signale (nichts neu berechnet)."""
    vorhanden: bool = False
    kaufcheck_id: int | None = None
    empfehlung: str | None = None
    preis_bewertung: str | None = None
    markt_median: int | None = None
    markt_min: int | None = None
    markt_max: int | None = None
    risiko_hinweise: list[str] = Field(default_factory=list)   # aus Key Findings (kritisch/warnung)
    key_findings_count: int = 0


class DealerViraVerkauf(BaseModel):
    """Aus dem verknüpften VERKAUFSCHECK übernommene Signale (nichts neu berechnet)."""
    vorhanden: bool = False
    verkaufscheck_id: int | None = None
    empfohlener_preis: int | None = None
    markt_median: int | None = None
    inserat_qualitaet: str | None = None
    hat_optimierung: bool = False


class DealerTriage(BaseModel):
    """Schnelle Vergleichs-Signale (KEIN Fake-Score). Werte stammen ausschließlich
    aus dem verknüpften Kaufcheck bzw. der deterministischen Marge."""
    empfehlung: str = "unklar"   # kaufen | nach_pruefung | vorsicht | nicht_empfohlen | unklar
    preis: str = "unklar"        # guenstig | marktgerecht | teuer | unklar
    risiko: str = "unklar"       # gering | mittel | erhoeht | pruefen | unklar
    marge_eur: int | None = None


class DealerVehicle(BaseModel):
    """Vollständige Händler-Fahrzeugakte inkl. deterministisch berechneter Finanzen
    und aus verknüpften Checks übernommener VIRA-Signale."""
    id: int
    marke: str | None = None
    modell: str | None = None
    baureihe: str | None = None
    motor: str | None = None
    baujahr: int | None = None
    kilometerstand: int | None = None
    status: str
    interne_notiz: str | None = None
    kaufcheck_id: int | None = None
    verkaufscheck_id: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
    sold_at: str | None = None
    finanzen: DealerFinance
    vira: DealerViraKauf
    verkauf: DealerViraVerkauf
    triage: DealerTriage
    braucht_aufmerksamkeit: bool = False
    aufmerksamkeit_gruende: list[str] = Field(default_factory=list)


class DealerSummary(BaseModel):
    """Dashboard-Kennzahlen. Kapital/Margen nur, wenn Daten vorhanden sind
    (sonst None -> Frontend zeigt "–"). Keine Fake-KPIs."""
    fahrzeuge_gesamt: int = 0
    beobachtung: int = 0
    einkauf_geplant: int = 0
    im_bestand: int = 0
    verkauft: int = 0
    gebundenes_kapital: int | None = None
    geplante_bruttomarge: int | None = None
    realisierte_bruttomarge: int | None = None
    braucht_aufmerksamkeit: int = 0


# ---------- AutoFinder (Runde 2: HTTP-Vertrag) ----------
#
# Diese Klassen sind der API-Vertrag von POST /api/v1/autofinder. Sie sind
# NICHT dasselbe wie `app.autofinder.AutoFinderRequest`/`AutoFinderKandidat`
# (Dataclasses der Ranking-Engine aus Runde 1) — der Router übersetzt zwischen
# beiden (siehe app/routers/autofinder.py). Getrennt gehalten, damit die
# Engine unabhängig von FastAPI/Pydantic bleibt und der HTTP-Vertrag eigene
# Validierung (422 statt stillem Fehlverhalten) tragen kann.
#
# Budget/Kilometerstand/praktisch/komfortabel/familie werden hier ENTGEGEN-
# GENOMMEN, aber in Runde 2 nicht ausgewertet — siehe app/autofinder.py
# Moduldoc "VORBEREITET, ABER NICHT AUSGEWERTET". Kein Feld wird hier
# verworfen, damit eine spätere Runde die Architektur erweitert statt umbaut.

_AUTOFINDER_NUTZUNG = ("stadt", "gemischt", "langstrecke")
_AUTOFINDER_MAX_LISTE = 20   # Sicherheitsnetz gegen überlange Filterlisten


def _validiere_enum_liste(werte: list[str], erlaubt: tuple[str, ...], feldname: str) -> list[str]:
    erlaubt_lower = {e.lower() for e in erlaubt}
    for w in werte:
        if w.strip().lower() not in erlaubt_lower:
            raise ValueError(f"{feldname}: {w!r} ist kein bekannter Wert (erlaubt: {erlaubt})")
    return werte


class AutoFinderRequest(BaseModel):
    """Nutzereingaben für den AutoFinder — kostenlos, kein Check-Credit."""

    # ---- BASIS ---- Budget: kein Marktpreis-/Gebrauchtwagen-Datenbestand
    # vorhanden, deshalb KEIN harter Filter (§4/§13) — es steuert nur
    # Reihenfolge und Preisorientierung.
    budget_min: int | None = Field(default=None, ge=0)
    budget_max: int | None = Field(default=None, ge=0)
    baujahr_von: int | None = Field(default=None, ge=1900, le=2100)
    baujahr_bis: int | None = Field(default=None, ge=1900, le=2100)
    # ABGESCHALTET: ENFAL hat keine Datenquelle für einen fahrzeugbezogenen
    # Kilometerfilter. Das Feld wird von alten Clients noch angenommen, aber
    # nirgends ausgewertet — es wirkt weder als Filter noch im Score, es zählt
    # nicht als Suchkriterium und erscheint nicht in `filters_applied`. Das
    # Suchformular bietet es nicht mehr an.
    kilometer_max: int | None = Field(default=None, ge=0, deprecated=True)

    # ---- FAHRZEUG (harte Filter) ----
    marken_bevorzugt: list[str] = Field(default_factory=list, max_length=_AUTOFINDER_MAX_LISTE)
    marken_ausschliessen: list[str] = Field(default_factory=list, max_length=_AUTOFINDER_MAX_LISTE)
    karosserie: list[str] = Field(default_factory=list, max_length=_AUTOFINDER_MAX_LISTE)
    kraftstoff: list[str] = Field(default_factory=list, max_length=_AUTOFINDER_MAX_LISTE)
    getriebe: list[str] = Field(default_factory=list, max_length=_AUTOFINDER_MAX_LISTE)
    antrieb: list[str] = Field(default_factory=list, max_length=_AUTOFINDER_MAX_LISTE)
    leistung_min_ps: int | None = Field(default=None, ge=0, le=2000)
    leistung_max_ps: int | None = Field(default=None, ge=0, le=2000)

    # ---- NUTZUNG (steuert Score, kein Hard Filter) ----
    nutzung: str | None = Field(default=None)   # "stadt" | "gemischt" | "langstrecke"
    km_pro_jahr: int | None = Field(default=None, ge=0)

    # ---- PRIORITÄTEN ----
    sportlich: bool = False
    sparsam: bool = False
    fahranfaenger: bool = False
    praktisch: bool = False       # aktuell ohne Effekt — siehe Moduldoc oben
    komfortabel: bool = False     # aktuell ohne Effekt
    familie: bool = False         # aktuell ohne Effekt

    @field_validator("karosserie")
    @classmethod
    def _val_karosserie(cls, v: list[str]) -> list[str]:
        return _validiere_enum_liste(v, KAROSSERIE_KLASSEN, "karosserie")

    @field_validator("getriebe")
    @classmethod
    def _val_getriebe(cls, v: list[str]) -> list[str]:
        return _validiere_enum_liste(v, GETRIEBE_KLASSEN, "getriebe")

    @field_validator("kraftstoff")
    @classmethod
    def _val_kraftstoff(cls, v: list[str]) -> list[str]:
        return _validiere_enum_liste(v, KRAFTSTOFF_WERTE, "kraftstoff")

    @field_validator("antrieb")
    @classmethod
    def _val_antrieb(cls, v: list[str]) -> list[str]:
        return _validiere_enum_liste(v, ANTRIEB_WERTE, "antrieb")

    @field_validator("nutzung")
    @classmethod
    def _val_nutzung(cls, v: str | None) -> str | None:
        if v is not None and v not in _AUTOFINDER_NUTZUNG:
            raise ValueError(f"nutzung muss einer von {_AUTOFINDER_NUTZUNG} sein")
        return v

    @model_validator(mode="after")
    def _val_min_le_max(self) -> "AutoFinderRequest":
        if self.budget_min is not None and self.budget_max is not None \
                and self.budget_min > self.budget_max:
            raise ValueError("budget_min darf nicht größer als budget_max sein")
        if self.leistung_min_ps is not None and self.leistung_max_ps is not None \
                and self.leistung_min_ps > self.leistung_max_ps:
            raise ValueError("leistung_min_ps darf nicht größer als leistung_max_ps sein")
        if self.baujahr_von is not None and self.baujahr_bis is not None \
                and self.baujahr_von > self.baujahr_bis:
            raise ValueError("baujahr_von darf nicht größer als baujahr_bis sein")
        return self


class AutoFinderSuchfilterHinweis(BaseModel):
    """Vorbereitete Struktur für 'So findest du dieses Auto' (mobile.de/
    AutoScout24-taugliche Filterangaben). NUR die Struktur — in Runde 2 wird
    hier NICHTS befüllt und KEINE Plattform-URL erzeugt (§14 explizit NICHT
    in dieser Runde)."""
    marke: str | None = None
    modell: str | None = None
    baujahr_von: int | None = None
    baujahr_bis: int | None = None
    leistung_min_ps: int | None = None
    leistung_max_ps: int | None = None
    kraftstoff: str | None = None
    getriebe: str | None = None
    karosserie: str | None = None
    kilometer_max: int | None = None
    preis_max: int | None = None


class AutoFinderKandidatOut(BaseModel):
    """Ein Kandidat im HTTP-Vertrag — 1:1-Übersetzung von
    `app.autofinder.AutoFinderKandidat` (Runde 1) bzw.
    `app.autofinder_web.WebKandidat` (Runde 4), keine zweite Ranking-Logik."""

    # -- Identität --
    # `candidate_id` ist die kanonische Kennung über BEIDE Herkünfte hinweg:
    # bei DB-Kandidaten identisch zur `variante_id`, bei Web-Kandidaten deren
    # eigene stabile `web:`-ID.
    candidate_id: str = ""
    # Runde 4: für web_discovered-Kandidaten bewusst None — es gibt zu ihnen
    # keine DB-Zeile, und eine erfundene ID wäre genau die stille Vermischung
    # von belegtem DB-Wissen und Web-Fund, die verhindert werden soll.
    baureihe_id: str | None = None
    variante_id: str | None = None
    marke: str
    modell: str
    # Werkscode passend zur empfohlenen Karosserie, sofern geprüft hinterlegt
    # (app/chassis_codes.py) — sonst die Generation der Baureihe.
    generation: str | None = None
    # Motor-/Ausführungsbezeichnung. Sagt die gepflegte Bezeichnung nichts aus
    # (sie wiederholt nur die Leistung, z.B. "245 PS"), steht hier eine aus
    # Hubraum und Kraftstoff HERGELEITETE Beschreibung und
    # `motor_hergeleitet` ist True — nie ein erfundener Handelsname. Ohne
    # verwertbare Daten bleibt das Feld leer.
    motor: str
    motor_hergeleitet: bool = False
    # Der für die ANFRAGE relevante Ausschnitt der Bauzeit. Die Bauzeit der
    # ganzen Generation steht getrennt in `generation_baujahr_*` und wird nie
    # als Bauzeit der einzelnen Motorisierung ausgegeben.
    baujahr_von: int | None = None
    baujahr_bis: int | None = None
    generation_baujahr_von: int | None = None
    generation_baujahr_bis: int | None = None
    leistung_ps: int | None = None
    kraftstoff: str

    # -- KONKRETE EMPFOHLENE VARIANTE (app/autofinder_variante.py) --
    # `getriebe`/`karosserie` tragen die EMPFOHLENE Ausprägung: genau EIN
    # Eintrag, sobald sie belegbar ist (`*_konkret == True`). Bleibt sie
    # mehrdeutig, steht dort die belegbare Menge und `*_konkret` ist False —
    # dann behauptet die Antwort bewusst keine konkrete Ausprägung.
    # `*_verfuegbar` ist reiner Kontext (was die Baureihe bzw. die Motorisierung
    # darüber hinaus anbietet) und gehört NICHT zur Empfehlung.
    getriebe: list[str] = Field(default_factory=list)
    getriebe_verfuegbar: list[str] = Field(default_factory=list)
    getriebe_konkret: bool = False
    antrieb: str | None = None
    karosserie: list[str] = Field(default_factory=list)
    karosserie_verfuegbar: list[str] = Field(default_factory=list)
    karosserie_konkret: bool = False
    # WORAUF die gezeigte Karosserie beruht — entscheidend für die Ehrlichkeit
    # der Aussage, denn die Datenbank führt die Karosserie an der BAUREIHE,
    # nicht an der Motorisierung:
    #   bezeichnung         die Variante nennt sie selbst ("GTD Variant") — belegt
    #   baureihe_eindeutig  die Baureihe hat nur diese eine — belegt
    #   nutzerwunsch        die Baureihe bietet sie an und der Nutzer hat sie
    #                       gesucht; ob GENAU DIESE Motorisierung in dieser
    #                       Karosserie lieferbar war, ist NICHT belegt
    #   mehrdeutig          nicht auflösbar — dann steht in `karosserie` die
    #                       belegbare Menge und `karosserie_konkret` ist False
    karosserie_quelle: str = "mehrdeutig"

    # -- Ranking --
    # `match_score` ist der FINALE Score, der die Reihenfolge bestimmt — also
    # `base_match_score + budget_adjustment` (Runde 3). Ohne Budgetangabe bzw.
    # bei UNKNOWN ist `budget_adjustment == 0.0` und `match_score ==
    # base_match_score`, also identisch zum Runde-2-Verhalten.
    match_score: float
    datenqualitaet: float
    match_gruende: list[str] = Field(default_factory=list)
    trade_offs: list[str] = Field(default_factory=list)

    # -- Budget-Plausibilität (Runde 3, additiv — Gemini urteilt, KEIN Marktpreis) --
    # Default "UNKNOWN": ohne Budgetangabe oder bei Gemini-Ausfall bleibt jeder
    # Kandidat neutral UNKNOWN, niemals ein geratener Ersatzwert (§7/§8).
    budget_status: str = "UNKNOWN"        # IN_BUDGET | NEAR_BUDGET | OUT_OF_BUDGET | BELOW_BUDGET | UNKNOWN
    budget_confidence: str = "UNKNOWN"    # HIGH | MEDIUM | LOW | UNKNOWN
    # Nachvollziehbarkeit (§12): Foundation-Score VOR der Budget-Anpassung, und
    # die tatsächlich angewendete (streng begrenzte) Anpassung selbst.
    base_match_score: float | None = None
    budget_adjustment: float = 0.0

    # -- Herkunft --
    source_type: str = "internal_db"   # "internal_db" | "web_discovered"
    visual_key: str = ""

    # -- Web-Discovery (Runde 4, additiv — bei internal_db immer leer/0/UNKNOWN) --
    # Belegkette eines web_discovered-Kandidaten: genau die Quellen, aus denen
    # seine Angaben stammen. Marktplatz-URLs können hier nicht auftauchen (§16 —
    # doppelt gesperrt: schon bei der Suche und nochmal im Validierungs-Gate).
    source_urls: list[str] = Field(default_factory=list)
    evidence_count: int = 0
    discovery_confidence: str = "UNKNOWN"   # HIGH | MEDIUM | LOW | UNKNOWN
    # Welche Kernfelder tatsächlich im Text der zitierten Belege nachgewiesen
    # wurden — NICHT, was das Modell behauptet hat.
    web_verified_fields: list[str] = Field(default_factory=list)

    # -- Markt (vorbereitet, §5/§13 — in Runde 2 IMMER None) --
    market_price_min: int | None = None
    market_price_max: int | None = None
    market_price_median: int | None = None
    market_data_quality: str | None = None
    market_sample_size: int | None = None

    # -- Spätere Suchfilter (vorbereitet, §5/§14 — in Runde 2 IMMER None) --
    such_filter_hinweis: AutoFinderSuchfilterHinweis | None = None

    # -- Bild (Runde 5) — IMMER gesetzt, nie None: jeder Kandidat bekommt
    # entweder ein echtes (kuratiertes/generiertes) Bild oder den generischen
    # Fallback. Fehlschlag im Resolver darf die Antwort nie gefährden. --
    image_url: str = ""
    image_type: str = "generic_fallback"       # curated | generated_cached | generic_fallback
    image_confidence: str = "representative"   # exact | generation_match | model_match | representative
    ai_generated: bool = False

    # -- Nutzer-Fit (Quality-Enrichment-Runde) — deterministisch, siehe
    # app/autofinder_fit.py. `user_fit` ist die im Consumer-UI gezeigte
    # Passungs-Prozentzahl (>= 80, sonst nicht ausgegeben); `match_score`
    # oben bleibt der INTERNE Ranking-Score. --
    user_fit: int = 0
    user_fit_gruende: list[str] = Field(default_factory=list)

    # -- Gemini-Enrichment der finalen Kandidaten (§Punkt 3/6) — bei
    # Gemini-Ausfall deterministischer Fallback bzw. leer. `trade_offs` oben
    # wird vom Router durch die angereicherte Fassung ersetzt. --
    why_fits: list[str] = Field(default_factory=list)
    known_points: list[str] = Field(default_factory=list)
    enrichment_status: str = "unavailable"   # ok | fallback | unavailable
    # Eintraege aus `trade_offs`, die NICHT vom Modell stammen (regelbasiert, z. B. der
    # Einsteiger-Hinweis). Reine Kennzeichnungshilfe fuer die Anzeige, ohne Wirkung auf die Auswahl.
    trade_offs_regelbasiert: list[str] = Field(default_factory=list)
    # Belegte Grenzen der MOTORbauzeit aus motorvariante_geltung (None = nicht hinterlegt)
    # und Getriebeklassen, die der Datensatz fuehrt, die aber NICHT bestaetigt sind.
    motor_bauzeit_von: int | None = None
    motor_bauzeit_bis: int | None = None
    # AF-13: wie weit die Motorzeit belegt ist ("belegt" | "teilweise" | "unbekannt"; None = Web-
    # Kandidat mit belegter Bauzeit) und das Erstzulassungsfenster, das der Nutzer EINGEGEBEN hat.
    # `baujahr_von/bis` bleibt der Verschnitt aus Baureihe, Motorgrenze und Wunsch, nie der Wunsch selbst.
    motorzeit_status: str | None = None
    wunsch_baujahr_von: int | None = None
    wunsch_baujahr_bis: int | None = None
    getriebe_unbestaetigt: list[str] = Field(default_factory=list)
    # AF-10/12: Gasantrieb und Verbrauchseinheit/-zyklus (alle optional). `kraftstoff` bleibt die
    # Datensatzklasse (z. B. "Benzin"); `kraftstoff_hinweis` sagt, was das Fahrzeug tatsaechlich antreibt.
    antriebsgas: str | None = None
    verbrauch_einheit: str = "l"             # "l" | "kg" | "unbekannt"
    verbrauch_zyklus: str | None = None      # "WLTP" nur bei belegtem Zyklus
    kraftstoff_hinweis: str | None = None

    # -- Preisorientierung (§Punkt 3) — KI-Schätzung, KEIN Marktpreis. Breite
    # Spanne oder None; nie eine Einzelzahl, nie als "Marktpreis" bezeichnet. --
    estimated_price_min: int | None = None
    estimated_price_max: int | None = None
    price_confidence: str = "UNKNOWN"         # HIGH | MEDIUM | LOW | UNKNOWN


class AutoFinderResponse(BaseModel):
    """Antwort von POST /api/v1/autofinder."""
    status: str   # "ok" | "no_internal_match" | "no_strong_match"
    kandidaten: list[AutoFinderKandidatOut] = Field(default_factory=list)
    total_candidates_considered: int = 0
    filters_applied: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    data_scope_hint: str
    # §Punkt 6/Enrichment-Failure: gesetzt, wenn das Gemini-Enrichment nicht
    # (vollständig) geladen werden konnte — neutraler Hinweis fürs UI.
    enrichment_notice: str | None = None


# ---------- AutoFinder Bild-On-Demand (§Punkt 1) ----------

class AutoFinderImageEnsureItem(BaseModel):
    """Ein fehlendes finales Bild, das das Frontend nacherzeugen lassen will."""
    visual_key: str = Field(max_length=160)
    marke: str = Field(max_length=100)
    modell: str = Field(max_length=100)
    generation: str | None = Field(default=None, max_length=100)
    karosserie: str = Field(max_length=40)
    baujahr_von: int | None = Field(default=None, ge=1900, le=2100)
    baujahr_bis: int | None = Field(default=None, ge=1900, le=2100)


class AutoFinderImageEnsureRequest(BaseModel):
    # Deckel: das Frontend fordert nie mehr als die tatsächlich fehlenden
    # finalen Bilder an (Top-5 -> höchstens 5).
    items: list[AutoFinderImageEnsureItem] = Field(default_factory=list, max_length=8)


class AutoFinderImageResult(BaseModel):
    visual_key: str
    status: str        # "ready" | "generated" | "failed"
    image_url: str | None = None
    image_type: str | None = None       # generated_cached | generic_fallback
    ai_generated: bool = False


class AutoFinderImageEnsureResponse(BaseModel):
    results: list[AutoFinderImageResult] = Field(default_factory=list)
