from __future__ import annotations

"""
P1-3 — Deterministische Kaufaktionen ("Was soll ich konkret tun?").

Der Kaufcheck sagt bisher, WELCHE Risiken ein Fahrzeug hat. Dieses Modul ergänzt
die HANDLUNGSEBENE: was bei Besichtigung und Probefahrt zu prüfen ist, was der
Verkäufer gefragt werden muss und welche Dokumente/Nachweise zu verlangen sind.

Grundsätze (identisch zu app/key_findings.py — bewusst dieselbe Bauart):

- KEIN LLM. Kein zusätzlicher Gemini-Call, und der bereits erzeugte Markdown-
  Bericht ist AUSDRÜCKLICH KEINE Datenquelle. Die LLM-Besichtigungs-Checkliste im
  Bericht bleibt davon unberührt und speist hier nichts ein.
- KEINE neue Wahrheit. Es werden ausschließlich bereits deterministisch
  abgeleitete Daten übersetzt: die Insights aus `app/evidence.py::build_insights`
  (Baureihen-Schwachstellen, KBA-Rückrufe, Motorprobleme) sowie die vom Nutzer
  eingegebenen Inserat-Angaben.
- Fahrzeugspezifisch vor generisch. Eine Aktion entsteht NUR, weil für DIESES
  Fahrzeug eine passende Evidence/Angabe existiert — niemals, weil etwas "bei
  Gebrauchtwagen generell sinnvoll" wäre. Ohne Evidence: leere Liste statt
  erfundener Inhalt.
- Vollständig marktpreis-unabhängig (§15). Dieses Modul bekommt weder Marktanalyse
  noch `PriceAssessment` noch `preis_eur` übergeben — eine Preisaktion ist hier
  strukturell nicht konstruierbar. `completed_no_market` liefert deshalb exakt
  dieselben technischen Aktionen wie ein Check mit Marktpreis.

Baujahres-Applicability (§9 / KaufCheck-P0-2): Es gibt hier KEINE eigene
Baujahreslogik. Die Aktionen entstehen aus den bereits nach `_baujahr_passt`
gefilterten Insights; die einzige Stelle, die zusätzlich Rohdaten liest
(Motorproblem-Kosten, siehe `_motorproblem_paare`), verwendet exakt dieselbe
zentrale Funktion aus `app/recall_filter.py` mit derselben Regel: nur ein
eindeutiges `False` schließt aus.

Rückrufe (§10): Es wird NIEMALS behauptet, dass ein konkretes Fahrzeug betroffen
ist — ohne FIN-Prüfung ist das nicht belegbar. Rückrufe erzeugen ausschließlich
FIN-/Nachweis-Aktionen, deren Formulierung der vorhandenen `applicability`-Stufe
folgt. Die Recall-Pipeline selbst wird nicht angefasst.

ZWEI EBENEN (Ausbau zum Kaufbegleiter)

Jeder der vier Bereiche liefert zwei getrennte Listen:

  fahrzeugspezifisch — alles oben Beschriebene: entsteht ausschließlich aus echter
                       Evidence zu DIESEM Fahrzeug. Bleibt kurz oder leer, wenn die
                       Datenlage dünn ist. Hier wird nichts erfunden.
  basis              — der allgemeine professionelle Prüfstandard aus
                       app/pruefplan_basis.py. Behauptet NICHTS über dieses Fahrzeug
                       ("sieh an den typischen Stellen nach Rost", nicht "hier ist
                       Rost") und trägt deshalb korrekterweise keine evidence_ids.

Beide werden NIE zusammengeworfen (§12): die Trennung ist die eigentliche Aussage,
und das Frontend soll "Bei diesem Fahrzeug besonders wichtig" vor "Allgemeine
Checkliste" stellen können. Der Mengenzuwachs kommt deshalb ausdrücklich NICHT aus
einer angehobenen Obergrenze für fahrzeugspezifische Punkte — die bleibt bei
`MAX_SPEZIFISCH_PRO_BEREICH` —, sondern aus dem separaten Basis-Katalog.

Deduplizierung über die Ebenen hinweg (§18): deckt ein fahrzeugspezifischer Punkt
denselben Prüfschritt ab wie ein Basis-Punkt, gewinnt der konkretere und der
Basis-Punkt entfällt für diesen Check. Das steuert das `deckt`-Feld des Katalogs —
bewusst sparsam gesetzt, damit keine inhaltlich VERSCHIEDENE Prüfung verschwindet.

Print-/PDF-Bereitschaft: Jeder Bereich wird als eigenständige `Pruefliste` mit
Bereich, Titelzeile und Fahrzeugbezeichnung ausgegeben — vier unabhängige
Arbeitsblätter. Es gibt bewusst KEIN Sammel-Exportobjekt und keine kombinierte
Liste; hier wird auch noch keine PDF erzeugt, nur die Struktur dafür bereitgestellt.

Evidence-Integrity (erledigt): `kritische_wartung` besaß in der ersten P1-3-Fassung
keine referenzierbare Evidence-ID. `app/evidence.py::build_insights` gibt diese
Wartungspunkte jetzt als eigene Insight-Kategorie "wartung" aus — angehängt NACH
dem Marktvergleich, sodass keine einzige bestehende Insight-Nummer verschoben
wurde. Wartungsaktionen sind damit vollwertig evidenzgebunden.
"""

import logging
import re

from app.evidence import titel_bauteil
from app.getriebe import (
    AUTOMATIK, MANUELL, AUTOMATIK_WORTE as _AUTOMATIK_WORTE,
    MANUELL_WORTE as _MANUELL_WORTE, aus_request as _getriebe_aus_request,
)
from app.servicehistorie import (
    NICHT_VORHANDEN as SH_NICHT_VORHANDEN, TEILWEISE as SH_TEILWEISE,
    UMFANG_UNKLAR as SH_UMFANG_UNKLAR, VOLLSTAENDIG_ANGEGEBEN as SH_VOLLSTAENDIG,
    status as servicehistorie_status,
)
from app.wartungsangabe import (
    aus_request as wartungsangabe_aus_request, widerspruch_km as wartung_widerspruch_km,
)
from app.verkaeuferart import (
    HAENDLER as VK_HAENDLER, PRIVAT as VK_PRIVAT, aus_request as verkaeuferart_aus_request,
)

from app.bekannte_fakten import (
    aus_request as bekannte_fakten_aus_request, basistexte as bekannte_fakten_basistexte,
    wartung_frage,
)
from app.models import Insight, Kaufaktion, Kaufaktionen, Pruefliste
from app.pruefplan_basis import (
    BASIS_BESICHTIGUNG, BASIS_PROBEFAHRT, BASIS_VERKAEUFERFRAGEN, BASIS_DOKUMENTE,
)
from app.recall_filter import _baujahr_passt
from app.technical_research import _wartung_aktion, _wartung_merkmal_normalisiert
from app.risikothemen import (
    WARTUNG_MODIFIKATION, WARTUNG_REGULAER, WARTUNG_VERSCHLEISS, WARTUNG_VORBEUGEND,
    WARTUNG_ZUSTAND, ist_bekannt, risikoarten,
)

log = logging.getLogger(__name__)

BESICHTIGUNG = "besichtigung"
PROBEFAHRT = "probefahrt"
VERKAEUFERFRAGEN = "verkaeuferfragen"
DOKUMENTE = "dokumente"

# Obergrenze NUR für die fahrzeugspezifische Ebene — und bewusst NICHT angehoben.
# Der Umfang des Prüfplans wächst über den separaten Basis-Katalog, nicht dadurch,
# dass mehr aus derselben dünnen Evidence herausgepresst wird. Es gibt weiterhin
# KEINE Mindestzahl: existiert nur ein belastbarer Punkt, bleibt es bei einem;
# existiert keiner, bleibt die Liste leer.
MAX_SPEZIFISCH_PRO_BEREICH = 6

# Rückwärtskompatibler Alias (die erste P1-3-Fassung kannte nur diesen Namen).
MAX_PRO_BEREICH = MAX_SPEZIFISCH_PRO_BEREICH

TYP_SPEZIFISCH = "fahrzeugspezifisch"
TYP_BASIS = "basis"

PRIO_KRITISCH = "kritisch"
PRIO_HOCH = "hoch"
PRIO_MITTEL = "mittel"
# Eigene Stufe statt "mittel": eine allgemeine Basisprüfung ist kein Befund zu
# diesem Fahrzeug und wird deshalb nie in dieselbe Dringlichkeitsskala einsortiert
# (§17). Das UI kann KRITISCH / HOCH / MITTEL / BASIS getrennt darstellen.
PRIO_BASIS = "basis"

# Titelzeile der vier Arbeitsblätter (Print/PDF, §13/§14).
EXPORT_TITEL = {
    "besichtigung":     "Besichtigungs-Checkliste",
    "probefahrt":       "Probefahrt-Checkliste",
    "verkaeuferfragen": "Fragen an den Verkäufer",
    "dokumente":        "Dokumenten-Checkliste",
}

# ── Priorisierung (§11): deterministische Ränge, höher = wichtiger ────────────
# In Bänder gruppiert wie in app/key_findings.py, damit die Reihenfolge stabil und
# nachvollziehbar bleibt. KEINE LLM-Priorisierung, keine Preis-Komponente.
_R_RUECKRUF_VARIANTE = 900   # Rückruf, dessen Variante/Baujahr passt (per FIN prüfen)
_R_SCHWACH_HOCH      = 850   # Schwachstelle mit schweregrad hoch/kritisch
_R_RUECKRUF_SERIE    = 800   # Rückruf für Teile der Baureihe / unklare Betroffenheit
_R_MOTORPROBLEM      = 700   # motorspezifisches Problem (Motor eindeutig erkannt)
_R_SCHWACH_MITTEL    = 600   # Schwachstelle mit schweregrad mittel
_R_DOKUMENT_KERN     = 560   # Unfall-/HU-Nachweis: harte Kaufentscheidungsgrundlage
_R_WARTUNG           = 520   # kritische Wartung laut DB (ohne Insight-ID)
# P2-5: derselbe Wartungspunkt, aber die Laufleistung dieses Fahrzeugs hat ihn
# bereits erreicht oder überschritten.
#
# Der Wert ist gemessen entstanden, nicht geschätzt: mit 545 fiel die Aktion im
# Sanity-Lauf (Audi A3 8P, 160.000 km, Zahnriemen bei 120.000 km) durch
# MAX_SPEZIFISCH_PRO_BEREICH hinter drei Rückruf- und zwei Motorproblem-Aktionen
# heraus und erreichte den Nutzer nie — ausgerechnet bei den Fahrzeugen mit der
# besten Wartungsdatenlage.
#
# 750 ordnet ihn dort ein, wo er fachlich hingehört: ÜBER einem Motorproblem
# (700), das eine Beobachtungsempfehlung ist, aber UNTER jedem Rückruf (800/900)
# und unter jeder schweren Schwachstelle (850). Ein erreichter Wartungspunkt ist
# ein konkret einlösbarer Nachweis-Wunsch — kein festgestellter Mangel und erst
# recht kein Sicherheitsbefund. Deshalb erreicht er auch nie "kritisch".
_R_WARTUNG_RELEVANT  = 750
_R_SCHWACH_GERING    = 400   # Schwachstelle mit schweregrad gering
_R_DOKUMENT_STANDARD = 340   # Scheckheft/Vorbesitzer: wichtig, aber selten K.-o.
_R_ANGABE_FEHLT      = 300   # gezielte Nachfrage zu einer fehlenden Inseratangabe
# Technischer Web-Fallback: belegte Web-Fakten stehen bewusst UNTER den geprüften
# DB-Fakten derselben Art, aber deutlich ÜBER dem allgemeinen Basis-Standard. Sie
# sind quellengebunden und fahrzeugspezifisch, aber nicht redaktionell geprüft.
# Ein Web-Rückruf liegt trotzdem oben: die FIN-Prüfung ist unabhängig von der
# Beleglage sinnvoll und kostet den Nutzer nichts.
_R_WEB_RUECKRUF      = 780
_R_WEB_SCHWACH       = 560
# Release-Hardening (Web-Risiko-Applicability): ein Web-Fakt, dessen Geltung für
# DIESES Baujahr laut Quelle nicht belegt ist ("frühe Baujahre", "vor dem
# Facelift" ...), darf nicht dieselbe Anzeigepriorität wie ein abgedeckter
# Fakt tragen — sonst erhält derselbe Hinweis in Besichtigung/Probefahrt die
# volle "wichtige" Prüfpunkt-Gewichtung, während derselbe Fakt in den
# Verkäuferfragen bereits ausdrücklich als unaufgelöst markiert wird (zwei
# Aussagen aus zwei verschiedenen Konsumenten derselben Evidence). Liegt
# deutlich unter `_R_WEB_SCHWACH`, bleibt aber oberhalb des allgemeinen
# Basis-Bands — der Hinweis existiert weiterhin, tritt aber nicht mit der
# Dringlichkeit eines fahrzeugspezifisch belegten Befunds auf.
_R_WEB_SCHWACH_UNRESOLVED = 420
_R_WEB_WARTUNG       = 500
# KCR-07 (Nachauftrag): freiwillige Serviceaktion laut Quelle -- kein Sicherheitsrückruf, Rang wie eine Web-Wartung.
_R_WEB_SERVICEAKTION = 500
# Basis-Punkte liegen als Band UNTERHALB jeder fahrzeugspezifischen Aktion und
# behalten innerhalb ihres Katalogs die dort definierte fachliche Reihenfolge
# (rang = _R_BASIS - Position). Würde man beide Ebenen je zusammenführen, stünde
# der allgemeine Standard damit automatisch hinter dem Fahrzeugspezifischen.
_R_BASIS             = 200

# Zuschläge (nie negativ, damit die Bänder ihre Reihenfolge behalten).
_BONUS_SICHERHEIT = 40       # Bauteil mit unmittelbarer Sicherheitsrelevanz
# Final-Stabilization: ein Punkt, dessen Komponente am Fahrzeug nicht sicher
# vorhanden ist ("Falls … vorhanden"), verdrängt keinen sicher zutreffenden: er
# rangiert in einem eigenen Band direkt über dem Basis-Katalog und behält dort
# die Reihenfolge seines ursprünglichen Rangs.
def _rang_bedingt(rang: int) -> int:
    return _R_BASIS + 1 + rang // 20
# KCR-05: Der frühere `_BONUS_KOSTEN` (+20, sobald `kosten_ca` einen Betrag trug)
# hob z. B. einen ungeprüften Thermostatgehäuse-Hinweis allein wegen "ca. 300 €"
# in der Rangfolge an. `kosten_ca` hat weder Quelle noch Trust-Stufe; ein Betrag
# ohne belegte Kostenbasis geht nicht in die Bewertung ein. Der Kostenhinweis
# bleibt als gekennzeichnete Anzeige erhalten.

_SCHWELLE_KRITISCH = 850
_SCHWELLE_HOCH = 560


def _prioritaet(rang: int) -> str:
    if rang <= _R_BASIS:
        return PRIO_BASIS
    if rang >= _SCHWELLE_KRITISCH:
        return PRIO_KRITISCH
    if rang >= _SCHWELLE_HOCH:
        return PRIO_HOCH
    return PRIO_MITTEL


# ── Normalisierung / stabile IDs (§14) ───────────────────────────────────────

_UMLAUTE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
                          "Ä": "ae", "Ö": "oe", "Ü": "ue"})


def _norm(text: str | None) -> str:
    """Kleinschreibung, Umlaute aufgelöst, alles Nicht-Alphanumerische zu Leerzeichen.

    Bewusst KEIN Stemming: die Bauteil-Bezeichnungen der DB sind ein weitgehend
    kontrolliertes Vokabular ('Turbolader', 'AGR-Ventil', 'Zylinderkopfdichtung'),
    Substring-Matching auf normalisiertem Text reicht dafür aus.
    """
    t = (text or "").strip().lower().translate(_UMLAUTE)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _slug(text: str | None, maxlen: int = 40) -> str:
    """Stabiler, inhaltsbasierter ID-Bestandteil — KEINE UUID, kein Zufall.

    Gleiche Evidence + gleiche Aktionsart ergeben bei wiederholter Ausführung exakt
    dieselbe ID. Die ID hängt bewusst NICHT an der laufenden Insight-Nummer
    ('schwachstelle-3'), sondern am Inhalt (Bauteil/KBA-Referenz) — dadurch bleibt
    sie auch stabil, wenn sich die Reihenfolge der Insights einmal verschiebt.
    """
    s = _norm(text).replace(" ", "-")
    return (s[:maxlen].rstrip("-")) or "sonstiges"


# ── Bauteil-Wissenstabelle ───────────────────────────────────────────────────
#
# EINE zentrale Tabelle statt verstreuter if-Ketten. Sie beantwortet pro Bauteil
# drei feste Fragen:
#   1. Was kann man VOR ORT (Stand, Motorraum, Innenraum) daran prüfen?
#   2. Gibt es ein Symptom, das WÄHREND DER FAHRT fachlich zuverlässig beobachtbar
#      ist?  -> `probefahrt=None` heißt ausdrücklich NEIN (§6).
#   3. Ist das Bauteil unmittelbar sicherheitsrelevant (Priorisierung)?
#
# Die Tabelle erzeugt KEINE Aktion von sich aus — sie beschreibt nur, WIE eine
# vorhandene Evidence zu prüfen wäre. Ohne Evidence zu diesem Bauteil passiert
# nichts.
#
# `schluessel` ist zugleich der Dedup-Schlüssel (§13): eine Baureihen-Schwachstelle
# "AGR-Ventil" und ein Motorproblem "AGR-Kühler" landen auf demselben Schlüssel und
# ergeben EINE Aktion mit BEIDEN Evidence-IDs statt zwei fast identischer Punkte.
#
# Reihenfolge = Auswertungsreihenfolge: spezifischere Einträge stehen VOR
# allgemeineren ('hochvolt' vor 'batterie', 'agr' vor 'kuehlung', 'automatik' vor
# 'getriebe', alles vor dem generischen 'motor').
_KOMPONENTEN: tuple[dict, ...] = (
    # ── Sicherheit / Fahrwerk ────────────────────────────────────────────────
    # "Elektronik (Feststellbremse, Lenksäulensteuergerät)" ist ein Elektronikthema:
    # die Bremsscheibenprüfung sagt darüber nichts.
    dict(schluessel="bremsen", muster=("brems",), ausschluss=("elektronik",), sicherheit=True,
         besichtigung="Bremsscheiben auf Riefen, Rostkanten und Mindeststärke prüfen, "
                      "Belagstärke an allen vier Rädern ansehen.",
         probefahrt="Bremsverhalten prüfen: Bremsweg, Rubbeln in Lenkrad oder Pedal, "
                    "Quietschen und einseitiges Ziehen bei kräftiger Bremsung."),
    dict(schluessel="lenkung", muster=("lenkung", "servolenk", "lenkgetriebe"), sicherheit=True,
         besichtigung="Lenkspiel im Stand prüfen und beim Einschlagen auf Knacken oder "
                      "Schleifen achten.",
         probefahrt="Lenkverhalten prüfen: Geradeauslauf, Rückstellung nach der Kurve und "
                    "Geräusche beim Rangieren mit vollem Einschlag."),
    # Root-Cause-Closing (Befund D): "Hinterachsträger-Buchse" und "EDC-Dämpfer"
    # fielen durch die Tabelle und bekamen den generischen Rückfalltext. Beides
    # sind Fahrwerksteile mit fahrbarem Symptom.
    # Final-Stabilization (Cluster C): adaptive/geregelte Dämpfer sind eine
    # AUSSTATTUNGSABHÄNGIGE Komponente (app/ausstattung_praesenz.py) mit eigener
    # Prüfung der Regelung. Steht VOR dem allgemeinen Fahrwerk.
    dict(schluessel="adaptive_daempfer",
         muster=("edc", "adaptive daempfer", "adaptivdaempfer", "adaptives fahrwerk",
                 "dcc", "daempferregel", "verstelldaempfer", "dynamic damper", "magnetic ride",
                 "elektronische daempf"),
         sicherheit=True,
         besichtigung="Fahrwerksmodi im Stand durchschalten und auf Warnmeldungen zur "
                      "Dämpferregelung achten; Dämpfer auf Ölaustritt und Kabel/Stecker an den "
                      "Dämpfern auf Beschädigung prüfen.",
         probefahrt="In jedem Fahrwerksmodus fahren: der Unterschied zwischen Komfort und Sport "
                    "muss spürbar sein, ohne Warnmeldung und ohne Poltern auf schlechter Fahrbahn."),
    dict(schluessel="fahrwerk",
         muster=("fahrwerk", "vorderachse", "hinterachse", "querlenker", "stossdaempfer",
                 "domlager", "federbein", "radaufhaengung", "achse", "koppelstange",
                 "achstraeger", "achslager", "achsaufhaengung", "gummibuchse",
                 "lagerbuchse", "stabilisator", "daempfer", "ride control"),
         # Eine Ladebuchse ist kein Fahrwerksteil, ein Heckklappendämpfer auch nicht,
         # und der Schwingungsdämpfer der Kurbelwelle sitzt am Motor.
         ausschluss=("ladebuchse", "ladedose", "ladeanschluss", "steckdose", "heckklappe",
                     "motorhaube", "kofferraum", "schwingungsdaempfer", "torsionsdaempfer",
                     "riemenscheibe"),
         sicherheit=True,
         besichtigung="Fahrwerk sichtprüfen: Federn, Dämpfer und Achsmanschetten auf Bruch, "
                      "Ölaustritt und Risse; Fahrzeug an jeder Ecke einfedern lassen.",
         probefahrt="Auf Poltern, Knarzen oder Klappern von der Achse achten: besonders auf "
                    "Kopfsteinpflaster und in Bodenwellen."),
    dict(schluessel="luftfederung", muster=("luftfeder", "niveaureg"), sicherheit=False,
         besichtigung="Fahrzeugniveau nach längerem Stand prüfen: ein einseitig abgesenktes "
                      "Fahrzeug deutet auf eine Undichtigkeit hin.",
         probefahrt="Auf häufigen Kompressorlauf und ein ungleichmäßiges Niveau während der "
                    "Fahrt achten."),
    dict(schluessel="raeder", muster=("reifen", "felge", "radlager", "radschraube", "spur"),
         sicherheit=True,
         besichtigung="Profiltiefe, DOT-Alter und gleichmäßigen Abrieb aller vier Reifen prüfen; "
                      "einseitiger Abrieb deutet auf Fahrwerk oder Spur hin.",
         probefahrt="Auf Brummen oder Heulen achten, das sich mit der Geschwindigkeit ändert "
                    "(typisch für Radlager)."),
    dict(schluessel="airbag", muster=("airbag", "gurt", "rueckhalte"), sicherheit=True,
         besichtigung="Airbag-Kontrollleuchte beim Einschalten der Zündung beobachten: sie muss "
                      "aufleuchten und wieder erlöschen.",
         probefahrt=None),
    # Substring-Falle: "Hydrostößel" enthält "rost" und bekam die Rostprüfung der
    # Radläufe. Der Stößel sitzt im Motor (siehe `motor_innen`).
    dict(schluessel="rost", muster=("rost", "korrosion", "durchrostung"),
         ausschluss=("stoessel",), sicherheit=False,
         besichtigung="Radläufe, Schweller, Türunterkanten, Kofferraumboden und Unterboden auf "
                      "Rost prüfen: auch unter Bodenmatte und Reserveradmulde.",
         probefahrt=None),

    # ── Antrieb / Getriebe ───────────────────────────────────────────────────
    dict(schluessel="automatikgetriebe",
         muster=("automatikgetriebe", "getriebe automatik", "automatik", "dsg", "dkg",
                 "s tronic", "multitronic", "wandler", "cvt", "powershift", "mechatronik",
                 "doppelkupplung"),
         sicherheit=False,
         besichtigung="Getriebe und Getriebeglocke auf Ölaustritt prüfen, soweit von außen "
                      "einsehbar.",
         probefahrt="Schaltverhalten prüfen: Schaltschläge, Ruckeln, verzögerte Gangwechsel und "
                    "Verhalten beim Anfahren aus dem Stand sowie beim Rückwärtseinlegen."),
    # Die Kupplung steht VOR dem Getriebe: "Kupplung (bei Schaltgetriebe)" ist ein
    # Kupplungsthema. Haldex- und Viskokupplung gehören zum Allradantrieb, die
    # Kompressorkupplung zum mechanischen Lader: keine davon hat ein Kupplungspedal.
    dict(schluessel="kupplung", muster=("kupplung",),
         ausschluss=("haldex", "visko", "kompressor"), sicherheit=False,
         besichtigung=None,
         probefahrt="Kupplung prüfen: Greifpunkt, Rupfen beim Anfahren und Durchrutschen unter "
                    "Last (im hohen Gang kräftig beschleunigen)."),
    # "Zylinderabschaltung" enthält "schaltung", Verteiler- und Achsgetriebe haben
    # keine Schaltung: für diese Fälle passt die Schaltprüfung nicht.
    dict(schluessel="getriebe", muster=("getriebe", "schaltung"),
         ausschluss=("abschaltung", "verteilergetriebe", "achsgetriebe"), sicherheit=False,
         besichtigung="Getriebe auf Ölaustritt prüfen und die Schaltung im Stand durchschalten.",
         probefahrt="Alle Gänge inklusive Rückwärtsgang durchschalten und auf Hakeln, Kratzen "
                    "und Herausspringen unter Last achten."),
    dict(schluessel="zweimassenschwungrad", muster=("zweimassenschwungrad", "zms", "schwungrad"),
         sicherheit=False, besichtigung=None,
         probefahrt="Auf Rasseln im Leerlauf und beim Auskuppeln sowie auf Vibrationen beim "
                    "Anlassen und Abstellen des Motors achten."),
    # ENFAL-Folgeauftrag (N9, 2026-11): "differenzial" (deutsche Schreibweise,
    # z.B. "Vorderachsdifferenzialöl"/"Hinterachsdifferenzialöl", real in
    # lex-sw-00de.pdf) fehlte neben "differential" -- dadurch erkannte
    # `_vokabular_positionen()` (app/technical_research.py) an KEINEM
    # Differenzialöl-Vorkommen eine eigene Fensterposition und verschmolz die
    # Zeile mit der vorangehenden "Verteilergetriebeöl (...)"-Zeile zu einem
    # gemeinsamen Fenster, dessen ERSTE Klammer über beide Zeilen entschied
    # (s. test_wartung_technische_bedingung_vollpfad.py, Test 4 -- vorher als
    # Fund dokumentiert, nicht behoben). Beide Schreibweisen zusammen
    # behandeln, nicht ersetzen -- "differential" bleibt für bereits
    # funktionierende Quellen unverändert.
    dict(schluessel="allradantrieb",
         muster=("haldex", "allrad", "differential", "differenzial", "kardan", "antriebswelle",
                 "verteilergetriebe", "achsgetriebe", "visko", "syncro"),
         sicherheit=False, besichtigung=None,
         probefahrt="Beim Rangieren mit vollem Lenkeinschlag auf Knacken und Rupfen im "
                    "Antriebsstrang achten."),

    # ── Motor / Abgas ────────────────────────────────────────────────────────
    # "Charge-Pipe / J-Pipe" ist die Ladeluftleitung: Teil des Ladesystems.
    # "Kompressor" heißt hier der mechanische Lader; der Klimakompressor gehört
    # zur Klimaanlage und ist deshalb ausgeschlossen.
    dict(schluessel="turbolader",
         muster=("turbolader", "turbo", "lader", "ladedruck", "charge pipe", "chargepipe",
                 "j pipe", "ladeluftrohr", "ladeluftschlauch", "wastegate", "kompressor"),
         ausschluss=("klima",),
         sicherheit=False,
         besichtigung="Ladeluftschläuche und den Bereich um den Turbolader auf Ölnebel und "
                      "Ölspuren prüfen.",
         probefahrt="Auf Leistungsverlust, einsetzenden Notlauf, Pfeifen oder Heulen unter Last "
                    "und blauen Rauch beim Beschleunigen achten."),
    dict(schluessel="partikelfilter", muster=("partikelfilter", "dpf", "russfilter", "ottopartikel"),
         sicherheit=False,
         besichtigung="Auspuffendrohr auf starke Rußablagerungen prüfen und den Fehlerspeicher "
                      "bzw. Warnleuchten beachten.",
         probefahrt="Längere Strecke mit Landstraßen- oder Autobahnanteil fahren und auf "
                    "Leistungsverlust, Notlauf oder eine einsetzende Regeneration achten."),
    # AGR bewusst OHNE Probefahrt-Symptom: ein defektes AGR äußert sich in der Praxis
    # überwiegend als Fehlerspeichereintrag/Motorkontrollleuchte, nicht zuverlässig als
    # fahrbares Symptom (§6). Nennt die DB-Beschreibung ausdrücklich ein Fahrsymptom,
    # greift stattdessen das Text-Tor `_FAHRSYMPTOME`.
    dict(schluessel="agr", muster=("agr", "abgasrueckfuehr"), sicherheit=False,
         besichtigung="Motorkontrollleuchte prüfen und den Motorraum im Bereich der "
                      "Abgasrückführung auf Rußspuren kontrollieren.",
         probefahrt=None),
    dict(schluessel="adblue", muster=("adblue", "scr", "nox", "abgasrein", "abgasnachbehandlung"),
         sicherheit=False,
         besichtigung="AdBlue-Füllstand und Warnmeldungen im Bordcomputer prüfen; Fehlerspeicher "
                      "auslesen lassen.",
         probefahrt=None),
    dict(schluessel="einspritzung",
         muster=("injektor", "einspritzdues", "einspritzpumpe", "hochdruckpumpe", "common rail",
                 "einspritzanlage", "tandempumpe", "pumpe duese", "pd element", "vergaser",
                 "kraftstoffpumpe"),
         sicherheit=False,
         besichtigung="Motor kalt starten lassen und auf unrunden Lauf sowie auf Rußspuren an den "
                      "Injektorsitzen achten.",
         probefahrt="Auf unrunden Motorlauf, Ruckeln bei konstanter Fahrt und Leistungsverlust "
                    "unter Last achten."),
    # Steuerkette bewusst OHNE Probefahrt: das aussagekräftige Symptom (Rasseln) tritt
    # in den ersten Sekunden nach dem KALTSTART auf — das ist eine Besichtigungs-, keine
    # Fahrbeobachtung.
    dict(schluessel="steuerkette",
         muster=("steuerkette", "kettenspanner", "steuertrieb", "kettentrieb", "kettenrad"),
         sicherheit=False,
         besichtigung="Motor KALT starten lassen (vorher nicht warmlaufen lassen) und in den "
                      "ersten Sekunden auf Rasseln aus dem Steuerkettenbereich achten.",
         probefahrt=None),
    # Root-Cause-Closing (Befund D): die Nockenwellenverstellung sitzt im Motor und
    # ist nicht einsehbar. Ihr beobachtbares Symptom ist dasselbe Kaltstartrasseln
    # plus Fehlerspeicher, keine Sichtprüfung. Steht VOR dem Motorinneren, weil
    # "Nockenwellenversteller" auch "nockenwelle" enthält.
    dict(schluessel="nockenwellenverstellung",
         muster=("nockenwellenversteller", "nockenwellenverstell", "vanos", "valvetronic",
                 "exzenterwelle"),
         sicherheit=False,
         besichtigung="Motor kalt starten lassen und in den ersten Sekunden auf Rasseln oder "
                      "Klappern achten; die Motorkontrollleuchte beachten und den Fehlerspeicher "
                      "auslesen lassen. Die Verstellung selbst ist ohne Zerlegen nicht einsehbar.",
         probefahrt="Auf unrunden Lauf, Ruckeln und Leistungsverlust bei niedriger Drehzahl "
                    "achten."),
    dict(schluessel="zahnriemen", muster=("zahnriemen", "riementrieb", "keilrippenriemen"),
         sicherheit=False,
         besichtigung="Nachweis über den letzten Zahnriemenwechsel prüfen und den Riemen, soweit "
                      "einsehbar, auf Risse und Verglasung kontrollieren.",
         probefahrt=None),
    dict(schluessel="zuendung", muster=("zuendspul", "zuendkerz", "zuendmodul", "zuendanlage"),
         sicherheit=False,
         besichtigung="Motorkontrollleuchte prüfen und den Motor im Leerlauf auf unrunden Lauf "
                      "abhören.",
         probefahrt="Unter Volllast beschleunigen und auf Zündaussetzer, Ruckeln und "
                    "Leistungseinbrüche achten."),
    # Dichtungen am Motor verraten sich über Ölspuren: "Ventildeckel-/
    # Ölfiltergehäusedichtung" ist genau dieser Fall und fiel bisher durch.
    dict(schluessel="oelverlust",
         muster=("oelverbrauch", "oelverlust", "kolbenring", "ventilschaftdicht",
                 "kurbelgehaeuseentlueftung", "kge", "oelpumpe", "oelwanne", "oellec",
                 "ventildeckel", "ventilgehaeusedeckel", "oelfiltergehaeuse", "simmerring",
                 "wellendichtring", "pcv", "oelschlamm", "oelkuehler"),
         sicherheit=False,
         besichtigung="Motorölstand nach Herstellervorgabe prüfen (Peilstab oder "
                      "elektronische Anzeige im Fahrzeugmenü), Motor und Stellplatz auf "
                      "Ölspuren kontrollieren und den Öleinfülldeckel auf Emulsion ansehen.",
         probefahrt=None),
    dict(schluessel="zylinderkopf", muster=("zylinderkopfdichtung", "zylinderkopf", "kopfdichtung"),
         sicherheit=False,
         besichtigung="Kühlmittel auf Ölspuren und den Öldeckel auf mayonnaiseartige Emulsion "
                      "prüfen; nach dem Kaltstart auf weißen Rauch achten.",
         probefahrt=None),
    # Root-Cause-Closing (Befund D): Bauteile im MOTORINNEREN. Der Rückfalltext
    # verlangte hier "Pleuellager und den umliegenden Bereich auf ... Leckagen
    # prüfen": eine Sichtprüfung, die bei einer Besichtigung physisch nicht
    # möglich ist. Prüfbar sind nur Symptome (Geräusche, Warnmeldungen) und
    # Belege; das Bauteil selbst beurteilt nur eine Fachwerkstatt. Der Text nennt
    # das Bauteil, deshalb gilt der Dedup-Schlüssel je Bauteil (`je_bauteil`).
    # Steht HINTER `oelverlust`, damit "Kurbelwellensimmerring" und "Kolbenring"
    # bei der Ölspurenprüfung bleiben, und schließt Sensoren aus
    # ("Kurbelwellensensor" ist Elektrik).
    dict(schluessel="motor_innen",
         muster=("pleuel", "kurbelwelle", "kurbelnabe", "kurbeltrieb", "hauptlager",
                 "lagerschale", "kolben", "zylinderlaufbahn", "laufbuchse", "nikasil",
                 "nockenwelle", "ausgleichswelle", "kipphebel", "stoessel", "ventilfeder",
                 "ventilfuehrung", "ventilspiel", "einlassventil", "verkokung", "ventilsitz",
                 "ventiltrieb"),
         ausschluss=("sensor", "geber"),
         je_bauteil=True,
         sicherheit=False,
         # Release-Hardening (Datenqualität/Inspection-Policy, Task "internal
         # component"): ein Geräuschtest im Stand/auf der Probefahrt wurde bisher
         # wie eine ausreichende Diagnose DIESES Bauteils formuliert ("auf ...
         # Geräusche achten und prüfen, ob Warnleuchten leuchten"). Für ein
         # Bauteil im Motorinneren ist ein unauffälliger Kaltstart aber kein
         # Beleg für einen intakten Zustand — ein schleichender Defekt (z.B. ein
         # Pressverband, der erst unter Last durchrutscht) muss nicht hörbar
         # sein, bevor er einen Schaden verursacht. Die generische Regel gilt für
         # JEDES Bauteil dieser Klasse (Pleuellager, Kurbelwelle, Kolben,
         # Nockenwelle, ...), nicht nur für eines: Geräuschprüfung bleibt ein
         # allgemeiner Anhaltspunkt, wird aber nie als verlässliche Diagnose des
         # konkreten Bauteils dargestellt, und Fehlerspeicher/Historie stehen vor
         # der reinen Höreinschätzung.
         besichtigung="„{bauteil}“ liegt im Motorinneren und ist bei einer Besichtigung nicht "
                      "einsehbar; der Zustand lässt sich dort nicht zuverlässig feststellen. "
                      "Fehlerspeicher auslesen lassen (auch sporadisch gespeicherte Einträge) "
                      "und auf dauerhaft leuchtende Warnleuchten achten. Ein kalter Motorstart "
                      "mit Achten auf Klopf-, Rassel- oder Schlaggeräusche ist dabei nur ein "
                      "allgemeiner Anhaltspunkt und KEINE verlässliche Diagnose dieses "
                      "konkreten Bauteils: den tatsächlichen Zustand kann nur eine "
                      "Fachwerkstatt mit geeigneter Diagnose beurteilen. Nach Wartungs- bzw. "
                      "Reparaturhistorie und Belegen zum Bauteil fragen.",
         probefahrt="Auf Klopf- oder Rasselgeräusche aus dem Motor achten, besonders unter Last "
                    "und beim Gaswegnehmen, und Warnmeldungen im Kombiinstrument beachten: "
                    "ein allgemeiner Anhaltspunkt, keine verlässliche Diagnose dieses "
                    "konkreten Bauteils."),
    dict(schluessel="kuehlung",
         muster=("wasserpumpe", "kuehlmittel", "kuehlsystem", "thermostat", "kuehler",
                 "ladeluftkuehler", "kuehlung", "kuehlwasser"),
         sicherheit=False,
         besichtigung="Kühlmittelstand und den Kühlerbereich auf Leckagen, Trockenspuren und "
                      "Dichtmittelreste prüfen.",
         probefahrt="Kühlmitteltemperatur während der Fahrt beobachten: sie sollte nach dem "
                    "Warmlaufen konstant bleiben."),
    # Kein nacktes "sonde": es steckt in "insbesondere". Die Lambdasonde trifft
    # über "lambda". Zylinderabschaltung und Ansaugkrümmer (Drallklappen) zeigen
    # sich über Fehlerspeicher und Motorlauf, der Krümmer gehört nicht zur
    # Abgasanlage.
    dict(schluessel="sensorik",
         muster=("sensor", "luftmassenmesser", "lmm", "drosselklappe", "drallklappen",
                 "steuergeraet", "motorsteuer", "lambda", "sekundaerluft", "leerlaufregel",
                 "zylinderabschaltung", "ansaugkruemmer", "saugrohr"),
         sicherheit=False,
         besichtigung="Fehlerspeicher auslesen lassen und auf eine aktive Motorkontrollleuchte "
                      "achten: auch auf sporadisch gespeicherte Einträge.",
         probefahrt=None),
    dict(schluessel="abgasanlage", muster=("auspuff", "abgasanlage", "katalysator", "kruemmer"),
         sicherheit=False,
         besichtigung="Abgasanlage von unten auf Durchrostung, Flickstellen und lose Aufhängungen "
                      "prüfen.",
         probefahrt="Auf dröhnende oder blecherne Abgasgeräusche unter Last achten."),

    # ── Elektrik / Komfort ───────────────────────────────────────────────────
    dict(schluessel="hochvoltbatterie",
         muster=("hochvolt", "traktionsbatterie", "antriebsbatterie", "hv batterie"),
         sicherheit=False,
         besichtigung="Angezeigte Reichweite und (falls im Bordmenü verfügbar) den "
                      "Batteriegesundheitswert (SoH) prüfen.",
         probefahrt=None),
    dict(schluessel="starterbatterie",
         muster=("12v", "starterbatterie", "batterie", "lichtmaschine", "generator",
                 "anlasser", "startproblem", "startverhalten"),
         sicherheit=False,
         besichtigung="Fahrzeug KALT starten lassen und das Startverhalten beobachten; Alter und "
                      "Ladezustand der Batterie erfragen.",
         probefahrt=None),
    dict(schluessel="infotainment",
         # Root-Cause-Closing (§9, Production-Run Mercedes C300 W205): "COMAND"
         # (Mercedes) fehlte in der Markenliste, obwohl "iDrive" (BMW) und "MMI"
         # (Audi) längst enthalten sind — ein unvollständiges, aber generisches
         # Vokabular, kein markenspezifischer Sonderfall. Ohne Treffer landete
         # das Bauteil in einer anderen Tabellenzeile und erbte deren Probefahrt-
         # text (Beschleunigung/Schaltverhalten) — fachlich falsch für ein
         # Infotainmentsystem.
         # Final-Stabilization (Cluster I): Infotainment ist eine eigene
         # Prüfklasse mit eigener Stand- UND Fahrprüfung. Die Probefahrt beobachtet
         # nur, was während der Fahrt am System selbst sichtbar wird (GPS, Audio,
         # Neustarts) — nie Ruckeln/Beschleunigung. Allgemeine Elektrik steht in
         # `elektrik` (keine Fahrprüfung).
         muster=("infotainment", "idrive", "mmi", "comand", "mbux", "uconnect", "intellilink",
                 "sensus", "navi", "headunit", "head unit", "multimedia", "touchscreen",
                 "bluetooth", "carplay", "radio", "display"),
         sicherheit=False,
         besichtigung="Im Stand das Infotainment prüfen: Systemstart, Touch-/Controller-"
                      "Bedienung, Display, Audio, Bluetooth-Kopplung und Navigation; auf "
                      "Neustarts, Einfrieren und Aussetzer achten.",
         probefahrt="Während der Fahrt nur beobachten: Navigation/GPS-Position stabil, Audio "
                    "ohne Aussetzer, kein Neustart von Display oder System."),
    dict(schluessel="elektrik",
         muster=("bordcomputer", "software", "elektronik", "elektrik", "bussystem", "kabelbaum",
                 "zentralverriegelung", "wegfahrsperre", "kombiinstrument",
                 "elektrische heckklappe"),
         sicherheit=False,
         besichtigung="Alle elektrischen Funktionen im Stand durchtesten: Bedienelemente, "
                      "Fensterheber, Beleuchtung, Anzeigen: auf Neustarts und Aussetzer achten.",
         probefahrt=None),
    dict(schluessel="klimaanlage", muster=("klima",), sicherheit=False,
         besichtigung="Klimaanlage einschalten und prüfen, ob sie spürbar und dauerhaft kühlt; "
                      "auf Geruch und Kompressorgeräusch achten.",
         probefahrt=None),
    # Root-Cause-Closing (Befund B): hier stand das nackte Muster "dach". Damit
    # bekam "CFK-Dach Klarlack", ein festes Dach mit einem Lackthema, die
    # Öffnungs- und Dichtungsprüfung eines Schiebedachs. Die Prüfung gilt nur für
    # Dächer und Fenster, die sich öffnen lassen, und für Wassereintritt.
    dict(schluessel="dach_fenster",
         muster=("fensterheber", "panoramadach", "schiebedach", "glasdach", "hubdach",
                 "faltdach", "sonnendach", "verdeck", "hardtop", "wasserablauf",
                 "undicht", "wassereinbruch", "wassereintritt", "feuchtigkeit"),
         sicherheit=False,
         besichtigung="Fenster und Dach mehrfach öffnen und schließen; Dichtungen, Wasserabläufe, "
                      "Fußräume und Innenhimmel auf Feuchtigkeit und Wasserränder prüfen.",
         probefahrt=None),
    dict(schluessel="beleuchtung",
         muster=("beleuchtung", "scheinwerfer", "xenon", "ruckfahrkamera", "kamera", "assistenz"),
         sicherheit=False,
         besichtigung="Alle Leuchten sowie Kamera- und Assistenzanzeigen im Stand einzeln "
                      "durchschalten.",
         probefahrt=None),
    dict(schluessel="innenraum",
         muster=("innenraum", "sitz", "polster", "verkleidung", "armaturenbrett", "lenkrad"),
         sicherheit=False,
         besichtigung="Sitze, Verkleidungen und Bedienelemente auf Verschleiß, Risse und "
                      "Feuchtigkeit prüfen. Abnutzung muss zur angegebenen Laufleistung passen.",
         probefahrt=None),
    # Root-Cause-Closing (Befund B): Oberflächen- und Materialthemen (Klarlack,
    # CFK, Chrom, Beschichtung) brauchen eine Sichtprüfung auf Risse, Ablösung
    # und Trübung, keine Spaltmaßprüfung. Steht VOR `karosserie`, weil
    # "Klarlack" auch "lack" enthält.
    dict(schluessel="oberflaeche",
         muster=("klarlack", "lackabl", "lackschad", "abblaetter", "oberflaeche", "cfk",
                 "carbon", "kohlefaser", "chrom", "zierleiste", "folierung", "truebung",
                 "verblass", "ausbleich"),
         je_bauteil=True,
         sicherheit=False,
         besichtigung="„{bauteil}“ bei Tageslicht aus mehreren Blickwinkeln ansehen: auf Risse, "
                      "Ablösungen, Blasen, Trübungen und Spuren einer Nachlackierung oder "
                      "Reparatur achten.",
         probefahrt=None),
    dict(schluessel="karosserie", muster=("lack", "karosserie", "tuer", "haube", "spaltmass"),
         sicherheit=False,
         besichtigung="Spaltmaße, Lackstruktur und Farbtonunterschiede rundum prüfen. "
                      "Abweichungen deuten auf eine Reparatur hin.",
         probefahrt=None),
    # Generischer Motor-Eintrag ganz am Ende: greift nur, wenn kein spezifischerer
    # Eintrag passt (z.B. Bauteil schlicht "Motor").
    dict(schluessel="motor", muster=("motor", "aggregat"), sicherheit=False,
         besichtigung="Motorraum auf Ölspuren, Leckagen und auffällig frische Reinigungsspuren "
                      "prüfen; Kaltstartverhalten und Leerlauf beobachten.",
         probefahrt="Auf ungewöhnliche Motorgeräusche, Leistungsverlust und Rauchentwicklung "
                    "unter Last achten."),
)


def _komponente(bauteil: str | None) -> dict | None:
    """Erster passender Tabelleneintrag — oder None (dann greift der Fallback)."""
    n = _norm(bauteil)
    if not n:
        return None
    for eintrag in _KOMPONENTEN:
        if any(a in n for a in eintrag.get("ausschluss", ())):
            continue
        if any(m in n for m in eintrag["muster"]):
            return eintrag
    return None


# ── Prüfklassen (Root-Cause-Closing, Befund B/D) ─────────────────────────────
#
# WIE sich ein Bauteil bei einem Gebrauchtwagenkauf überhaupt prüfen lässt. Die
# Klasse beschreibt die Prüfbarkeit, nicht das Fahrzeug: ein Bremsbelag ist
# sichtbar, ein Pleuellager nicht. Sie macht die Regel "keine unmögliche
# Sichtprüfung" für jede Tabellenzeile testbar.
KLASSE_SICHTBAR = "sichtbar"          # direkt ansehbar (Bremsen, Reifen, Leuchten)
KLASSE_FAHRWERK = "fahrwerk"          # teils einsehbar, dazu fahrbares Symptom
KLASSE_FLUESSIGKEIT = "fluessigkeit"  # Dichtungen, Öl, Kühlung: Spuren sind sichtbar
KLASSE_ELEKTRONIK = "elektronik"      # Funktionstest, Warnleuchten, Fehlerspeicher
KLASSE_INTERN = "intern"              # Motorinneres: nur Symptome, Diagnose, Belege
KLASSE_ANTRIEB = "antrieb"            # Getriebe, Kupplung, Allrad: Fahrverhalten
KLASSE_ANBAUTEIL = "anbauteil"        # Motoranbauteil, teilweise einsehbar
KLASSE_ABGAS = "abgas"
KLASSE_OBERFLAECHE = "oberflaeche"    # Lack, Material, Rost, Karosserie
KLASSE_KOMFORT = "komfort"            # Klima, Dach/Fenster, Innenraum
KLASSE_UNBEKANNT = "unbekannt"        # nicht in der Tabelle: KEINE Sichtprüfung

_KLASSE_JE_EINTRAG: dict[str, str] = {
    "bremsen": KLASSE_SICHTBAR, "lenkung": KLASSE_FAHRWERK, "fahrwerk": KLASSE_FAHRWERK,
    "luftfederung": KLASSE_FAHRWERK, "raeder": KLASSE_SICHTBAR, "airbag": KLASSE_ELEKTRONIK,
    "rost": KLASSE_OBERFLAECHE, "automatikgetriebe": KLASSE_ANTRIEB, "getriebe": KLASSE_ANTRIEB,
    "kupplung": KLASSE_ANTRIEB, "zweimassenschwungrad": KLASSE_ANTRIEB,
    "allradantrieb": KLASSE_ANTRIEB, "turbolader": KLASSE_ANBAUTEIL,
    "partikelfilter": KLASSE_ABGAS, "agr": KLASSE_ABGAS, "adblue": KLASSE_ABGAS,
    "einspritzung": KLASSE_ANBAUTEIL, "steuerkette": KLASSE_INTERN,
    "nockenwellenverstellung": KLASSE_INTERN, "zahnriemen": KLASSE_ANBAUTEIL,
    "zuendung": KLASSE_ELEKTRONIK, "oelverlust": KLASSE_FLUESSIGKEIT,
    "zylinderkopf": KLASSE_INTERN, "motor_innen": KLASSE_INTERN,
    "kuehlung": KLASSE_FLUESSIGKEIT, "sensorik": KLASSE_ELEKTRONIK, "abgasanlage": KLASSE_ABGAS,
    "hochvoltbatterie": KLASSE_ELEKTRONIK, "starterbatterie": KLASSE_ELEKTRONIK,
    "infotainment": KLASSE_ELEKTRONIK, "elektrik": KLASSE_ELEKTRONIK,
    "adaptive_daempfer": KLASSE_FAHRWERK, "klimaanlage": KLASSE_KOMFORT,
    "dach_fenster": KLASSE_KOMFORT, "beleuchtung": KLASSE_SICHTBAR,
    "innenraum": KLASSE_KOMFORT, "oberflaeche": KLASSE_OBERFLAECHE,
    "karosserie": KLASSE_OBERFLAECHE, "motor": KLASSE_ANBAUTEIL,
}


def pruefklasse(bauteil: str | None) -> str:
    """Prüfklasse eines Bauteils; `KLASSE_UNBEKANNT`, wenn die Tabelle es nicht kennt."""
    komp = _komponente(bauteil)
    return _KLASSE_JE_EINTRAG.get(komp["schluessel"], KLASSE_UNBEKANNT) if komp \
        else KLASSE_UNBEKANNT


def _schluessel(komp: dict | None, bauteil: str) -> str:
    """Dedup-Schlüssel einer Aktion.

    Einträge, deren Text das Bauteil selbst nennt (`je_bauteil`), dürfen NICHT
    zusammenfallen: sonst verschluckte "Pleuellager" die Kurbelnabe, weil beide
    zum Motorinneren gehören.
    """
    if not komp:
        return _slug(bauteil)
    if komp.get("je_bauteil"):
        return f"{komp['schluessel']}-{_slug(bauteil)}"
    return komp["schluessel"]


# N11-Fix (ENFAL-Testabsicherung, 2026-11): `_schluessel()` fällt für Einträge
# ohne `je_bauteil` (z.B. "automatikgetriebe") generisch auf die grobe
# Prüfklasse zurück -- richtig für Besichtigung/Probefahrt/Schwachstelle, wo
# mehrere benannte Bauteile EINE gemeinsame, sinnvolle Sicht-/Fahrprüfung
# teilen ("Hinterachsträger-Buchse" + "EDC-Dämpfer" -> eine Fahrwerksprüfung).
# Für eine konkrete WARTUNGSINTERVALL-Aussage (Verkäuferfrage/Dokument) ist
# dieselbe Grobgranularität falsch: "Automatikgetriebeöl" (60.000 km/4 Jahre)
# und "Automatikgetriebe-Ölkühlerschläuche und -anschlüsse" (45.000 km/3
# Jahre) sind zwei eigenständige, unterschiedlich befristete Nachweispflichten
# -- keine gemeinsam prüfbare Symptomgruppe. Jedes bereits bei der
# Fakten-Extraktion deduplizierte WebFakt/Insight (app.technical_research,
# N4-Fix) trägt hier IMMER einen bauteilgenauen `bauteil`-Text, deshalb gilt
# für Wartungsintervall-Aktionen IMMER die bauteilgenaue Variante --
# unabhängig vom `je_bauteil`-Flag der geteilten Prüfklassen-Tabelle, die
# weiterhin ausschließlich für Besichtigung/Probefahrt/Schwachstelle gilt und
# von dieser Funktion nicht verändert wird.
#
# N12/N13-Nachtrag ("Wartungsbedingungen und Tätigkeit durchgängig erhalten",
# 2026-11): zwei verschiedene, upstream NICHT zusammengeführte Wartungs-
# aussagen können denselben `bauteil`-Anzeigetext tragen (z.B. zwei
# Dokumentzeilen zu "Bremsflüssigkeit" mit unterschiedlichem Intervall/
# Bedingung) -- reine Bauteilgleichheit allein würde sie hier fälschlich
# wieder zusammenführen. `merkmal_text` (die volle Aussage/der Intervalltext
# der Aktion) wird deshalb über die bestehende, bereits produktiv genutzte
# Intervall-Normalisierung (`_wartung_merkmal_normalisiert()`,
# app.technical_research -- dieselbe Funktion, die auch die Fakten-Extraktion
# für den Dedupe/Nicht-Dedupe-Entscheid nutzt) in den Schlüssel aufgenommen.
# Zwei Quellen derselben Aussage (identisches Intervall) ergeben weiterhin
# denselben Schlüssel und werden zusammengeführt; unvereinbare Intervalle
# desselben Bauteils bleiben getrennt. Ohne erkennbares Intervall im
# `merkmal_text` (z.B. `None`) bleibt das Verhalten unverändert bauteilgenau.
def _schluessel_wartungsintervall(komp: dict | None, bauteil: str,
                                  merkmal_text: str | None = None) -> str:
    basis = f"{komp['schluessel']}-{_slug(bauteil)}" if komp else _slug(bauteil)
    if not merkmal_text:
        return basis
    merkmal = _wartung_merkmal_normalisiert(merkmal_text)
    # N13-Nachtrag: dieselbe Textgrundlage belegt auch die Tätigkeit
    # (ersetzen/pruefen, s. `_wartung_aktion()`) -- zwei Wartungen desselben
    # Bauteils und Intervalls, aber mit NACHWEISLICH unterschiedlicher
    # Tätigkeit (z.B. "prüfen" vs. "wechseln"), sind keine Duplikate und
    # dürfen nicht allein über Bauteil+Intervall zusammenfallen. "unbestimmt"
    # (aus dem Text nicht ableitbar) wird NICHT Teil des Schlüssels -- zwei
    # Erwähnungen mit unbestimmter Tätigkeit bleiben zusammenführbar.
    taetigkeit = _wartung_aktion(merkmal_text)
    teile = [t for t in (merkmal, taetigkeit if taetigkeit != "unbestimmt" else None) if t]
    return f"{basis}-{'-'.join(teile)}" if teile else basis


def _besichtigung(komp: dict | None, bauteil: str) -> str | None:
    """Besichtigungstext eines Bauteils — oder None, wenn keiner sinnvoll ist.

    Root-Cause-Closing (Befund D): für Bauteile, die die Tabelle nicht kennt,
    stand hier "<Bauteil> und den umliegenden Bereich auf erkennbare
    Auffälligkeiten prüfen (Zustand, Leckagen, Geräusche, Warnmeldungen)". Das
    unterstellt, dass jedes Bauteil sichtbar und undicht werden kann, und
    erzeugte beim BMW M4 eine Sichtprüfung der Pleuellager. Ohne bekannte
    Prüfklasse entsteht jetzt KEINE Besichtigungsaktion: Verkäuferfrage und
    Nachweis entstehen weiterhin, und eine erfundene Prüfung ist schlechter als
    keine. Gemessen: 607 Bauteilzeilen landeten im Rückfall, die häufigsten
    davon stehen jetzt in der Tabelle.
    """
    text = (komp or {}).get("besichtigung")
    return text.format(bauteil=bauteil) if text else None


# ── Zweites Probefahrt-Tor: explizites Fahrsymptom im Evidence-TEXT (§6) ──────
#
# Die Bauteil-Tabelle deckt den fachlichen Regelfall ab. Nennt die DB-Beschreibung
# darüber hinaus AUSDRÜCKLICH ein Fahrsymptom, ist auch das eine belastbare
# Grundlage — dann stammt die Beobachtbarkeit direkt aus der Evidence selbst.
# Beides sind bewusst die EINZIGEN zwei Tore: existiert weder ein Eintrag mit
# Probefahrt-Symptom noch ein Symptomwort im Text, entsteht KEINE Probefahrt-Aktion
# ("Bauteil X kann ausfallen" allein reicht nicht).
_FAHRSYMPTOME: tuple[tuple[tuple[str, ...], str], ...] = (
    (("ruckel", "ruckelt", "aussetzer", "zundaussetzer"),
     "Auf Ruckeln und Aussetzer achten: bei konstanter Fahrt ebenso wie beim Beschleunigen."),
    (("schaltverhalten", "schaltruck", "schaltschlag", "gangwechsel", "schaltet"),
     "Schaltverhalten prüfen: Schaltschläge, Ruckeln und verzögerte Gangwechsel."),
    (("poltern", "knarz", "klapper"),
     "Auf Poltern, Knarzen oder Klappern achten: besonders auf schlechter Fahrbahn."),
    (("rassel", "klacker"),
     "Auf Rasseln oder Klackern aus dem Antriebsbereich achten."),
    (("leistungsverlust", "notlauf", "leistungseinbruch"),
     "Auf Leistungsverlust oder einen einsetzenden Notlauf unter Last achten."),
    (("vibration", "unwucht"),
     "Auf Vibrationen in Lenkrad oder Aufbau bei höherer Geschwindigkeit achten."),
    (("quietsch", "pfeif", "heul", "schleif"),
     "Auf Quietschen, Pfeifen, Heulen oder Schleifen achten, das sich mit Last oder "
     "Geschwindigkeit ändert."),
    (("geraeusch",),
     "Auf ungewöhnliche Geräusche während der Fahrt achten und die Fahrsituation notieren, "
     "in der sie auftreten."),
)


# Final-Stabilization (Cluster I): das Text-Tor darf nur Prüfklassen ein
# Fahrsymptom zuordnen, bei denen es fachlich ein Fahrverhalten gibt. Vorher
# bekam ein Infotainment-Hinweis mit dem Wort "Aussetzer" den Antriebstext
# "Auf Ruckeln und Aussetzer achten: … beim Beschleunigen" — ein Keyword traf,
# die Prüfklasse wurde ignoriert. Für Elektronik, Komfort, Oberfläche und
# sichtbare Bauteile gilt ausschließlich der Tabellentext der Komponente.
_KLASSEN_OHNE_TEXTSYMPTOM = ("elektronik", "komfort", "oberflaeche", "sichtbar")


def _probefahrt_symptom(komp: dict | None, *texte: str | None) -> str | None:
    """Die EINE Probefahrt-Entscheidung: Tabellentext der Komponente, sonst das
    Text-Tor — aber nur für Prüfklassen mit fahrbarem Verhalten."""
    if komp and komp.get("probefahrt"):
        return komp["probefahrt"]
    if komp and _KLASSE_JE_EINTRAG.get(komp["schluessel"]) in _KLASSEN_OHNE_TEXTSYMPTOM:
        return None
    return _fahrsymptom_aus_text(*texte)


def _fahrsymptom_aus_text(*texte: str | None) -> str | None:
    """Erstes ausdrücklich genanntes Fahrsymptom in der Evidence-Beschreibung."""
    n = " ".join(_norm(t) for t in texte if t)
    if not n:
        return None
    for worte, satz in _FAHRSYMPTOME:
        if any(w in n for w in worte):
            return satz
    return None


# ── Hilfsfunktionen auf den Insights ─────────────────────────────────────────

_HOHE_SCHWERE = ("hoch", "kritisch", "sehr hoch")
_KOSTEN_ZAHL = re.compile(r"\d")


def _bauteil_aus_schwachstelle(i: Insight) -> str:
    """Bauteil einer Baureihen-Schwachstelle.

    `build_insights` legt das Bauteil als `quellen[0].ref` ab; der Titel ist
    `"<Bauteil> — bekannte Schwachstelle"`. Primär wird `ref` gelesen (belastbar),
    der Titel dient nur als Rückfallebene.
    """
    if getattr(i, "bauteil", None):
        return i.bauteil.strip()
    for q in i.quellen:
        if q.typ == "datenbank" and q.ref:
            return q.ref.strip()
    return titel_bauteil(i.titel) or "Schwachstelle"


def _bauteil_aus_motorproblem(i: Insight) -> str:
    """Bauteil eines Motorproblems.

    Seit dem Root-Cause-Closing trägt das Insight das Bauteil selbst. Für ältere
    Insights bleibt der Titel die Rückfallebene: `"<Bauteil> (<Motor>)"`, neu mit
    angehängter Beleglage (`": gemeldeter Hinweis"`). Die Motorbezeichnung steht
    immer als LETZTE Klammergruppe; Bauteile mit eigener Klammer
    ("Dieselpartikelfilter (DPF)") bleiben dadurch erhalten.
    """
    if getattr(i, "bauteil", None):
        return i.bauteil.strip()
    titel = re.sub(r":\s*(?:gemeldeter Hinweis|bekanntes Motorproblem)\s*$", "", i.titel or "")
    return re.sub(r"\s*\([^()]*\)\s*$", "", titel).strip() or "Motorproblem"


def _motorproblem_paare(insights: list[Insight], motor_match: dict | None,
                        baujahr: int | None) -> list[tuple[Insight, dict]]:
    """Ordnet jedem Motorproblem-Insight seinen DB-Rohsatz zu (für `bauteil`/`kosten_ca`).

    `build_insights` iteriert `motor_match["schwachstellen_motor"]` in DB-Reihenfolge
    und überspringt genau die Sätze, für die `_baujahr_passt(...) is False` gilt.
    Hier wird DIESELBE zentrale Funktion mit derselben Regel verwendet (§9: keine
    zweite, abweichende Baujahreslogik) und die gefilterte Liste positionsweise mit
    den Insights gepaart.

    Sicherung gegen stille Fehlzuordnung: jedes Paar wird über die `beschreibung`
    verifiziert. Passt sie nicht, wird der Rohsatz VERWORFEN (kein `kosten_ca`,
    Bauteil kommt dann aus dem Titel) statt einer falschen Zuordnung.
    """
    mp = [i for i in insights if i.kategorie == "motorproblem"]
    if not mp or not motor_match:
        return []
    alle = motor_match.get("schwachstellen_motor") or []
    # Root-Cause-Closing: Insights aus `build_insights` tragen ihre Herkunftszeile
    # (`fakt_ref`). Das Paaren darüber ist robust gegen die kanonische
    # Zusammenführung, die einzelne Motorproblem-Insights entfernt und damit die
    # Positionen verschiebt.
    je_id = {s.get("id"): s for s in alle if s.get("id") is not None}
    roh = [s for s in alle if _baujahr_passt(s.get("baujahre"), baujahr) is not False]
    paare: list[tuple[Insight, dict]] = []
    for n, insight in enumerate(mp):
        ref = getattr(insight, "fakt_ref", None) or ""
        if ref.startswith("schwachstelle_motor#"):
            try:
                satz_ref = je_id.get(int(ref.split("#", 1)[1]))
            except ValueError:
                satz_ref = None
            paare.append((insight, satz_ref or {}))
            continue
        satz = roh[n] if n < len(roh) else None
        if satz is not None and (satz.get("beschreibung") or "").strip() == insight.beschreibung:
            paare.append((insight, satz))
        else:
            if satz is not None:
                log.info("Kaufaktionen: Motorproblem-Rohsatz passt nicht zum Insight %s "
                         "— Rohdaten verworfen", insight.id)
            paare.append((insight, {}))
    return paare


def _kostenhinweis(kosten_ca: str | None) -> str | None:
    """`kosten_ca` nur übernehmen, wenn wirklich ein Betrag drinsteht.

    Die Spalte ist Freitext und enthält u.a. '—' oder 'Herstellergarantie/Rückruf'.
    Ohne Ziffer wird nichts ausgegeben — lieber kein Kostenhinweis als ein leerer.
    """
    # Final-Stabilization (Cluster L): EIN Format ("ca. 300 €", "ca. 300–500 €")
    # oder "Kostenangabe nicht verifiziert" — nie eine nackte Zahl ohne Einheit.
    from app.anzeige import kosten_anzeige
    return kosten_anzeige(kosten_ca)


def _mangel_kurz(insight) -> str:
    """Kurzer Rückruftitel — bevorzugt das strukturierte Feld `kurztitel`.

    KaufCheck RC1: vorher wurde der Insight-Titel am ersten ":" zerlegt und nach
    60 Zeichen mit "…" abgeschnitten ("Aufgrund fehlerhafter Auslegung kann es bei
    hohen Belastunge…"). Akzeptiert aus Kompatibilität auch einen Titel-String.
    """
    kurz = getattr(insight, "kurztitel", None)
    if kurz:
        return kurz
    titel = insight if isinstance(insight, str) else (getattr(insight, "titel", "") or "")
    teil = titel.split(":", 1)[-1].strip()
    return (teil[:60].rstrip() + "…") if len(teil) > 61 else teil


def _kba_ref(i: Insight) -> str | None:
    for q in i.quellen:
        if q.typ == "rueckruf_kba" and q.ref:
            return q.ref.strip()
    return None


# ── Sammler ──────────────────────────────────────────────────────────────────

# SW-N19-A: Herkunft der Fragen, die ein Überlauf des Verkäuferfragen-Limits nicht ersatzlos verlieren darf.
_PROBLEM_KATEGORIEN = ("schwachstelle", "web_schwachstelle", "motorproblem")
_RUECKRUF_KATEGORIEN = ("rueckruf", "web_rueckruf", "web_serviceaktion")


class _Sammler:
    """Sammelt Aktionen, dedupliziert konservativ und sortiert deterministisch.

    Deduplizierung (§13) greift pro Bereich über den Schlüssel (Bereich + Bauteil-/
    Themenschlüssel). Trifft dieselbe Sache zweimal zu (Baureihen-Schwachstelle UND
    Motorproblem am selben Bauteil), entsteht EINE Aktion, die BEIDE Evidence-IDs
    trägt — der höhere Rang und der bereits gesetzte Text gewinnen.

    Ausdrücklich KEIN Duplikat ist dieselbe Sache in VERSCHIEDENEN Bereichen: eine
    Besichtigungsprüfung und eine Verkäuferfrage zum selben Bauteil sind zwei
    unterschiedliche fachliche Handlungen und bleiben beide erhalten.
    """

    def __init__(self) -> None:
        self._pro_bereich: dict[str, dict[str, Kaufaktion]] = {
            BESICHTIGUNG: {}, PROBEFAHRT: {}, VERKAEUFERFRAGEN: {}, DOKUMENTE: {}}
        # Root-Cause-Closing: welches Bauteil eine Aktion zuerst benannt hat und
        # welche weiteren Bauteile unter demselben Schlüssel zusammengefallen sind.
        self._erstes_bauteil: dict[tuple[str, str], str] = {}
        self._weitere_bauteile: dict[tuple[str, str], list[str]] = {}
        # KCR-05 (Live-Runde 11.12., Astra): Kostenangabe eines zusammengefallenen WEITEREN Bauteils. Sie gehört zu
        # diesem Bauteil ("Thermostatgehäuse"), nicht zur Aktion, deren Titel das erste Bauteil nennt ("Wasserpumpe").
        self._weitere_kosten: dict[tuple[str, str], dict[str, str]] = {}
        # F2: Position des zugehörigen Wartungs-Insights in der Wartungsauswahl (Reihenfolge der `insights`).
        self._ordnung: dict[tuple[str, str], int] = {}
        # Variante (a): kompakte, konkrete Zeile je Wartungsaktion (Bauteil, Tätigkeit, Intervall, Bedingungen),
        # mit der ein durch das Limit gekappter Wartungspunkt sichtbar bleibt.
        self._kompakt: dict[tuple[str, str], str] = {}

    def add(self, bereich: str, schluessel: str, titel: str, aktion: str, rang: int,
            *, evidence_ids: list[str] | None = None, kategorie: str | None = None,
            schweregrad: str | None = None, kostenhinweis: str | None = None,
            gruppe: str | None = None, bauteil: str | None = None,
            ordnung: int | None = None, kompakt: str | None = None) -> None:
        if not aktion:
            return
        if ordnung is not None:
            self._ordnung.setdefault((bereich, schluessel), ordnung)
        if kompakt:
            self._kompakt.setdefault((bereich, schluessel), kompakt)
        vorhanden = self._pro_bereich[bereich].get(schluessel)
        if vorhanden is not None:
            for ev in evidence_ids or []:
                if ev not in vorhanden.evidence_ids:
                    vorhanden.evidence_ids.append(ev)
            if rang > vorhanden.rang:
                vorhanden.rang = rang
                vorhanden.prioritaet = _prioritaet(rang)
            # Zwei verschiedene Bauteile derselben Prüfklasse ("Hinterachsträger-
            # Buchse" und "EDC-Dämpfer" -> Fahrwerk) ergeben EINE Aktion. Der Text
            # nannte bisher nur das erste Bauteil, das zweite verschwand still.
            erstes = self._erstes_bauteil.get((bereich, schluessel))
            anderes_bauteil = bool(bauteil and erstes and _norm(bauteil) != _norm(erstes))
            if anderes_bauteil:
                weitere = self._weitere_bauteile.setdefault((bereich, schluessel), [])
                if all(_norm(bauteil) != _norm(w) for w in weitere):
                    weitere.append(bauteil)
                # KCR-05: die Kostenangabe bleibt beim Bauteil, zu dem sie hinterlegt ist. Bisher wurde sie zum
                # `kostenhinweis` der vorhandenen Aktion -- die Karte "Wasserpumpe" zeigte dann "Kostenhinweis: ca.
                # 300 €", obwohl der Betrag zum Thermostatgehäuse gehört. Ein gleicher Namensanfang begründet keine
                # Übernahme ("Kühlmittel-Pumpe"/"Kühlmittel-Thermostat", "Brems-Scheiben"/"Brems-Leitungen" sind
                # verschiedene Bauteile): der Betrag steht sichtbar beim Bauteil im Zusatz "Gilt auch für".
                if kostenhinweis:
                    self._weitere_kosten.setdefault((bereich, schluessel), {}).setdefault(bauteil, kostenhinweis)
            elif kostenhinweis and not vorhanden.kostenhinweis:
                vorhanden.kostenhinweis = kostenhinweis
            return
        self._pro_bereich[bereich][schluessel] = Kaufaktion(
            id=f"{_ID_PREFIX[bereich]}-{schluessel}",
            bereich=bereich, typ=TYP_SPEZIFISCH, titel=titel, aktion=aktion,
            prioritaet=_prioritaet(rang), rang=rang,
            evidence_ids=list(evidence_ids or []), kategorie=kategorie,
            schweregrad=schweregrad, kostenhinweis=kostenhinweis, gruppe=gruppe,
        )
        if bauteil:
            self._erstes_bauteil[(bereich, schluessel)] = bauteil

    def _sortiert(self, bereich: str) -> list[Kaufaktion]:
        """Höchster Rang zuerst, bei gleichem Rang stabil nach ID (§12) -- unverändert für JEDE Aktion ohne
        Wartungsauswahl-Position. F2 ordnet ausschließlich die Wartungsaktionen UNTEREINANDER: innerhalb eines
        Rangs nehmen sie genau die Plätze ein, die sie nach ID ohnehin hätten, aber in der Reihenfolge der
        Wartungsauswahl. Gegenüber Rückrufen, Schwachstellen, Inserat-Punkten gleichen Rangs entsteht dadurch
        weder Vor- noch Nachrang."""
        def pos(a: Kaufaktion) -> int | None:
            return self._ordnung.get((bereich, a.id.split("-", 1)[1]))
        reihe = sorted(self._pro_bereich[bereich].values(), key=lambda a: (-a.rang, a.id))
        out = list(reihe)
        start = 0
        while start < len(reihe):
            ende = start
            while ende < len(reihe) and reihe[ende].rang == reihe[start].rang:
                ende += 1
            plaetze = [n for n in range(start, ende) if pos(reihe[n]) is not None]
            wartung = sorted((reihe[n] for n in plaetze), key=lambda a: (pos(a), a.id))
            for n, a in zip(plaetze, wartung):
                out[n] = a
            start = ende
        return out

    def _gilt_auch(self, bereich: str, schluessel: str) -> str:
        """Zusatz 'Gilt auch für: „A“, „B“ (Kostenhinweis: ca. 300 €).' -- die Kostenangabe steht am Bauteil, zu dem sie
        hinterlegt ist (KCR-05). Leer, wenn unter dem Schlüssel nur ein Bauteil liegt."""
        weitere = self._weitere_bauteile.get((bereich, schluessel))
        if not weitere:
            return ""
        kosten = self._weitere_kosten.get((bereich, schluessel), {})
        teile = [f"„{w}“" + (f" (Kostenhinweis: {kosten[w]})" if kosten.get(w) else "") for w in weitere]
        return " Gilt auch für: " + ", ".join(teile) + "."

    def liste(self, bereich: str) -> list[Kaufaktion]:
        """Höchste Relevanz zuerst; bei Ranggleichheit ID (§12), Wartungen untereinander nach Auswahl (F2)."""
        aktionen = self._sortiert(bereich)
        out: list[Kaufaktion] = []
        for a in aktionen[:MAX_SPEZIFISCH_PRO_BEREICH]:
            zusatz = self._gilt_auch(bereich, a.id.split("-", 1)[1])
            if zusatz:
                a = a.model_copy(update={"aktion": a.aktion + zusatz})
            out.append(a)
        return self._mit_wartungsrest(bereich, out, aktionen[MAX_SPEZIFISCH_PRO_BEREICH:])

    @staticmethod
    def _ist_wartung(a: Kaufaktion) -> bool:
        return a.kategorie in ("wartung", "web_wartung")

    @staticmethod
    def _rest_einleitung(bereich: str) -> str:
        # "jeweils" statt "ebenfalls": die Restzeile übernimmt nichts vom Träger (weder dessen Tätigkeit noch
        # eine Anwendbarkeitsfrage); was für den einzelnen Punkt gilt, steht in seiner eigenen Klammer.
        # Ergebnisoffen: die Durchführung wird nicht vorausgesetzt.
        return ("Weitere ausgewählte Wartungspunkte, jeweils nach Durchführung, Datum, Kilometerstand und Beleg fragen: "
                if bereich == VERKAEUFERFRAGEN else
                "Weitere ausgewählte Wartungspunkte, jeweils falls durchgeführt Rechnung oder Serviceheft-Eintrag mit "
                "Datum und Kilometerstand zeigen lassen: ")

    def _rest_zeilen(self, bereich: str, rest: list[Kaufaktion]) -> tuple[list[str], list[str]]:
        """Je gekapptem Wartungspunkt EINE konkrete Zeile (Bauteil, Tätigkeit, Intervall, Bedingungen) und die
        Evidenz-IDs, jeweils aus derselben Aktion -- die Zeile nennt ihr Bauteil selbst, die ID gehört zu ihm."""
        zeilen: list[str] = []
        evidenz: list[str] = []
        for a in rest:
            schluessel = a.id.split("-", 1)[1]
            zeile = self._kompakt.get((bereich, schluessel)) or (
                f"„{self._erstes_bauteil.get((bereich, schluessel)) or a.titel}“")
            # unter demselben Schlüssel zusammengefallene Bauteile gehen mit dem Punkt nicht verloren
            zeile += self._gilt_auch(bereich, schluessel)
            if zeile not in zeilen:
                zeilen.append(zeile)
            evidenz += [e for e in a.evidence_ids if e not in evidenz]
        return zeilen, evidenz

    def _mit_wartungsrest(self, bereich: str, ausgegeben: list[Kaufaktion],
                          gekappt: list[Kaufaktion]) -> list[Kaufaktion]:
        """Variante (a): ausgewählte Wartungspunkte, die das Limit aus der Einzelausgabe drängt, bleiben in
        Fragen UND Dokumenten KONKRET sichtbar -- als kompakte Zeilen im Text der niedrigstrangigen Wartungsaktion
        derselben Liste, mit ihren Evidenz-IDs. Die Zahl der Einzelaktionen bleibt unverändert; es entstehen keine
        zusätzlichen Rückrufaktionen. Gibt es unter den ausgegebenen Aktionen keine Wartungsaktion, übernimmt
        `wartungsrest_ohne_traeger` (Basiskatalog, s. `build_kaufaktionen`)."""
        if bereich not in (VERKAEUFERFRAGEN, DOKUMENTE):
            return ausgegeben
        rest = [a for a in gekappt if self._ist_wartung(a)]
        traeger = [n for n, a in enumerate(ausgegeben) if self._ist_wartung(a)]
        if not rest or not traeger:
            return ausgegeben
        zeilen, evidenz = self._rest_zeilen(bereich, rest)
        n = traeger[-1]
        host = ausgegeben[n]
        neu = host.model_copy(update={
            "aktion": host.aktion + " " + _wartungsrest_text(bereich, zeilen),
            "evidence_ids": list(host.evidence_ids) + [e for e in evidenz if e not in host.evidence_ids]})
        ausgegeben = list(ausgegeben)
        ausgegeben[n] = neu
        return ausgegeben

    def wartungsrest_ohne_traeger(self, bereich: str) -> list[str]:
        """Konkrete Zeilen der ausgewählten Wartungspunkte, die das Limit verdrängt hat UND für die unter den
        ausgegebenen Einzelaktionen KEINE Wartungsaktion als Träger existiert (alle Plätze belegen höher
        gerankte Rückrufe/Schwachstellen/...). Leer, wenn nichts verloren ginge oder ein Träger vorhanden ist."""
        if bereich not in (VERKAEUFERFRAGEN, DOKUMENTE):
            return []
        sortiert = self._sortiert(bereich)
        if any(self._ist_wartung(a) for a in sortiert[:MAX_SPEZIFISCH_PRO_BEREICH]):
            return []
        rest = [a for a in sortiert[MAX_SPEZIFISCH_PRO_BEREICH:] if self._ist_wartung(a)]
        return self._rest_zeilen(bereich, rest)[0] if rest else []

    def verdraengte_problemfragen(self, bereich: str) -> list[Kaufaktion]:
        """SW-N19-A: Verkäuferfragen zu Schwachstelle, Web-Schwachstelle oder Motorproblem, die das Limit aus den
        Einzelaktionen drängt. Wartungen haben ihren Sammelpunkt, Rückrufe und Inserat-Punkte rangieren darüber bzw. haben
        den Basiskatalog; diese Fragen gingen bisher ersatzlos verloren, obwohl ihre Besichtigung (ohne Wartungskonkurrenz)
        erschien. Die Aktion bleibt UNVERÄNDERT (Fragetext, Wortlaut mit Vorbehalten, evidence_ids, Kategorie, Rang); nur
        ihr Typ wechselt auf Basis, weil sie nicht zu den sechs Einzelaktionen zählt. Mehrere Bauteile unter einem Schlüssel
        gehen wie in `liste()` mit ("Gilt auch für ...")."""
        if bereich not in (VERKAEUFERFRAGEN, DOKUMENTE):
            return []
        out: list[Kaufaktion] = []
        for a in self.gekappt(bereich):
            # KCR-08 (Live-Runde 13.12., Duster): auch Rückrufe und ausdrückliche Bauteilangaben des Inserats
            # (Zahnriemen-Nachweis fehlt) gingen bei voller Liste ersatzlos verloren -- in Fragen UND Unterlagen.
            # Problemfragen bleiben wie bisher auf die Verkäuferfragen beschränkt.
            erhalten = (a.kategorie in _RUECKRUF_KATEGORIEN or a.id.split("-", 1)[1].startswith("bauteil-inserat-")
                        or (bereich == VERKAEUFERFRAGEN and a.kategorie in _PROBLEM_KATEGORIEN))
            if not erhalten:
                continue
            text = a.aktion + self._gilt_auch(bereich, a.id.split("-", 1)[1])
            out.append(a.model_copy(update={"typ": TYP_BASIS, "aktion": text,
                                            "evidence_ids": list(a.evidence_ids)}))
        return out

    def gekappt(self, bereich: str) -> list[Kaufaktion]:
        """Fahrzeugspezifische Aktionen, die `MAX_SPEZIFISCH_PRO_BEREICH` aus der
        Ausgabe drängt (höchster Rang zuerst)."""
        return self._sortiert(bereich)[MAX_SPEZIFISCH_PRO_BEREICH:]

    def schluessel(self, bereich: str) -> set[str]:
        """Themen-/Bauteilschlüssel, die in diesem Bereich fahrzeugspezifisch belegt
        sind — Grundlage für die Basis-Dedup (§18).

        Bewusst die Schlüssel der AUSGEGEBENEN Aktionen, nicht aller gesammelten:
        ein Punkt, der durch `MAX_SPEZIFISCH_PRO_BEREICH` herausfällt, darf den
        allgemeinen Basis-Punkt nicht mitreißen — sonst verschwände die Prüfung
        vollständig aus der Checkliste.
        """
        return {a.id.split("-", 1)[1] for a in self.liste(bereich)}


_ID_PREFIX = {
    BESICHTIGUNG: "besichtigung",
    PROBEFAHRT: "probefahrt",
    VERKAEUFERFRAGEN: "frage",
    DOKUMENTE: "dokument",
}


# ── Öffentliche API ──────────────────────────────────────────────────────────

def _fahrzeug_kurzbezeichnung(req, baureihe: dict | None) -> str | None:
    """Kopfzeile für den Ausdruck, z.B. "BMW 3er G20 (2020)".

    Bevorzugt die erkannte Baureihe (sauber normalisiert), sonst die Angaben aus dem
    Inserat. Ist beides leer, bleibt das Feld None statt einer Platzhalterzeile.
    """
    if baureihe:
        teile = [baureihe.get("marke"), baureihe.get("modell"), baureihe.get("generation")]
    else:
        teile = [getattr(req, "marke", None), getattr(req, "modell", None)]
    name = " ".join(str(t).strip() for t in teile if t and str(t).strip())
    baujahr = getattr(req, "baujahr", None)
    if name and baujahr:
        return f"{name} ({baujahr})"
    return name or None


# ── Getriebeabhängige Basistexte (RC1) ───────────────────────────────────────
#
# Der Basis-Katalog ist fahrzeugneutral und mischte deshalb Handschaltung und
# Automatik in einem Satz ("bei Handschaltung auf den Greifpunkt der Kupplung
# achten, bei Automatik …") — bis hin zu "Die Kupplung darf nicht durchrutschen"
# bei einem Automatik-BMW. Ist das Getriebe bekannt, wird genau die passende
# Formulierung verwendet; ist es unbekannt, bleibt der neutrale Katalogtext.
#
# Die ERKENNUNG der Getriebeart liegt jetzt in app/getriebe.py — dort gewinnt die
# strukturierte Nutzerangabe vor dem Freitext. Bis dahin war sie geraten: ohne
# Getriebewort im Inserat blieb sie unbekannt, und die Texte unten wurden nie
# eingesetzt. Namen und Werte bleiben unverändert, damit bestehende Aufrufer und
# Tests (`from app.kaufaktionen import AUTOMATIK, getriebe_art`) weiterlaufen.
_BASIS_GETRIEBE: dict[tuple[str, str], dict[str, str]] = {
    ("probefahrt", "anfahren"): {
        AUTOMATIK: "Mehrmals aus dem Stand anfahren: Das Automatikgetriebe soll ohne "
                   "Verzögerung und ohne Ruck anfahren.",
        MANUELL: "Mehrmals aus dem Stand anfahren und auf Rupfen sowie den Greifpunkt der "
                 "Kupplung achten.",
    },
    ("probefahrt", "rueckwaerts"): {
        AUTOMATIK: "Fahrstufe R mehrfach einlegen: ohne spürbaren Schlag, das Fahrzeug soll "
                   "sauber rückwärts anfahren.",
        MANUELL: "Der Rückwärtsgang soll ohne Kratzen einrasten.",
    },
    ("probefahrt", "schalten"): {
        AUTOMATIK: "Fahrverhalten und Schaltvorgänge bei einer normalen, sicheren Probefahrt beurteilen: "
                   "Gangwechsel sollen weich und ohne Verzögerung kommen, auch beim Zurückschalten.",
        MANUELL: "Jeden Gang inklusive der oberen Gänge einlegen: ohne Kratzen, Hakeln "
                 "oder Herausspringen.",
    },
    ("probefahrt", "last"): {
        AUTOMATIK: "Wenn möglich eine Steigung hochfahren: Die Drehzahl darf nicht ohne "
                   "entsprechenden Vortrieb hochlaufen (Hinweis auf ein durchrutschendes "
                   "Getriebe).",
        MANUELL: "Wenn möglich eine Steigung hochfahren: Die Kupplung darf nicht "
                 "durchrutschen und die Drehzahl nicht ohne entsprechenden Vortrieb "
                 "hochlaufen.",
    },
    ("probefahrt", "nach_geruch"): {
        AUTOMATIK: "Am Motorraum und an den Rädern auf Geruch nach verbranntem Öl oder "
                   "heißgelaufenen Bremsen achten.",
    },
}


def getriebe_art(req, motor_match: dict | None) -> str | None:
    """automatik | manuell | None.

    Rangfolge jetzt: strukturierte Nutzerangabe > eindeutiger Freitext >
    eindeutige DB-Optionen (app/getriebe.py). Die beiden hinteren Stufen sind
    unverändert; die erste ist neu.
    """
    return _getriebe_aus_request(req, motor_match)


# ── Verkäuferabhängige Basistexte ────────────────────────────────────────────
#
# Dieselbe Bauart wie `_BASIS_GETRIEBE`: die Verkäuferart ERSETZT den Text eines
# bereits vorhandenen Basis-Punktes, sie fügt KEINEN neuen hinzu. Der Prüfplan
# wird dadurch genauer, nicht länger (§20 des Auftrags).
#
# Streng auf Unterlagen und Fragen begrenzt. KEINE Rechtsaussagen (Gewährleistung,
# Sachmängelhaftung, Garantie, Widerruf): dafür hat ENFAL keine geprüfte
# fachliche Grundlage, siehe app/verkaeuferart.py. Und keine Pauschalwertung:
# beide Zweige sagen dasselbe, nämlich "Angaben mit Unterlagen abgleichen".
#
# LIVE-RUN-BEFUND: die erste Fassung setzte Halter, Eigentümer und Verkäufer
# gleich ("bei Vermittlung ist der eingetragene Halter der Verkäufer", "steht der
# Verkäufer weiterhin in Teil II"). Das sind vier verschiedene Rollen, und welche
# davon zusammenfallen, steht in keinem Dokument, das ENFAL kennt. Beide
# Händler-Texte fragen jetzt danach, statt es zu behaupten.
_BASIS_VERKAEUFER: dict[tuple[str, str], dict[str, str]] = {
    ("dokumente", "ausweis"): {
        VK_PRIVAT: "Weicht der Name im Ausweis vom letzten Halter in Teil II ab, nach der "
                   "Verkaufsberechtigung fragen und sich eine schriftliche Vollmacht zeigen "
                   "lassen.",
        VK_HAENDLER: "Firmenname und Anschrift auf Kaufvertrag und Rechnung mit dem Betrieb "
                     "vor Ort abgleichen. Getrennt davon klären, wer als Vertragspartner "
                     "unterschreibt, wer in Teil II als Halter steht und wer laut den "
                     "vorgelegten Unterlagen Eigentümer ist. Diese Rollen müssen nicht "
                     "dieselbe Person sein.",
    },
    ("dokumente", "kaufvertrag"): {
        VK_PRIVAT: "Auch beim Privatkauf einen schriftlichen Vertrag verwenden: "
                   "Zusicherungen zu Unfallfreiheit, Laufleistung und bekannten Mängeln "
                   "müssen darin stehen, mündliche Aussagen sind später nicht belegbar.",
        VK_HAENDLER: "Kaufvertrag und Rechnung vor der Unterschrift zusammen lesen: "
                     "Zusagen aus dem Verkaufsgespräch zu Aufbereitung, Reparaturen und "
                     "mitgeliefertem Zubehör müssen schriftlich darin auftauchen. Im Vertrag "
                     "muss erkennbar sein, wer der Vertragspartner ist.",
    },
    ("verkaeuferfragen", "eigentuemer"): {
        VK_PRIVAT: "Klärt die Verkaufsberechtigung: bei Verkauf im Auftrag Vollmacht und "
                   "Ausweis zeigen lassen.",
        VK_HAENDLER: "Verkauft der Betrieb im eigenen Namen oder im Auftrag eines Dritten? "
                     "Danach klären, wer der Vertragspartner ist und wer laut Papieren "
                     "Halter ist. Wird im Auftrag verkauft, eine nachvollziehbare Vollmacht "
                     "oder Verkaufsberechtigung vorlegen lassen.",
    },
    ("verkaeuferfragen", "reparaturen"): {
        VK_HAENDLER: "Nach Bauteil, Werkstatt und Kilometerstand fragen und die Rechnungen "
                     "zeigen lassen, auch die der eigenen Aufbereitung vor dem Verkauf.",
    },
}


def _inserat_basistexte(req, hu=None) -> dict[tuple[str, str], tuple[str | None, str]]:
    """Basis-Punkte, die eine KONKRETE Inseratsangabe schärfen kann.

    Dieselbe Bauart wie `_BASIS_GETRIEBE` und `_BASIS_VERKAEUFER`, nur hängt der
    Text hier an einem Wert statt an einer Kategorie — deshalb wird die Tabelle
    pro Check gebaut.

    LIVE-RUN-BEFUND (Vorbesitzer): die Angabe "2 Vorbesitzer" erzeugte zwar eine
    eigene Dokumentenaktion, kam beim echten Fahrzeug aber trotzdem nicht im
    Bericht an. Gemessen: der Bereich DOKUMENTE ist auf
    MAX_SPEZIFISCH_PRO_BEREICH (6) begrenzt, und drei Rückrufe (Rang 900),
    HU-Bericht (560), Wartungsangabe und Servicehistorie füllen ihn vollständig.
    Die Vorbesitzer-Aktion (Rang 340) fiel als letzte heraus — bei JEDEM
    Fahrzeug mit drei Rückrufen, also ausgerechnet bei den kritischen.

    Der Basis-Katalog kennt diese Obergrenze nicht. Die Angabe schärft deshalb
    den Punkt, an dem sie ohnehin geprüft wird (Zulassungsbescheinigung Teil II
    nennt die Zahl der Vorhalter), statt um einen Listenplatz zu konkurrieren.
    Das ist zugleich ein Punkt WENIGER statt einem mehr.

    Bewusst ohne Wertung: ob zwei Vorbesitzer viel oder wenig sind, kann ENFAL
    nicht belegen. Geprüft wird nur die Konsistenz.

    ROOT-CAUSE-CLOSING (BMW M4 F82): dieselbe Falle hat danach die Wartungsangabe
    getroffen. Die geschärfte Frage "Was umfasste die Wartung bei rund 64.000 km?"
    fiel mit Rang 340 aus dem Limit, und der Katalog fragte wieder "Wann war die
    letzte Wartung?". Die Regel gilt deshalb jetzt für JEDEN bekannten Fakt (Wartung,
    HU, Unfall, Vorbesitzer, Servicehistorie) und liegt zentral in
    app/bekannte_fakten.py: Titel und Text des Katalogpunkts werden geschärft,
    unabhängig davon, ob eine spezifische Aktion das Limit überlebt.
    """
    return bekannte_fakten_basistexte(bekannte_fakten_aus_request(req, hu))


# Spezifische Verkäuferfragen zu fehlenden Inserat-Angaben, die als Basisfrage bestehen
# bleiben, wenn der Deckel sie verdrängt -> (Schlüssel, Anker-Katalogeintrag davor).
_GEKAPPT_ALS_BASIS = {"scheckheft": "wartung", "vorbesitzer": "finanzierung"}


def _katalog_mit_gekappten_fragen(katalog, gekappt: list[Kaufaktion]):
    ergebnis = list(katalog)
    for a in gekappt:
        schluessel = a.id.split("-", 1)[1]
        anker = _GEKAPPT_ALS_BASIS.get(schluessel)
        if anker is None or any(e[0] == schluessel for e in ergebnis):
            continue
        eintrag = (schluessel, a.gruppe, a.titel, a.aktion, None, (schluessel,))
        pos = next((i + 1 for i, e in enumerate(ergebnis) if e[0] == anker), len(ergebnis))
        ergebnis.insert(pos, eintrag)
    return tuple(ergebnis)


# Wartungsrest ohne Einzelaktion als Träger: Anker-Katalogeintrag, hinter dem der Sammelpunkt steht.
_WARTUNGSREST_ANKER = {VERKAEUFERFRAGEN: "wartung", DOKUMENTE: "wartungsrechnungen"}


_MARKTVORBEHALT_ZEILE = "Marktvorbehalt der Quelle, Geltung in Deutschland nicht bestätigt"
_RE_BAUTEIL_ZEILE = re.compile(r"„([^“]+)“")


def _wartungsrest_text(bereich: str, zeilen: list[str]) -> str:
    """Sammelpunkt der Wartungsarbeiten: Einleitung, dann EINE Zeile je Arbeit ("• „Bauteil“ (Tätigkeit; laut Quelle: ...;
    Vorbehalte)"). Der Inhalt jeder Zeile ist unverändert (Bauteil, Tätigkeit, Intervall, Erst-/Folgeintervall, Bedingungen,
    Anwendbarkeit, Marktvorbehalt); nur die Darstellung trennt die Arbeiten sichtbar. Ein Marktvorbehalt, der in MEHREREN
    Zeilen wörtlich gleich steht, wird einmal in einer Schlusszeile mit den NAMEN der betroffenen Arbeiten genannt (die
    Geltung bleibt je Arbeit eindeutig); bei nur einer betroffenen Arbeit bleibt er in deren Zeile."""
    betroffen = [z for z in zeilen if "; " + _MARKTVORBEHALT_ZEILE in z]
    zeilen_aus = list(zeilen)
    schluss = ""
    if len(betroffen) >= 2:
        namen = []
        for z in betroffen:
            m = _RE_BAUTEIL_ZEILE.search(z)
            namen.append(f"„{m.group(1)}“" if m else None)
        if all(namen):
            zeilen_aus = [z.replace("; " + _MARKTVORBEHALT_ZEILE, "") if z in betroffen else z for z in zeilen]
            schluss = f"\n{_MARKTVORBEHALT_ZEILE}: für {', '.join(namen)}."
    return (_Sammler._rest_einleitung(bereich).rstrip() + "\n" + "\n".join("• " + z for z in zeilen_aus) + schluss)


def _katalog_mit_wartungsrest(katalog, bereich: str, zeilen: list[str]):
    """Gleicher vorhandener Weg wie `_katalog_mit_gekappten_fragen`: was das Limit aus den Einzelaktionen drängt
    und keinen Wartungsträger findet, bleibt als EIN Sammelpunkt im Basiskatalog sichtbar. Das Basismodell kennt
    keine Evidence-IDs (`Kaufaktion.typ == "basis"`), deshalb steht jede Zeile mit Bauteil und "laut Quelle" im Text;
    die Evidenz selbst bleibt in den Insights. Das Sechserlimit der Einzelaktionen bleibt unberührt."""
    if not zeilen:
        return katalog
    if bereich == VERKAEUFERFRAGEN:
        eintrag = ("wartungsrest", "Wartung und Technik",
                   "Wurden die folgenden Wartungsarbeiten durchgeführt, und wenn ja, wann und bei welchem Kilometerstand?",
                   _wartungsrest_text(bereich, zeilen), None, ())
    else:
        eintrag = ("wartungsrest", "Prüfungen und Wartung",
                   "Nachweise zu den weiteren ausgewählten Wartungspunkten, falls durchgeführt, zeigen lassen",
                   _wartungsrest_text(bereich, zeilen), None, ())
    ergebnis = list(katalog)
    anker = _WARTUNGSREST_ANKER.get(bereich)
    pos = next((i + 1 for i, e in enumerate(ergebnis) if e[0] == anker), len(ergebnis))
    ergebnis.insert(pos, eintrag)
    return tuple(ergebnis)


def _basis_liste(bereich: str, katalog, belegte_schluessel: set[str],
                 fahrzeug: str | None, getriebe: str | None = None,
                 verkaeufer: str | None = None,
                 inserat: dict[tuple[str, str], tuple[str | None, str]] | None = None,
                 ) -> list[Kaufaktion]:
    """Baut die Basis-Checkliste eines Bereichs aus dem Katalog.

    Dedup über die Ebenen hinweg (§18): Ein Basis-Punkt entfällt, wenn ein
    fahrzeugspezifischer Punkt DESSELBEN Bereichs bereits einen der in `deckt`
    genannten Schlüssel belegt — dann steht die konkretere Formulierung ohnehin
    weiter oben. Ein `deckt`-Eintrag mit Sternchen wirkt als Präfix ("rueckruf-*"
    trifft "rueckruf-009695"). `deckt` ist im Katalog bewusst sparsam gesetzt:
    inhaltlich VERSCHIEDENE Prüfungen sollen nie gegenseitig verschwinden.

    Reihenfolge: exakt die fachliche Katalogreihenfolge (Ablauf vor Ort bzw. während
    der Fahrt), abgebildet über einen absteigenden Rang — deterministisch und ohne
    Umsortierung nach Priorität, denn alle Basis-Punkte sind gleichrangig.
    """
    out: list[Kaufaktion] = []
    for n, (schluessel, gruppe, titel, aktion, hinweis, deckt) in enumerate(katalog):
        if _wird_abgedeckt(deckt, belegte_schluessel):
            continue
        rang = _R_BASIS - n
        if getriebe:
            aktion = _BASIS_GETRIEBE.get((bereich, schluessel), {}).get(getriebe, aktion)
        if verkaeufer:
            aktion = _BASIS_VERKAEUFER.get((bereich, schluessel), {}).get(verkaeufer, aktion)
        # Zuletzt, damit eine konkrete Inseratszahl die allgemeineren
        # Varianten schlaegt: sie ist die spezifischste Information. Ein bekannter
        # Fakt ersetzt auch den TITEL, wenn der Katalogtitel ihn als unbekannt
        # erfragt ("Wann war die letzte Wartung?").
        if inserat and (bereich, schluessel) in inserat:
            neuer_titel, aktion = inserat[(bereich, schluessel)]
            titel = neuer_titel or titel
        out.append(Kaufaktion(
            id=f"{_ID_PREFIX[bereich]}-basis-{schluessel}",
            bereich=bereich, typ=TYP_BASIS, titel=titel, aktion=aktion,
            prioritaet=PRIO_BASIS, rang=rang, evidence_ids=[],
            kategorie="basis", gruppe=gruppe, hinweis=hinweis,
        ))
    return out


def _wird_abgedeckt(deckt: tuple[str, ...], belegte_schluessel: set[str]) -> bool:
    for eintrag in deckt or ():
        if eintrag.endswith("*"):
            praefix = eintrag[:-1]
            if any(k.startswith(praefix) for k in belegte_schluessel):
                return True
        elif eintrag in belegte_schluessel:
            return True
    return False


def build_kaufaktionen(req, baureihe: dict | None, motor_match: dict | None,
                       insights: list[Insight],
                       laufleistungskontext=None, hu=None) -> Kaufaktionen:
    """Baut die vier Prüflisten aus Insights + Inserat-Angaben + Basis-Katalog.

    Bewusst OHNE Marktanalyse-/Preisparameter (§20): dieses Modul kann strukturell
    keine Preisaussage erzeugen. `research_status="completed_no_market"` liefert
    damit exakt dieselben Checklisten wie ein Check mit Marktpreis.

    Es werden KEINE neuen DB-Abfragen ausgeführt — `baureihe`, `motor_match` und
    `insights` sind die bereits aufbereiteten Daten des laufenden Checks.

    `laufleistungskontext` (P2-5, optional) schärft vorhandene Wartungspunkte, für
    die die Laufleistung dieses Fahrzeugs relevant geworden ist. Er erzeugt KEINE
    zusätzlichen Aktionen und keinen neuen Bereich: derselbe Dedup-Schlüssel wie
    `_aus_wartung` sorgt dafür, dass aus einer allgemeinen Wartungsfrage eine
    konkrete wird — und dass es bei EINER Aktion bleibt. Fehlt der Kontext (Alt-
    Aufrufe, Tests), verhält sich die Funktion exakt wie zuvor.
    """
    s = _Sammler()
    baujahr = getattr(req, "baujahr", None)

    # P2-5 ZUERST: der `_Sammler` behält bei gleichem Schlüssel den zuerst
    # eingetragenen TEXT und hebt nur den Rang an. Der laufleistungsbezogene,
    # konkretere Text soll gewinnen — deshalb steht dieser Aufruf vor
    # `_aus_wartung`/`_aus_web_evidence`, die denselben Schlüssel belegen.
    _aus_laufleistung(s, laufleistungskontext, insights)
    _aus_schwachstellen(s, insights, getattr(req, "ausstattung", None))
    _aus_motorproblemen(s, insights, motor_match, baujahr)
    _aus_rueckrufen(s, insights)
    _aus_wartung(s, insights)
    # Technischer Web-Fallback: NACH den DB-Quellen. Der `_Sammler` führt
    # gleichnamige Schlüssel zusammen und behält Text und Rang des zuerst
    # eingetragenen — ein geprüfter DB-Fakt zum Turbolader gewinnt damit
    # automatisch gegen einen Web-Fakt zum selben Bauteil, ohne Sonderfall.
    _aus_web_evidence(s, insights)
    _aus_inserat(s, req, hu)
    _aus_bauteilangaben(s, req)

    fahrzeug = _fahrzeug_kurzbezeichnung(req, baureihe)
    getriebe = getriebe_art(req, motor_match)
    verkaeufer = verkaeuferart_aus_request(req)
    inserat_texte = _inserat_basistexte(req, hu)
    from app.bekannte_fakten import tuning_status
    tuning = tuning_status(req)
    tuning_frage = ()
    if tuning != "absent":
        tuning_frage = (("tuning", "Historie",
            ("Ist oder war das Fahrzeug software- oder hardwareseitig verändert bzw. leistungsgesteigert?"
             if tuning == "unknown" else "Welche Tuningänderungen und Rückrüstungen wurden durchgeführt?"),
            "Art und Umfang der Änderungen sowie Rückrüstungen klären. Rechnungen, Gutachten "
            "und Eintragungen zeigen lassen.", None, ()),)
    # GAS-1: neutrale Gasfragen und Unterlagenanforderung (Gasart, Werks-/Nachrüstung, Nachweise) —
    # ohne Fristen, Intervalle oder Prüfpflichten. Nur bei Gasbezug; dieselbe Gas-Identität wie im Bericht.
    from app.gasantrieb import basis_dokumente as gas_dokumente, basis_fragen as gas_fragen, gas_identitaet
    gas = gas_identitaet(req, motor_match)
    kataloge = {
        BESICHTIGUNG:     BASIS_BESICHTIGUNG,
        PROBEFAHRT:       BASIS_PROBEFAHRT,
        VERKAEUFERFRAGEN: BASIS_VERKAEUFERFRAGEN + tuning_frage + gas_fragen(gas),
        DOKUMENTE:        BASIS_DOKUMENTE + gas_dokumente(gas),
    }
    listen = {}
    # N7-Wartungsauswahl: fehlt eine Inserat-Angabe (Servicehistorie, Vorbesitzer) und
    # verdrängt der Deckel die dazugehörige spezifische Frage, bleibt die Frage als
    # Basisfrage erhalten (wie "Unfall" über den Katalog). Wird die spezifische Frage
    # ausgegeben, entsteht keine zweite.
    kataloge[VERKAEUFERFRAGEN] = _katalog_mit_gekappten_fragen(
        kataloge[VERKAEUFERFRAGEN], s.gekappt(VERKAEUFERFRAGEN))
    for bereich, katalog in kataloge.items():
        rest_ohne_traeger = s.wartungsrest_ohne_traeger(bereich)
        if rest_ohne_traeger:
            log.info("Wartungsrest ohne Einzelaktions-Träger (%s): %d Zeile(n) im Basiskatalog.",
                     bereich, len(rest_ohne_traeger))
            katalog = _katalog_mit_wartungsrest(katalog, bereich, rest_ohne_traeger)
        spezifisch = s.liste(bereich)
        basis = _basis_liste(bereich, katalog, s.schluessel(bereich), fahrzeug,
                             getriebe, verkaeufer, inserat_texte)
        # SW-N19-A: verdrängte Problemfragen stehen VOR dem allgemeinen Katalog (sie sind fahrzeugbezogen), behalten
        # aber Text, Belege und Rang; Limit und Einzelaktionen bleiben unberührt.
        basis = s.verdraengte_problemfragen(bereich) + basis
        listen[bereich] = Pruefliste(
            bereich=bereich,
            export_title=EXPORT_TITEL[bereich],
            fahrzeug=fahrzeug,
            fahrzeugspezifisch=spezifisch,
            basis=basis,
        )
    return Kaufaktionen(
        besichtigung=listen[BESICHTIGUNG],
        probefahrt=listen[PROBEFAHRT],
        verkaeuferfragen=listen[VERKAEUFERFRAGEN],
        dokumente=listen[DOKUMENTE],
    )


# ── 1) Baureihen-Schwachstellen ──────────────────────────────────────────────

def _rang_schwachstelle(schweregrad: str | None, komp: dict | None) -> int:
    s = (schweregrad or "").strip().lower()
    if s in _HOHE_SCHWERE:
        rang = _R_SCHWACH_HOCH
    elif s in ("mittel", "moderat"):
        rang = _R_SCHWACH_MITTEL
    else:
        rang = _R_SCHWACH_GERING
    if komp and komp["sicherheit"]:
        rang += _BONUS_SICHERHEIT
    return rang


# ── Art einer Schwachstelle (RC1) ───────────────────────────────────────────
#
# Das Frage-Template lautete für JEDE Schwachstelle "Wurde am Bauteil „X“
# bereits gearbeitet …?". Bei "Knarzgeräusche Innenraum" ergab das die
# Frage nach dem "Bauteil Knarzgeräusche". Die DB-Spalte heißt zwar `bauteil`,
# enthält aber auch Symptome und Softwarethemen. Die Art wird deshalb aus dem
# Text bestimmt — generisch, ohne Fahrzeug-Sonderfall.
GERAEUSCH, SOFTWARE, BAUTEIL = "geraeusch", "software", "bauteil"

_GERAEUSCH_WORTE = ("geraeusch", "knarz", "klapper", "quietsch", "poltern", "rassel",
                    "brumm", "pfeif", "heul", "klacker", "knack", "dröhn", "droehn")
# Bewusst KEIN "app": das steckt auch in "Heckklappe" oder "Kappe".
_SOFTWARE_WORTE = ("software", "infotainment", "idrive", "mmi", "navi",
                   "konnektiv", "bluetooth", "update")


def schwachstellen_art(bauteil: str | None) -> str:
    n = _norm(bauteil)
    if any(w in n for w in _GERAEUSCH_WORTE):
        return GERAEUSCH
    if any(w in n for w in _SOFTWARE_WORTE):
        return SOFTWARE
    return BAUTEIL


def _ist_bekannt(i: Insight) -> bool:
    """Dieselbe Einstufung wie der Insight-Titel (app/evidence.py): verifiziert und
    nicht als Einzelbericht beschrieben."""
    return (i.titel or "").endswith("bekannte Schwachstelle")


def _gruppe(i: Insight) -> str:
    return "Bekannte Schwachstelle" if _ist_bekannt(i) else "Gemeldeter Hinweis"


def _herkunft_satz(i: Insight) -> str:
    return ("Bekannte Schwachstelle dieser Baureihe" if _ist_bekannt(i)
            else "Für diese Baureihe gemeldeter Punkt")


def verkaeuferfrage(bauteil: str, art: str, umbau: bool = False) -> str:
    if art == GERAEUSCH:
        return (f"Sind Ihnen Auffälligkeiten zum Thema „{bauteil}“ bekannt, und wurde "
                f"deswegen schon etwas nachgebessert oder ersetzt?")
    if art == SOFTWARE:
        return (f"Gab es Störungen im Bereich „{bauteil}“, und ist der aktuelle "
                f"Software-Stand eingespielt?")
    if umbau:
        return f"Wurde am Bauteil „{bauteil}“ bereits gearbeitet, etwas ersetzt oder umgebaut?"
    return f"Wurde am Bauteil „{bauteil}“ bereits gearbeitet oder etwas ersetzt?"


def _nachweis(bauteil: str, umbau: bool) -> tuple[str, str]:
    """(Titel, Text) des Nachweises zu einer Schwachstelle.

    Befund F: eine Schwachstelle oder ein Umbau hat keine "Durchführung" und
    bekommt deshalb nie einen "Wartungsnachweis", sondern den Beleg zu
    Arbeiten, die daran tatsächlich gemacht wurden.
    """
    if umbau:
        return (f"Nachweis zu Arbeiten und Umbauten an „{bauteil}“",
                f"Falls an „{bauteil}“ gearbeitet, etwas ersetzt oder umgebaut wurde: "
                f"Rechnung oder Werkstattbeleg mit Datum, Kilometerstand und Grund vorlegen "
                f"lassen.")
    return (f"Reparaturnachweis {bauteil}",
            f"Falls an „{bauteil}“ gearbeitet oder etwas ersetzt wurde: Rechnung oder "
            f"Werkstattbeleg mit Datum und Kilometerstand vorlegen lassen.")


# ── Optionale Ausstattung (§8) ────────────────────────────────────────────────
#
# BEFUND (Production-Run BMW M4 F82, Test 1A): "EDC/adaptive Dämpfer" erschien
# als konkreter, fahrzeugspezifischer Prüfpunkt, obwohl die Ausstattung nicht
# bestätigt war — EDC ist bei den meisten Baureihen eine AUFPREISPFLICHTIGE
# Option, kein Serienmerkmal. Generische Bauteil-Kategorien (kein Modell-
# Hardcoding): EDC/adaptive Dämpfer, Panoramadach, Head-up-Display, Matrix-/
# Laserlicht, Luftfederung, Allrad-/Hinterachslenkung, Massagesitze sowie die
# bekannten Premium-Soundsystem-Marken. Ohne Bestätigung in `req.ausstattung`
# wird der Prüftext mit "falls vorhanden" versehen statt als sichere Aussage
# über DIESES Fahrzeug behandelt.
_OPTIONALE_AUSSTATTUNG_MUSTER: tuple[str, ...] = (
    "edc", "adaptive daempfer", "adaptives fahrwerk", "adaptivdaempfer",
    "panoramadach", "panorama-schiebedach", "glasschiebedach",
    "head-up", "headup", "matrix-led", "matrixlicht", "laserlicht",
    "luftfederung", "hinterachslenkung", "allradlenkung", "aktivlenkung",
    "massagesitz", "massagefunktion", "sitzbelueftung", "sitzklimatisierung",
    "burmester", "bang & olufsen", "bang und olufsen", "harman kardon",
    "bowers & wilkins", "bowers and wilkins", "meridian",
    "elektrische anhaengerkupplung", "schwenkbare anhaengerkupplung",
    "standheizung",
)


def _ist_optionale_ausstattung(bauteil: str | None) -> bool:
    """Ob ein Bauteil zu einer OPTIONALEN Ausstattung gehört — aus dem zentralen
    Präsenzmodell (app/ausstattung_praesenz.py), nicht aus einer eigenen Liste."""
    from app.ausstattung_praesenz import abhaengigkeit
    a, _ = abhaengigkeit(bauteil)
    return a is not None and a.art == "ausstattung"


def _bedingt(i: Insight) -> str:
    """Präfix für JEDE aus einem Insight abgeleitete Aktion, wenn die Präsenz
    der Komponente unbekannt ist ("Falls EDC vorhanden: "). Leer sonst."""
    if getattr(i, "presence_state", None) != "unknown":
        return ""
    from app.ausstattung_praesenz import bedingung, abhaengigkeit
    a, bez = abhaengigkeit(getattr(i, "equipment_dependency", None) or getattr(i, "bauteil", None)
                           or i.titel)
    return bedingung(getattr(i, "equipment_dependency", None) or bez, a,
                     wartung=getattr(i, "kategorie", None) in ("wartung", "web_wartung"))


def _ausstattung_bestaetigt(bauteil: str | None, ausstattung: list[str] | None) -> bool:
    """Token-Überlappung zwischen dem Bauteiltext und der bestätigten Ausstattung
    des Inserats — keine neue Heuristik, dieselbe `_norm`-Tokenbasis wie überall
    sonst in diesem Modul."""
    if not ausstattung:
        return False
    bauteil_tokens = set(_norm(bauteil).split())
    if not bauteil_tokens:
        return False
    for eintrag in ausstattung:
        eintrag_tokens = set(_norm(eintrag).split())
        if bauteil_tokens & eintrag_tokens:
            return True
    return False


_FALLS_VORHANDEN_PRAEFIX = "Nur falls diese Ausstattung verbaut ist: "


def _aus_schwachstellen(s: _Sammler, insights: list[Insight],
                        ausstattung: list[str] | None = None) -> None:
    """Bekannte Baureihen-Schwachstelle -> Besichtigung (+ ggf. Probefahrt) + Frage.

    Die Insights sind bereits baujahrgefiltert (P0-2) — eine Schwachstelle, die
    nachweislich nicht für dieses Baujahr gilt, ist hier gar nicht mehr enthalten
    und kann folglich keine Aktion erzeugen (§9).
    """
    for i in insights:
        if i.kategorie != "schwachstelle":
            continue
        bauteil = _bauteil_aus_schwachstelle(i)
        art = schwachstellen_art(bauteil)
        # Ein Geräusch ist kein Bauteil: die Komponententabelle würde "Knarzgeräusche
        # Innenraum" über das Wort "Innenraum" auf die Verschleißprüfung der Sitze
        # abbilden — fachlich eine andere Prüfung.
        komp = None if art == GERAEUSCH else _komponente(bauteil)
        schluessel = _schluessel(komp, bauteil)
        rang = _rang_schwachstelle(i.schweregrad, komp)
        gruppe = _gruppe(i)
        umbau = WARTUNG_MODIFIKATION in risikoarten(i)

        # Besichtigung: der Prüftext der Bauteilklasse. Kennt die Tabelle das
        # Bauteil nicht, entsteht KEINE Besichtigungsaktion (Befund D, siehe
        # `_besichtigung`): Frage und Nachweis entstehen trotzdem.
        if art == GERAEUSCH:
            besichtigung = (f"Auf den gemeldeten Punkt „{bauteil}“ achten: im Stand die "
                            f"betroffenen Verkleidungen und Bedienelemente bewegen, bei der "
                            f"Probefahrt auf schlechter Fahrbahn hinhören.")
        else:
            besichtigung = _besichtigung(komp, bauteil)
        # Cluster C: die Präsenz steht EINMAL am kanonischen Insight
        # (app/evidence.py::wende_praesenz_an). Ist sie unbekannt, wird JEDE
        # abgeleitete Aktion bedingt — Besichtigung, Probefahrt, Verkäuferfrage
        # und Dokument, nicht nur die ersten beiden wie zuvor. Ein bedingter
        # Punkt rangiert UNTER den sicher zutreffenden desselben Bands.
        falls = _bedingt(i)
        if falls:
            rang = _rang_bedingt(rang)
        if besichtigung:
            s.add(BESICHTIGUNG, schluessel, bauteil, falls + besichtigung, rang,
                  evidence_ids=[i.id], kategorie="schwachstelle", schweregrad=i.schweregrad,
                  gruppe=gruppe, bauteil=bauteil)

        # Probefahrt NUR über eines der beiden Tore (§6), klassengebunden.
        symptom = _probefahrt_symptom(komp, i.beschreibung)
        if symptom:
            s.add(PROBEFAHRT, schluessel, bauteil, falls + symptom, rang,
                  evidence_ids=[i.id], kategorie="schwachstelle", schweregrad=i.schweregrad,
              gruppe=gruppe, bauteil=bauteil)

        s.add(VERKAEUFERFRAGEN, schluessel,
              falls + verkaeuferfrage(bauteil, art, umbau),
              f"{_herkunft_satz(i)}: nach durchgeführten Reparaturen oder Updates fragen "
              "und Rechnungen bzw. Werkstattbelege zeigen lassen.",
              rang, evidence_ids=[i.id], kategorie="schwachstelle", schweregrad=i.schweregrad,
              gruppe=gruppe, bauteil=bauteil)

        # Dokumentenebene nur bei wirklich teuren/schweren Punkten — sonst würde die
        # Dokumentenliste mit jeder Kleinigkeit volllaufen.
        if (i.schweregrad or "").strip().lower() in _HOHE_SCHWERE:
            titel_n, text_n = _nachweis(bauteil, umbau)
            titel_n, text_n = falls + titel_n, falls + text_n
            s.add(DOKUMENTE, schluessel, titel_n, text_n,
                  rang, evidence_ids=[i.id], kategorie="schwachstelle", schweregrad=i.schweregrad,
                  gruppe=gruppe, bauteil=bauteil)


# ── 2) Motorprobleme ─────────────────────────────────────────────────────────

def _aus_motorproblemen(s: _Sammler, insights: list[Insight], motor_match: dict | None,
                        baujahr: int | None) -> None:
    """Motorspezifisches Problem -> Besichtigung (+ ggf. Probefahrt) + Frage.

    Motorprobleme entstehen in `build_insights` ausschließlich bei EINDEUTIG
    erkannter Motorvariante — es gibt hier also keine Aktion "falls Motor X".
    """
    for i, satz in _motorproblem_paare(insights, motor_match, baujahr):
        bauteil = (getattr(i, "bauteil", None) or (satz.get("bauteil") or "").strip()
                   or _bauteil_aus_motorproblem(i))
        komp = _komponente(bauteil)
        schluessel = _schluessel(komp, bauteil)
        kosten = _kostenhinweis(satz.get("kosten_ca"))
        rang = _R_MOTORPROBLEM + (_BONUS_SICHERHEIT if komp and komp["sicherheit"] else 0)
        # Root-Cause-Closing (Befund E): "Bekanntes Motorproblem" stand an jedem
        # Motorhinweis, auch an ungeprüften ("vorbeugender Wechsel diskutiert").
        # Die Gruppe und der Herkunftssatz folgen jetzt der Beleglage.
        bekannt = ist_bekannt(i)
        gruppe = "Bekanntes Motorproblem" if bekannt else "Gemeldeter Motorhinweis"
        herkunft = ("Bekanntes Problem dieser Motorisierung" if bekannt
                    else "Für diese Motorisierung gemeldeter Punkt")
        umbau = WARTUNG_MODIFIKATION in risikoarten(i)

        falls = _bedingt(i)
        if falls:
            rang = _rang_bedingt(rang)
        besichtigung = _besichtigung(komp, bauteil)
        if besichtigung:
            s.add(BESICHTIGUNG, schluessel, bauteil, falls + besichtigung, rang,
                  evidence_ids=[i.id], kategorie="motorproblem", kostenhinweis=kosten,
                  gruppe=gruppe, bauteil=bauteil)

        symptom = _probefahrt_symptom(komp, i.beschreibung)
        if symptom:
            s.add(PROBEFAHRT, schluessel, bauteil, falls + symptom, rang,
                  evidence_ids=[i.id], kategorie="motorproblem", kostenhinweis=kosten,
                  gruppe=gruppe, bauteil=bauteil)

        if kosten:
            kosten_satz = (f" Bekannte Reparaturkosten laut Datenlage: {kosten}." if bekannt
                           else f" Hinterlegte Kostenangabe (nicht geprüft): {kosten}.")
            if kosten == "Kostenangabe nicht verifiziert":
                kosten_satz = " Die hinterlegte Kostenangabe ist nicht verifiziert."
        else:
            kosten_satz = ""
        s.add(VERKAEUFERFRAGEN, schluessel,
              falls + verkaeuferfrage(bauteil, BAUTEIL, umbau),
              f"{herkunft}: nach Grund, Datum, Kilometerstand und Rechnung fragen.{kosten_satz}",
              rang, evidence_ids=[i.id], kategorie="motorproblem", kostenhinweis=kosten,
              gruppe=gruppe, bauteil=bauteil)

        titel_n, text_n = _nachweis(bauteil, umbau)
        s.add(DOKUMENTE, schluessel, falls + titel_n, falls + text_n,
              rang, evidence_ids=[i.id], kategorie="motorproblem", kostenhinweis=kosten,
              gruppe=gruppe, bauteil=bauteil)


# ── 3) Rückrufe (§10 — konservativ, nie "dein Auto ist betroffen") ───────────

# Stufen, bei denen Baujahr/Variante zum Fahrzeug passen. Auch hier gilt: das ist
# NICHT "betroffen", sondern "kann betroffen sein — per FIN prüfen".
_RUECKRUF_PASSEND = ("confirmed_by_vin", "variant_match")

# Wortgleich mit `app.evidence.TRUST_VERIFIED`. Hier als Literal, weil
# app/evidence.py dieses Modul selbst nicht importieren darf und ein Import in
# die Gegenrichtung nur wegen einer Zeichenkette keinen neuen Modulzyklus
# rechtfertigt. Der Wert ist Teil des persistierten Datenmodells
# (`fakt_verifikation.status`) und aendert sich nicht.
_TRUST_VERIFIED = "verified"


def rueckruf_geltung_satz(i: Insight) -> str:
    """KCR-01: Geltungsbereich eines nicht per FIN bestaetigten Rueckrufs plus
    die ausdrueckliche Aussage, dass die Betroffenheit dieses Fahrzeugs offen
    ist. Folgt der vorhandenen Applicability; "Baureihe" nur mit
    ENFAL-Katalogeintrag (F6), sonst "dieses Modell"."""
    einheit = "dieser Baureihe" if i.rueckruf_baureihe_bekannt else "dieses Modells"
    if i.applicability == "variant_match":
        return ("Für Fahrzeuge dieser Variante ist eine Rückrufaktion gemeldet. "
                "Ob genau dieses Fahrzeug betroffen ist, ist offen. ")
    if i.applicability == "unclear":
        return (f"Für bestimmte Varianten {einheit} ist eine Rückrufaktion gemeldet; ob sie diese "
                "Variante umfasst, ist ungeklärt. Ob dieses Fahrzeug betroffen ist, ist offen. ")
    return (f"Für Teile {einheit} ist eine Rückrufaktion gemeldet. "
            "Ob dieses Fahrzeug betroffen ist, ist offen. ")


def _aus_rueckrufen(s: _Sammler, insights: list[Insight]) -> None:
    """Rückruf -> FIN-Prüfung + Durchführungsnachweis. KEINE Besichtigungsaktion.

    Ein Rückruf ist vor Ort nicht sichtbar prüfbar — die einzig belastbare Handlung
    ist die FIN-Abfrage beim Hersteller bzw. der Nachweis der Werkstatt. Die
    Formulierung folgt strikt der vorhandenen `applicability`-Stufe; die bestehende
    Recall-Pipeline wird nicht verändert.
    """
    for i in insights:
        if i.kategorie != "rueckruf":
            continue
        kba = _kba_ref(i)
        mangel = _mangel_kurz(i)
        schluessel = f"rueckruf-{_slug(kba) if kba else _slug(mangel)}"
        passend = i.applicability in _RUECKRUF_PASSEND
        # FLOOR-SAFETY-AUDIT (Batch A): der Rang haengt nicht mehr allein an der
        # Applicability. Seit `recall_filter` einen nur baureihenweiten Rueckruf
        # korrekt bei "series_only" belaesst, waeren sonst amtlich verifizierte
        # Sicherheitsrueckrufe fuer genau dieses Modell und Baujahr im Rang
        # gefallen — obwohl die auszufuehrende HANDLUNG identisch ist (FIN
        # pruefen, Durchfuehrungsnachweis verlangen) und die Beleglage amtlich.
        # Der WORTLAUT unterscheidet weiterhin sauber zwischen "fuer diese
        # Variante gemeldet" und "fuer Teile dieser Baureihe gemeldet"; nur die
        # Reihenfolge behandelt beide gleich.
        amtlich_belegt = (getattr(i, "trust", None) or "") == _TRUST_VERIFIED
        rang = _R_RUECKRUF_VARIANTE if (passend or amtlich_belegt) else _R_RUECKRUF_SERIE
        kba_zusatz = f" (KBA-Referenz {kba})" if kba else ""

        from app.fin_hinweis import recall_handlung, recall_status
        status = i.recall_status or recall_status(i.applicability)
        # Cluster C: betrifft der Rückruf eine Komponente mit unbekannter
        # Präsenz (optionale Ausstattung), bleibt auch jede Aktion bedingt.
        falls = _bedingt(i)
        if status["vehicle_affected"] == "confirmed":
            frage = f"Wurde die Rückrufaktion zu „{mangel}“ bereits durchgeführt?"
            frage_aktion = recall_handlung(status)
            dok_titel = f"{falls}Rückrufaktion „{mangel}“: Durchführungsnachweis"
            dok_aktion = recall_handlung(status) + kba_zusatz
        else:
            # KCR-01: ohne FIN-Bestaetigung ist die Betroffenheit DIESES Fahrzeugs
            # offen. Die Frage zielt deshalb zuerst auf die FIN-Pruefung; der
            # Durchfuehrungsnachweis wird nur fuer den Fall bestaetigter
            # Betroffenheit verlangt (HINWEIS_FIN). Der Geltungssatz folgt der
            # vorhandenen Applicability-Stufe statt immer "Teile der Baureihe".
            frage = (f"Wurde anhand der FIN geprüft, ob dieses Fahrzeug von der Rückrufaktion "
                     f"zu „{mangel}“ betroffen ist?")
            frage_aktion = rueckruf_geltung_satz(i) + recall_handlung(status)
            dok_titel = f"{falls}Rückrufaktion „{mangel}“: Betroffenheit über die FIN klären"
            dok_aktion = rueckruf_geltung_satz(i) + recall_handlung(status) + kba_zusatz
        s.add(VERKAEUFERFRAGEN, schluessel, falls + frage, frage_aktion, rang,
              evidence_ids=[i.id], kategorie="rueckruf",
              gruppe="Rückrufaktion")

        s.add(DOKUMENTE, schluessel, dok_titel, dok_aktion,
              rang, evidence_ids=[i.id], kategorie="rueckruf",
              gruppe="Rückrufaktion")


# ── 4) Kritische Wartung (DB, ohne Insight-ID — siehe Modulkopf) ─────────────

# Aus dem Insight-Titel "<Bauteil> — kritischer Wartungspunkt (<Motor>)" das Bauteil
# zurückgewinnen (build_insights baut ihn genau so auf).
_WARTUNG_TITEL = re.compile(r"^(?P<bauteil>.+?)(?:\s+—\s+|:\s+)kritischer Wartungspunkt")


def _bauteil_aus_wartung(i: Insight) -> str:
    """Bauteil eines Wartungs-Insights. `bauteil` bzw. `quellen[0].ref` trägt es
    direkt (von build_insights gesetzt); der Titel ist nur die Rückfallebene."""
    if getattr(i, "bauteil", None):
        return i.bauteil.strip()
    for q in i.quellen:
        if q.typ == "motorvarianten" and q.ref:
            return q.ref.strip()
    m = _WARTUNG_TITEL.match(i.titel)
    return (m.group("bauteil").strip() if m else i.titel.strip()) or "Wartungspunkt"


# Root-Cause-Closing (Befund F): Frage und Nachweis hängen an der ART des
# Wartungseintrags (app/risikothemen.py::wartungsart). Vorher bekam jeder
# Eintrag "Wann wurde X zuletzt gemacht?" und "Beleg über die letzte
# Durchführung von X": bei einer Kurbelnabe oder einem Umbau sinnlos. Nur die
# reguläre Wartung hat eine "Durchführung" und einen "Wartungsnachweis".
# Je Art: (Frage, Nachfrage, Nachweistitel, Nachweistext, Gruppe des Nachweises).
_WARTUNG_VORLAGEN: dict[str, tuple[str, str, str, str, str]] = {
    WARTUNG_REGULAER: (
        "Wann wurde „{b}“ zuletzt gemacht: bei welchem Kilometerstand?",
        "Nach Datum, Kilometerstand und Beleg fragen.",
        "Wartungsnachweis {b}",
        "Rechnung oder Eintrag im Serviceheft zu „{b}“ zeigen lassen, mit Datum und "
        "Kilometerstand der letzten Ausführung.",
        "Prüfungen und Wartung"),
    WARTUNG_VERSCHLEISS: (
        "Wann wurde „{b}“ zuletzt erneuert, und wie ist der aktuelle Zustand?",
        "Nach Datum, Kilometerstand und Rechnung des letzten Tauschs fragen.",
        "Tauschnachweis {b}",
        "Falls „{b}“ bereits erneuert wurde: Rechnung mit Datum und Kilometerstand zeigen "
        "lassen.",
        "Prüfungen und Wartung"),
    WARTUNG_VORBEUGEND: (
        "Wurde „{b}“ bereits vorsorglich erneuert oder instand gesetzt?",
        "Falls ja: nach Datum, Kilometerstand, Umfang und Rechnung fragen.",
        "Nachweis zu Arbeiten an „{b}“",
        "Falls an „{b}“ vorsorglich gearbeitet wurde: Rechnung oder Werkstattbeleg mit "
        "Datum, Kilometerstand und Umfang zeigen lassen.",
        "Reparaturen und Umbauten"),
    WARTUNG_ZUSTAND: (
        "Wurde „{b}“ bereits geprüft oder daran gearbeitet?",
        "Falls ja: nach Datum, Kilometerstand, Befund und Beleg fragen.",
        "Nachweis zu Prüfungen oder Arbeiten an „{b}“",
        "Falls „{b}“ geprüft oder daran gearbeitet wurde: Werkstattbeleg mit Datum, "
        "Kilometerstand und Befund zeigen lassen.",
        "Reparaturen und Umbauten"),
    WARTUNG_MODIFIKATION: (
        "Wurde an „{b}“ etwas umgebaut, nachgerüstet oder verändert?",
        "Falls ja: was, wann, von welcher Werkstatt und aus welchem Grund; bei "
        "eintragungspflichtigen Änderungen die Eintragung zeigen lassen.",
        "Nachweis zu Umbauten an „{b}“",
        "Falls an „{b}“ etwas umgebaut oder nachgerüstet wurde: Rechnung, Teilebeleg und, "
        "falls erforderlich, die Eintragung zeigen lassen.",
        "Reparaturen und Umbauten"),
}


def _aus_wartung(s: _Sammler, insights: list[Insight]) -> None:
    """Kritische Wartungspunkte der erkannten Motorvariante -> Frage + Dokument.

    Evidence-Integrity (behoben): Diese Aktionen lesen jetzt die Insight-Kategorie
    "wartung" statt der Rohdaten und tragen damit eine VALIDE Evidence-ID. Zuvor
    blieb `evidence_ids` hier leer, weil `build_insights` diese DB-Tabelle nicht
    ausgab — genau der offene Punkt aus der ersten P1-3-Fassung.

    Die Applicability kommt weiterhin ausschließlich über die Motorvariante:
    `build_insights` erzeugt diese Insights nur bei EINDEUTIG erkanntem Motor
    (`kritische_wartung` hängt an `variante_id` und hat keine Baujahres-Spalte). Es
    gibt hier also nach wie vor keine eigene Baujahreslogik.

    Bewusst KEINE Besichtigungsaktion: ein Wartungsintervall ist vor Ort nicht
    prüfbar, sondern nur über Nachweise.
    """
    positionen = _insight_positionen(insights)
    for i in insights:
        if i.kategorie != "wartung":
            continue
        bauteil = _bauteil_aus_wartung(i)
        komp = _komponente(bauteil)
        # Der Intervalltext der DB-Zeile ist der strukturierte Träger; derselbe Schlüssel wie in `_aus_laufleistung`
        # (dort `Wartungshinweis.intervall_text`), sonst entstünde neben dem Hinweis ein zweiter Punkt zum Bauteil.
        merkmal = getattr(i, "wartung_intervall", None) or i.beschreibung
        schluessel = f"wartung-{_schluessel_wartungsintervall(komp, bauteil, merkmal)}"
        art = getattr(i, "wartungsart", None) or WARTUNG_REGULAER
        frage, nachfrage, dok_titel, dok_text, dok_gruppe = _WARTUNG_VORLAGEN.get(
            art, _WARTUNG_VORLAGEN[WARTUNG_REGULAER])
        # Befund E: "mit erhöhter Bedeutung" behauptete für jeden, auch ungeprüften
        # Eintrag eine Wichtigkeit. Der Satz folgt jetzt der Beleglage.
        herkunft = ("Hinterlegter Punkt für diese Motorisierung" if ist_bekannt(i)
                    else "Für diese Motorisierung hinterlegter, ungeprüfter Hinweis")
        # Das Intervall gehört nur zur regulären Wartung in die Frage; bei den
        # übrigen Arten steht die Aussage auf der Evidence-Karte.
        satz = f" {i.beschreibung}" if (art == WARTUNG_REGULAER and i.beschreibung) else ""

        falls = _bedingt(i)
        # Sammelzeile für den Fall, dass das Sechserlimit den Punkt aus der Einzelausgabe drängt: Bauteil, belegte
        # Tätigkeit und der Wortlaut des hinterlegten Intervalls samt Prüfstatus (kein Volltext, kein Duplikat).
        kompakt = (_kompakt_wartung(bauteil, getattr(i, "taetigkeit", None), getattr(i, "wartung_intervall", None),
                                    falls, quelle="hinterlegt, ungeprüft" if not ist_bekannt(i) else "hinterlegt")
                   if getattr(i, "wartung_intervall", None) else None)
        s.add(VERKAEUFERFRAGEN, schluessel, falls + frage.format(b=bauteil),
              f"{herkunft}.{satz} {nachfrage}",
              _R_WARTUNG, evidence_ids=[i.id], kategorie="wartung",
              gruppe="Wartung und Technik", bauteil=bauteil, ordnung=positionen.get(i.id), kompakt=kompakt)

        s.add(DOKUMENTE, schluessel, falls + dok_titel.format(b=bauteil),
              falls + dok_text.format(b=bauteil),
              _R_WARTUNG, evidence_ids=[i.id], kategorie="wartung",
              gruppe=dok_gruppe, bauteil=bauteil, ordnung=positionen.get(i.id), kompakt=kompakt)


# ── 4b) Technischer Web-Fallback ─────────────────────────────────────────────

def _web_bauteil(i: Insight) -> str:
    """Bauteil-Label eines Web-Insights aus dem Titel ("Turbolader — Hinweis …")."""
    return titel_bauteil(i.titel).split("(")[0].strip() or "Fahrzeug"


# N13-Fix (ENFAL-Testabsicherung, 2026-11): das aus der Quelle belegte Verb
# für die Durchführungsfrage/den Dokumenttitel einer Wartungsintervall-
# Aktion -- "ersetzen" (Wechsel/Austausch) bzw. "pruefen" (Kontrolle/
# Inspektion), s. `app.technical_research._wartung_aktion()`. Bleibt die
# Tätigkeit aus dem Quelltext unbestimmt (`None`), bleibt der bisherige,
# ehrlich neutrale Wortlaut "gemacht"/"Wartungsnachweis" -- KEIN Rückschluss
# aus dem Bauteilnamen ("Bremsen" ist weder automatisch ein Wechsel noch
# automatisch eine Prüfung).
_TAETIGKEIT_VERB = {"ersetzen": "gewechselt", "pruefen": "geprüft"}
_TAETIGKEIT_DOK_TITEL = {"ersetzen": "Wechselnachweis", "pruefen": "Prüfnachweis"}


def _taetigkeit_verb(taetigkeit: str | None) -> str:
    return _TAETIGKEIT_VERB.get(taetigkeit, "gemacht")


_KOMPAKT_TAETIGKEIT = {"ersetzen": "Wechsel", "pruefen": "Prüfung"}


def _kompakt_wartung(bauteil: str, taetigkeit: str | None, intervall_text: str | None,
                     falls: str = "", technische_bedingung: str | None = None,
                     quelle: str = "laut Quelle") -> str:
    """Eine kompakte, konkrete Zeile für einen gekappten Wartungspunkt: Bauteil, belegte Tätigkeit, Intervall
    (Erst- und Folgeintervall wörtlich, auf die Quellenaussage begrenzt) und Bedingungen. Die Bedingungen bleiben
    GETRENNT benannt: Einbau-Präsenz ("Falls ... verbaut", vor dem Bauteil), technische Anwendbarkeit (ungeklärte
    Bedingung), bedingtes Intervall (Anzeige/Hinweismeldung/Land) und Marktvorbehalt der Quelle. Keine Bewertung,
    keine Fälligkeit, keine bestätigte Anwendbarkeit."""
    from app.laufleistung import _BEDINGT, hat_quellenvorbehalt, quellenaussage, zerlege_regeln
    text = " ".join((intervall_text or "").split())
    kern = " ".join(quellenaussage(text).split())
    # Regime-Paket: mehrere Fundstellen (Grundregel UND bedingte Zusatzregel) bleiben GETRENNT sichtbar -- ein
    # gemeinsamer, gekürzter Satz würde die Bedingung der einen Regel auf die andere übertragen.
    alle_regeln = zerlege_regeln(text)
    regeln = alle_regeln if len(alle_regeln) > 1 else []
    grund = [r.text for r in regeln if not r.bedingt]
    bedingte = [r.text for r in regeln if r.bedingt]
    if regeln and grund:
        kern = grund[0]

    def _kuerze(t: str, n: int = 170) -> str:
        if t.lower().startswith(bauteil.lower()):
            t = t[len(bauteil):].lstrip(" :-–—")          # die Bauteilnennung steht schon vor der Klammer
        return t if len(t) <= n else t[:n - 3].rstrip() + "..."

    kern = _kuerze(kern)
    teile = [_KOMPAKT_TAETIGKEIT.get(taetigkeit, "Tätigkeit nicht belegt")]
    if kern:
        teile.append(f"{quelle}: {kern}")
    if regeln and grund and bedingte:
        teile.append(f"zusätzlich bedingte Regel, Voraussetzung ungeklärt: {_kuerze(bedingte[0], 120)}")
    if technische_bedingung:
        # N12: bei ungeklärter Voraussetzung ZUERST die Anwendbarkeit klären, nicht nach der Durchführung fragen.
        teile.append(f"Anwendbarkeit ungeklärt, zuerst klären: {technische_bedingung}")
    if hat_quellenvorbehalt(text):
        teile.append("Marktvorbehalt der Quelle, Geltung in Deutschland nicht bestätigt")
    # Mit Grundregel ist das Intervall NICHT "bedingt": die Bedingung gehört nur zur Zusatzregel (s. oben).
    bedingt = bool(_BEDINGT.search(kern)) and not (regeln and grund)
    if bedingt:
        teile.append("Intervall bedingt")
    return f"{falls}„{bauteil}“ ({'; '.join(teile)})"


def _insight_positionen(insights: list[Insight] | None) -> dict[str, int]:
    """Insight-ID -> Position in der (Wartungs-)Auswahl; Grundlage der stabilen Reihenfolge (F2)."""
    return {i.id: n for n, i in enumerate(insights or [])}


def _wartungsfrage(bauteil: str, taetigkeit: str | None) -> str:
    """EINE Fragenform für jeden Wartungspunkt, ausgerichtet an der BELEGTEN Tätigkeit:
    "gewechselt", "geprüft" oder neutral, wenn die Tätigkeit offen ist."""
    verb = _TAETIGKEIT_VERB.get(taetigkeit)
    if verb:
        return f"Wurde „{bauteil}“ bereits {verb}, und wenn ja, wann und bei welchem Kilometerstand?"
    return (f"Wurde die Wartung zu „{bauteil}“ bereits durchgeführt, und wenn ja, wann und bei "
            f"welchem Kilometerstand?")


def _taetigkeit_dok_titel(taetigkeit: str | None) -> str:
    return _TAETIGKEIT_DOK_TITEL.get(taetigkeit, "Wartungsnachweis")


# N12-Fix (ENFAL-Testabsicherung, 2026-11): bleibt die technische Anwend-
# barkeit einer Wartungsintervall-Zeile (Kraftstoff-/Elektrifizierungs-
# Bedingung, z.B. "nur Hybrid- und Hybrid Plug-in-Modelle") ungeklärt, wird
# NICHT unbedingt nach einer Durchführung gefragt ("Wurde X gemacht?"), als
# wäre die Zugehörigkeit bereits bestätigt -- die Anwendbarkeit wird ZUERST
# geklärt (Auftrag: "bei ungeklärter Voraussetzung zuerst Anwendbarkeit
# klären"). Ein Warnsatz allein in der Insight-Beschreibung (s.
# app/evidence.py `_web_beschreibung()`) reicht dafür nicht, weil
# Verkäuferfrage/Dokument die tatsächlich gelesenen, handlungsleitenden
# Texte sind.
def _technik_anwendbarkeit_frage(bauteil: str, bedingung: str, verb: str) -> tuple[str, str]:
    frage = (f"Trifft die Bedingung „{bedingung}“ auf dieses Fahrzeug zu? Falls ja: wann "
            f"wurde „{bauteil}“ zuletzt {verb}, bei welchem Kilometerstand?")
    hinweis = (f"Eine Webrecherche nennt für „{bauteil}“ ein Intervall, das laut Quelle nur "
              f"unter dieser Bedingung gilt. Ob sie auf dieses Fahrzeug zutrifft, ist anhand "
              f"der vorliegenden Angaben nicht geklärt: zuerst die technische Anwendbarkeit "
              f"klären (z.B. über Fahrzeugschein oder FIN) -- erst danach sind Datum, "
              f"Kilometerstand und Beleg zur Durchführung aussagekräftig.")
    return frage, hinweis


def _technik_anwendbarkeit_dokument(bauteil: str, bedingung: str) -> tuple[str, str]:
    titel = f"Technische Anwendbarkeit „{bauteil}“ klären"
    text = (f"Ob die Bedingung „{bedingung}“ auf dieses Fahrzeug zutrifft, ist anhand der "
           f"vorliegenden Angaben nicht geklärt (z.B. über Fahrzeugschein oder FIN). Erst "
           f"danach ist ein Beleg zur Durchführung an „{bauteil}“ aussagekräftig.")
    return titel, text


def _aus_web_evidence(s: _Sammler, insights: list[Insight]) -> None:
    """Belegte Web-Fakten -> dieselben vier Bereiche wie DB-Evidence.

    Es gelten EXAKT dieselben P1-3-Regeln wie für DB-Fakten — die Herkunft ändert
    die Sorgfalt nicht:

      * Probefahrt nur über die beiden bestehenden Tore (Bauteil mit fachlich
        beobachtbarem Fahrsymptom ODER ein im Evidence-TEXT ausdrücklich genanntes
        Symptom). Es wird kein Symptom erfunden, nur weil eine Webquelle ein Bauteil
        nennt.
      * Jede Aktion trägt die Evidence-ID des Web-Insights — quellengebunden bis in
        die Checkliste.
      * Dedup über denselben Bauteilschlüssel wie die DB-Fakten. Läuft der
        Web-Fallback neben vorhandenen DB-Daten (Trigger "motor_fehlt"/"konflikt"),
        gewinnt der bereits eingetragene DB-Punkt.
      * Rückrufe erzeugen weiterhin KEINE Besichtigungs- oder Probefahrtaktion —
        vor Ort nicht prüfbar, nur FIN und Nachweis.

    Der Text macht die Herkunft sichtbar ("laut Webrecherche"), damit ein
    ausgedruckter Prüfplan ohne die ENFAL-Oberfläche nicht so wirkt, als käme der
    Punkt aus der ENFAL-Fahrzeugdatenbank.
    """
    positionen = _insight_positionen(insights)
    for i in insights:
        if not i.kategorie.startswith("web_"):
            continue
        art = i.kategorie.removeprefix("web_")
        bauteil = getattr(i, "bauteil", None) or _web_bauteil(i)
        komp = _komponente(bauteil)
        schluessel = _schluessel(komp, bauteil)
        falls = _bedingt(i)

        if art == "rueckruf":
            from app.fin_hinweis import recall_handlung, recall_status
            handlung = recall_handlung(i.recall_status or recall_status(i.applicability))
            # KCR-07 (Live-Runde 13.12., Duster): drei verschiedene Web-Aktionen ergaben drei wortgleiche Fragen
            # ("… von der gemeldeten Rückrufaktion betroffen ist?") -- und zwei Aktionen derselben Prüfklasse fielen
            # unter einem Schlüssel zusammen. Je Web-Rückruf-Insight jetzt EIN eigener Schlüssel; Frage und Unterlage
            # nennen das Bauteil der Aktion. Echte Duplikate sind bereits EIN Insight (app/technical_research.py).
            nr = i.id.rsplit("-", 1)[-1]
            name = (bauteil or "").strip()
            # Zwei Kampagnen zum selben Bauteil bleiben über ihre in der Quelle genannte Kennung unterscheidbar.
            from app.technical_research import _rueckruf_referenz
            ref = _rueckruf_referenz(i.beschreibung or "")
            zu = (f" zu „{name}“" if name else "") + (f" (Kennung laut Quelle: {ref})" if ref else "")
            service = getattr(i, "aktionsart", None) == "serviceaktion"
            if service:
                frage = f"Wurde anhand der FIN geprüft, ob dieses Fahrzeug von der freiwilligen Serviceaktion{zu} betroffen ist?"
                text = ("Eine Webrecherche nennt für dieses Modell eine freiwillige Serviceaktion des Herstellers; laut "
                        "Quelle ist das kein behördlich angeordneter Rückruf. Ob dieses Fahrzeug betroffen ist, ist "
                        "offen. " + handlung)
                dok_titel = f"Status der Serviceaktion{zu} über die FIN prüfen lassen"
            else:
                frage = f"Wurde anhand der FIN geprüft, ob dieses Fahrzeug von der gemeldeten Rückrufaktion{zu} betroffen ist?"
                text = ("Eine Webrecherche nennt für dieses Modell eine Rückrufaktion. "
                        "Ob dieses Fahrzeug betroffen ist, ist offen. " + handlung)
                dok_titel = f"Rückrufstatus{zu} über die FIN prüfen lassen"
            konflikt = getattr(i, "variantenkonflikt", None)
            if konflikt:
                # KCR-07 (Nachauftrag): Widerspruch nur zur Angabe -> zuerst die verbaute Variante klären.
                zusatz = (f" Laut Quelle gilt die Aktion nur für bestimmte Varianten; das widerspricht der Angabe "
                          f"({konflikt}), die am Fahrzeug nicht belegt ist. Zuerst die verbaute Variante klären "
                          "(Fahrzeugschein, FIN).")
                text += zusatz
                handlung += zusatz
            # KCR-07 (Nachauftrag): eine freiwillige Serviceaktion ist kein Sicherheitsrückruf -- eigener, niedrigerer
            # Rang und eigene Kategorie (sie wird nicht als "Rückrufstatus per FIN klären" zum wichtigsten Punkt).
            rang_w, kat_w = ((_R_WEB_SERVICEAKTION, "web_serviceaktion") if service
                             else (_R_WEB_RUECKRUF, "web_rueckruf"))
            s.add(VERKAEUFERFRAGEN, f"rueckruf-web-{schluessel}-{nr}", falls + frage, text,
                  rang_w, evidence_ids=[i.id], kategorie=kat_w,
                  gruppe="Serviceaktion" if service else "Rückrufaktion")
            s.add(DOKUMENTE, f"rueckruf-web-{schluessel}-{nr}", falls + dok_titel, handlung,
                  rang_w, evidence_ids=[i.id], kategorie=kat_w,
                  gruppe="Prüfungen und Wartung")
            continue

        if art == "wartung":
            # N11-Fix: bauteilgenauer Schlüssel statt der geteilten, groben
            # Prüfklasse (s. `_schluessel_wartungsintervall()`) -- muss exakt
            # dem Schlüssel entsprechen, den `_aus_laufleistung()` für
            # denselben "web_wartung"-Insight bildet, sonst entstünde ein
            # zweiter, fast gleichlautender Punkt statt eines geschärften.
            wartung_schluessel = _schluessel_wartungsintervall(komp, bauteil, i.beschreibung)
            bedingung = getattr(i, "technische_bedingung", None)
            if getattr(i, "technische_bedingung_status", None) == "unresolved" and bedingung:
                # N12-Fix: ungeklärte technische Anwendbarkeit zuerst klären,
                # statt unbedingt nach einer Durchführung zu fragen.
                frage, hinweis = _technik_anwendbarkeit_frage(
                    bauteil, bedingung, _taetigkeit_verb(getattr(i, "taetigkeit", None)))
                dok_titel, dok_text = _technik_anwendbarkeit_dokument(bauteil, bedingung)
                kompakt = _kompakt_wartung(bauteil, getattr(i, "taetigkeit", None), i.beschreibung, falls,
                                           technische_bedingung=bedingung)
                s.add(VERKAEUFERFRAGEN, f"wartung-web-{wartung_schluessel}", falls + frage, hinweis,
                      _R_WEB_WARTUNG, evidence_ids=[i.id], kategorie="web_wartung",
                      gruppe="Wartung und Technik", bauteil=bauteil,
                      ordnung=positionen.get(i.id), kompakt=kompakt)
                s.add(DOKUMENTE, f"wartung-web-{wartung_schluessel}", falls + dok_titel, dok_text,
                      _R_WEB_WARTUNG, evidence_ids=[i.id], kategorie="web_wartung",
                      gruppe="Prüfungen und Wartung", bauteil=bauteil,
                      ordnung=positionen.get(i.id), kompakt=kompakt)
                continue
            # N13-Fix: belegtes Verb statt des tätigkeitsneutralen "gemacht",
            # wenn die Quelle Kontrolle/Inspektion oder Wechsel/Austausch
            # tatsächlich belegt (s. `_taetigkeit_verb()`) -- sonst bleibt
            # der bisherige, ehrliche Default erhalten.
            verb = _taetigkeit_verb(getattr(i, "taetigkeit", None))
            dok_titel = _taetigkeit_dok_titel(getattr(i, "taetigkeit", None))
            kompakt = _kompakt_wartung(bauteil, getattr(i, "taetigkeit", None), i.beschreibung, falls)
            s.add(VERKAEUFERFRAGEN, f"wartung-web-{wartung_schluessel}",
                  f"{falls}{_wartungsfrage(bauteil, getattr(i, 'taetigkeit', None))}",
                  f"Eine Webrecherche nennt für dieses Modell ein Intervall zu „{bauteil}“. "
                  f"Nach Datum, Kilometerstand und Beleg fragen.",
                  _R_WEB_WARTUNG, evidence_ids=[i.id], kategorie="web_wartung",
                  gruppe="Wartung und Technik", bauteil=bauteil,
                  ordnung=positionen.get(i.id), kompakt=kompakt)
            # Web-Wartungsfakten sind geprüfte Intervallangaben
            # (app/technical_research.py), also reguläre Wartung.
            # Herkunft IMMER nennen -- auch wenn die Kilometerschwelle noch nicht erreicht ist und
            # deshalb der laufleistungsbezogene Text (der sie enthält) fehlt.
            s.add(DOKUMENTE, f"wartung-web-{wartung_schluessel}", f"{falls}{dok_titel} {bauteil}",
                  _WARTUNG_VORLAGEN[WARTUNG_REGULAER][3].format(b=bauteil)
                  + " Die Intervallangabe stammt aus der Webrecherche, nicht aus der geprüften "
                    "Fahrzeugdatenbank.",
                  _R_WEB_WARTUNG, evidence_ids=[i.id], kategorie="web_wartung",
                  gruppe="Prüfungen und Wartung", bauteil=bauteil,
                  ordnung=positionen.get(i.id), kompakt=kompakt)
            continue

        # art == "schwachstelle". Ohne bekannte Prüfklasse keine Besichtigung
        # (Befund D, siehe `_besichtigung`).
        #
        # Release-Hardening (Web-Risiko-Applicability): EINE Flagge für ALLE vier
        # Konsumenten dieses Web-Fakts. Vorher prüfte nur die Verkäuferfragen-
        # Formulierung `geltung_fuer_fahrzeug`; Besichtigung und Probefahrt blieben
        # unverändert konfident formuliert UND auf der vollen `_R_WEB_SCHWACH`-
        # Priorität, selbst wenn der Bericht an anderer Stelle (Verkäuferfragen,
        # bzw. das Insight-Titel-Suffix aus app/evidence.py) bereits sagte, die
        # Geltung für dieses Baujahr sei nicht belegt — derselbe Fakt trat damit
        # gleichzeitig als "nicht belegt" und als prominenter, voll gewichteter
        # Prüfpunkt auf. Jetzt lesen alle vier Stellen dasselbe Flag und dieselbe
        # (niedrigere) Priorität.
        unresolved = getattr(i, "geltung_fuer_fahrzeug", None) == "unresolved"
        web_prioritaet = (_R_WEB_SCHWACH_UNRESOLVED if unresolved else _R_WEB_SCHWACH) + (
            _BONUS_SICHERHEIT if komp and komp["sicherheit"] else 0)
        herkunft_suffix = (
            f" (Webquelle, Geltung für dieses Baujahr nicht belegt: nicht aus der "
            f"ENFAL-Fahrzeugdatenbank.)" if unresolved else
            f" (Hinweis stammt aus der Webrecherche, nicht aus der ENFAL-Fahrzeugdatenbank.)")
        besichtigung = _besichtigung(komp, bauteil)
        if besichtigung:
            s.add(BESICHTIGUNG, schluessel, bauteil,
                  f"{falls}{besichtigung}{herkunft_suffix}",
                  web_prioritaet,
                  evidence_ids=[i.id], kategorie="web_schwachstelle",
                  gruppe="Hinweis aus der Webrecherche", bauteil=bauteil)

        symptom = _probefahrt_symptom(komp, i.beschreibung)
        if symptom:
            symptom = falls + symptom
            # Auch hier die Herkunft im TEXT, nicht nur in der Gruppe: die vier
            # Prueflisten werden einzeln ausgedruckt (§13 P1-3) und stehen dann ohne
            # jede Oberflaeche da. Ein Punkt ohne Herkunftshinweis waere auf Papier
            # nicht mehr von einem geprueften DB-Punkt zu unterscheiden.
            s.add(PROBEFAHRT, schluessel, bauteil,
                  f"{symptom}{herkunft_suffix}",
                  web_prioritaet,
                  evidence_ids=[i.id], kategorie="web_schwachstelle",
                  gruppe="Hinweis aus der Webrecherche", bauteil=bauteil)

        # Cluster I (Web-Scope): ist der Geltungsbereich laut Quelle für dieses
        # Baujahr nicht belegt, heißt es nicht "bekannter Schwachpunkt dieses
        # Modells", sondern ausdrücklich unaufgelöst.
        if getattr(i, "beleglage", None) == "begrenzter_bericht":
            # Begrenzter Bericht einer Fachquelle: keine Häufigkeit, kein "bekannter Schwachpunkt", kein "Problem".
            web_satz = (f"Eine Fachquelle berichtet von einzelnen Fällen zu „{bauteil}“ (keine belegte Häufigkeit); "
                        "ob dieses Fahrzeug dazu gehört, ist nicht belegt. Nach durchgeführten Reparaturen fragen "
                        "und Belege zeigen lassen.")
        elif unresolved:
            web_satz = (f"Webquellen nennen „{bauteil}“ als Problem"
                        + (f" ({i.geltungsbereich})" if i.geltungsbereich else "")
                        + "; ob dieses Fahrzeug dazu gehört, ist nicht belegt. Nach "
                          "durchgeführten Reparaturen fragen und Belege zeigen lassen.")
        else:
            web_satz = (f"Eine Webrecherche nennt „{bauteil}“ als bekannten Schwachpunkt dieses "
                        f"Modells: nach durchgeführten Reparaturen fragen und Rechnungen bzw. "
                        f"Werkstattbelege zeigen lassen.")
        s.add(VERKAEUFERFRAGEN, schluessel,
              f"{falls}Wurde am Bauteil „{bauteil}“ bereits gearbeitet oder etwas ersetzt?",
              web_satz,
              web_prioritaet, evidence_ids=[i.id], kategorie="web_schwachstelle",
              gruppe="Hinweis aus der Webrecherche", bauteil=bauteil)


# ── 4c) Laufleistungsbezogene Wartungspunkte (P2-5) ──────────────────────────

# Der Schlüssel MUSS exakt dem entsprechen, den `_aus_wartung` bzw.
# `_aus_web_evidence` für dasselbe Bauteil bilden — sonst entstünde ein zweiter,
# fast gleichlautender Punkt statt eines geschärften.
_LAUF_SCHLUESSEL_PRAEFIX = {"db_wartung": "wartung-", "web_wartung": "wartung-web-"}


def _regel_intervall_text(info):
    """N22: Intervall einer Fundstelle (wiederkehrend als "alle ..."); Import lokal wie die übrigen Laufleistungs-
    Helfer dieses Moduls."""
    from app.laufleistung import regel_intervall_text
    return regel_intervall_text(info)


def _wartung_bezug(w) -> str:
    """Intervall laut Quelle (Erst-/Folgeintervall) aus der Kurzform, ohne Tätigkeitspräfix und ohne Statussätze."""
    kopf = (getattr(w, "intervall_kurz", None) or "").rstrip(".")
    return kopf.split(": ", 1)[1] if ": " in kopf else kopf


def _wartung_vorbehalte(w) -> list[str]:
    """Entscheidungsrelevante Grenzen KNAPP und eigenständig verständlich (kein Quellenzitat): Marktbezug, ungeklärte
    Voraussetzung einer zusätzlichen oder der einzigen Regel (mit deren Intervall), Nicht-Übertragung auf eine reine
    Zeitregel. Der vollständige Wortlaut bleibt auf der Karte (Details) und im Berichtsabschnitt zur Evidenz."""
    out: list[str] = []
    if any(g.startswith("Marktvorbehalt") for g in (getattr(w, "grenzen", None) or [])):
        out.append("Marktbezug: Geltung in Deutschland nicht bestätigt")
    if any(g.startswith("Angabe gilt laut Quelle für normale Einsatzbedingungen") for g in (getattr(w, "grenzen", None) or [])):
        out.append("Angabe gilt laut Quelle für normale Einsatzbedingungen")
    if getattr(w, "technische_bedingung_status", None) == "unresolved" and getattr(w, "technische_bedingung", None):
        out.append(f"Anwendbarkeit ungeklärt: {w.technische_bedingung}")
    # DB-Regeln: ungeprüfter Status, alternative Kilometerangaben ohne belegte Auswahl, Einordnung des Wortlauts
    # (Herstellerangabe/Lifetime gegen bloße Empfehlung). Schlüssel sind die Präfixe aus `app.laufleistung`.
    for g in getattr(w, "grenzen", None) or []:
        if g.startswith("Ungeprüfte Datenbankangabe"):
            out.append("ungeprüfte Orientierung aus der Fahrzeugdatenbank, nicht als Herstellervorgabe belegt")
        elif g.startswith("Mehrere alternative Kilometerangaben"):
            out.append("mehrere alternative Kilometerangaben ohne belegte Auswahl, deshalb nicht bewertet")
        elif g.startswith("Hinterlegter Wortlaut mit Einordnung"):
            out.append(g[0].lower() + g[1:])
    bedingte = [r for r in (getattr(w, "regeln", None) or []) if r.art == "bedingt"]
    hat_grund = any(r.art == "grund" for r in (getattr(w, "regeln", None) or []))
    if bedingte and hat_grund:
        iv = _regel_intervall_text(bedingte[0])     # N22: wiederkehrende Zusatzregel als "alle ..."
        txt = (f"eine zusätzliche Regel der Quelle{f' ({iv})' if iv else ''} gilt nur unter einer Voraussetzung, "
               f"die für dieses Fahrzeug ungeklärt ist")
        if getattr(w, "km_status", None) == "keine_kmregel":
            txt += "; sie wird nicht auf die Zeitregel übertragen"
        out.append(txt)
    elif bedingte:
        out.append("das Intervall gilt laut Quelle nur unter einer Voraussetzung, die für dieses Fahrzeug ungeklärt ist")
    return out


def _wartung_anlass(w) -> str:
    """Warum die Frage jetzt relevant ist: Kilometer- und Zeitstatus mit ihrer eigenen Grundlage (Text der Karte).
    Nur belegte Zustände; ein bedingter, uneindeutiger oder nicht erreichter Status wird hier nicht ausgegeben."""
    teile = [t for t in (
        getattr(w, "km_text", None) if getattr(w, "km_status", None) in ("darueber", "im_bereich", "naehert_sich", "entfernt")
        else None,
        getattr(w, "zeit_text", None) if getattr(w, "zeit_status", None) in ("erreicht", "grenzwertig", "unbekannt")
        else None) if t]
    return f"Anlass: {'; '.join(teile)}." if teile else ""


def wartung_kurzbegruendung(w) -> str | None:
    """N21-T: kurze, verständliche Begründung für die Warum-Karte aus der STRUKTURIERTEN Kurzform des Wartungshinweises
    (gleiche Formatierung wie Frage und Dokument: `intervall_kurz`, `_wartung_vorbehalte`) -- kein Quellenzitat, keine
    Kappung. Ohne Kurzform: None. Die Durchführung ist unbekannt; daraus folgt weder eine Fälligkeit noch ein Versäumnis."""
    kopf = (getattr(w, "intervall_kurz", None) or "").strip()
    if not getattr(w, "kurz", None) or not kopf:
        return None
    teile = [kopf if kopf.endswith(".") else kopf + "."]
    vb = _wartung_vorbehalte(w)
    if vb:
        teile.append("Vorbehalte: " + "; ".join(vb) + ".")
    if getattr(w, "herkunft", None) == "web_wartung":
        teile.append("Die Angabe stammt aus der Webrecherche, nicht aus der geprüften Fahrzeugdatenbank.")
    teile.append("Ob und wann die Arbeit durchgeführt wurde, ist unbekannt; daraus folgt weder eine Fälligkeit noch ein "
                 "Versäumnis. Quellenwortlaut und Regeln stehen darunter.")
    return " ".join(teile)


def ergaenze_wartung_kurzbegruendungen(insights: list[Insight], kontext) -> None:
    """Setzt `Insight.kurzbegruendung` für Wartungs-Insights (`wartung`/`web_wartung`), deren `id` EXAKT der `evidence_id`
    eines Wartungshinweises mit Kurzform entspricht -- nie nach Listenposition oder Textähnlichkeit. Ohne eindeutige
    Zuordnung bleibt das Feld None (kein fremder Text). Ändert weder Status noch Quellen noch Aktionen."""
    hinweise = getattr(kontext, "wartungshinweise", None) or []
    je_id = {w.evidence_id: w for w in hinweise if getattr(w, "evidence_id", None)}
    for i in insights:
        if i.kategorie not in ("wartung", "web_wartung"):
            continue
        w = je_id.get(i.id)
        if w is not None:
            i.kurzbegruendung = wartung_kurzbegruendung(w)


def _ungeprueft(w) -> bool:
    """Ungeprüfte DB-Regel (Grenze aus `app.laufleistung._grenzen_zusatz`): Herkunft ist die Fahrzeugdatenbank, nicht
    eine Quelle, und sie ist nicht als Herstellervorgabe belegt."""
    return any(g.startswith("Ungeprüfte Datenbankangabe") for g in (getattr(w, "grenzen", None) or []))


def _wartung_frage_text(w) -> str:
    """N21: Text unter der Verkäuferfrage. Die Frage selbst (Titel) fragt nach Tätigkeit, Durchführung, Datum und
    Kilometerstand; hier steht nur der Bezug (Intervall laut Quelle, Anlass, knappe Vorbehalte) -- keine Handlungs-
    anweisung, kein Zitat, keine Wiederholung des vollen Hinweises. Ohne Kurzform (ältere Antwort): voller Hinweis."""
    if not getattr(w, "kurz", None):
        return w.hinweis + " Nach Datum, Kilometerstand und Beleg fragen."
    quelle = "Laut ungeprüfter Datenbankangabe" if _ungeprueft(w) else "Laut Quelle"
    teile = [f"{quelle}: {_wartung_bezug(w)}.", _wartung_anlass(w)]
    vb = _wartung_vorbehalte(w)
    if vb:
        teile.append("Vorbehalte: " + "; ".join(vb) + ".")
    return " ".join(t for t in teile if t)


def _wartung_dokument_text(w) -> str:
    """N21: Text der Dokumentenanforderung: benötigter Beleg und Angaben, Intervallbezug, knappe Vorbehalte und die
    Herkunft der Intervallangabe. Keine erneute Wartungserklärung. Ohne Kurzform: bisheriger Text."""
    beleg = "Rechnung oder Eintrag im Serviceheft mit Datum und Kilometerstand zeigen lassen."
    if not getattr(w, "kurz", None):
        return f"{w.hinweis} {beleg}"
    quelle = "Bezug laut ungeprüfter Datenbankangabe" if _ungeprueft(w) else "Bezug laut Quelle"
    teile = [beleg, f"{quelle}: {_wartung_bezug(w)}."]
    vb = _wartung_vorbehalte(w)
    if vb:
        teile.append("Vorbehalte: " + "; ".join(vb) + ".")
    if getattr(w, "herkunft", None) == "web_wartung":
        teile.append("Die Intervallangabe stammt aus der Webrecherche, nicht aus der geprüften Fahrzeugdatenbank.")
    return " ".join(teile)


def _kompakt_aus_hinweis(w, bauteil: str, falls: str = "") -> str | None:
    """Sammelzeile (Bündelung am Limit) aus der STRUKTURIERTEN Kurzform: Bauteil, Tätigkeit, Intervall laut Quelle,
    ungeklärte Zusatzregel/Anwendbarkeit, Marktvorbehalt -- ohne gekappte Quellenzitate. None ohne Kurzform (ältere
    Antwort): dann bleibt die Zeile aus `_kompakt_wartung`."""
    if not getattr(w, "kurz", None):
        return None
    taet = {"ersetzen": "Wechsel", "pruefen": "Prüfung"}.get(getattr(w, "taetigkeit", None), "Tätigkeit nicht belegt")
    teile = [taet, f"{'hinterlegt, ungeprüft' if _ungeprueft(w) else 'laut Quelle'}: {_wartung_bezug(w)}"]
    regeln = getattr(w, "regeln", None) or []
    bedingte = [r for r in regeln if r.art == "bedingt"]
    if bedingte and any(r.art == "grund" for r in regeln):
        iv = _regel_intervall_text(bedingte[0])     # N22: wiederkehrende Zusatzregel als "alle ..."
        teile.append("zusätzlich bedingte Regel, Voraussetzung ungeklärt" + (f": {iv}" if iv else ""))
    if getattr(w, "technische_bedingung_status", None) == "unresolved" and getattr(w, "technische_bedingung", None):
        teile.append(f"Anwendbarkeit ungeklärt, zuerst klären: {w.technische_bedingung}")
    if any(g.startswith("Marktvorbehalt") for g in (getattr(w, "grenzen", None) or [])):
        teile.append("Marktvorbehalt der Quelle, Geltung in Deutschland nicht bestätigt")
    if getattr(w, "km_status", None) == "bedingt":
        teile.append("Intervall bedingt")
    if getattr(w, "km_status", None) == "alternativen":
        teile.append("alternative Kilometerangaben, Auswahl nicht belegt")
    for g in getattr(w, "grenzen", None) or []:
        if g.startswith("Hinterlegter Wortlaut mit Einordnung"):      # Herstellerangabe/Lifetime/Empfehlung bleibt sichtbar
            teile.append(g[0].lower() + g[1:])
    return f"{falls}„{bauteil}“ ({'; '.join(teile)})"


def _aus_laufleistung(s: _Sammler, kontext, insights: list[Insight] | None = None) -> None:
    """Wartungspunkte, die bei DIESER Laufleistung relevant sind -> Frage + Nachweis.

    Der Kontext liefert ausschließlich Hinweise, die aus einer EXISTIERENDEN
    Evidence stammen und einen konkret auswertbaren Kilometerpunkt tragen — ein
    unverified `wartung_oel_km` kommt dort nie an (app/laufleistung.py, Stufe C).
    `evidence_id` ist deshalb immer gesetzt und immer echt.

    Ein Punkt, der noch weit entfernt liegt, erreicht diese Funktion gar nicht
    (Status "entfernt" erzeugt keinen Hinweis) — es entsteht also keine Aktion
    ohne Anlass, und die Basislisten wachsen nicht.

    Wie überall in P1-3 gilt: KEINE Besichtigungs- und KEINE Probefahrtaktion.
    Ob eine Wartung durchgeführt wurde, ist weder im Stand noch während der Fahrt
    feststellbar, sondern ausschließlich über Belege.
    """
    if kontext is None:
        return
    from app.laufleistung import ist_nur_bedingt, schwelle_belegbar_erreicht_alter
    nach_id = {i.id: i for i in insights or []}
    positionen = _insight_positionen(insights)
    for w in getattr(kontext, "wartungshinweise", None) or []:
        # F4: STRUKTURIERTES Bauteil des zugehörigen Web-Insights als Schlüssel (derselbe wie in
        # `_aus_web_evidence`); die Präsenz-Bedingung ("Falls ... verbaut") steht davor in der Ausgabe, nicht im
        # Schlüssel -- sonst entstünde bei unbekanntem Getriebe eine zweite Aktion zum selben Punkt.
        ins = nach_id.get(w.evidence_id)
        bauteil = (getattr(ins, "bauteil", None) or w.bauteil) if ins is not None and \
            ins.kategorie == "web_wartung" else w.bauteil
        falls = _bedingt(ins) if ins is not None and ins.kategorie.startswith("web_") else ""
        komp = _komponente(bauteil)
        # Derselbe Schlüssel wie `_aus_wartung`/`_aus_web_evidence`, sonst
        # entstünde ein zweiter Punkt statt eines geschärften (N11-Fix:
        # bauteilgenau über `_schluessel_wartungsintervall()`, s. dort).
        basis = _schluessel_wartungsintervall(komp, bauteil, w.intervall_text)
        schluessel = f"{_LAUF_SCHLUESSEL_PRAEFIX.get(w.herkunft, 'wartung-')}{basis}"
        # F3: Aktionsrang aus DERSELBEN Schwellenlogik wie die Wartungsauswahl: eine km-seitig "entfernte" Angabe
        # mit belegbar erreichter Zeitschwelle ist ebenso ein einlösbarer Nachweis-Wunsch wie ein erreichter Punkt.
        # Regime-Paket: ein NUR bedingtes Intervall (ungeklärte Voraussetzung, keine Grundregel) ist kein belegt
        # erreichter Punkt -- sein km-Status allein macht die Aktion nicht zum einlösbaren Nachweis-Wunsch.
        rang = (_R_WARTUNG_RELEVANT
                if ((w.status in ("im_bereich", "darueber") and not ist_nur_bedingt(w.intervall_text))
                    or schwelle_belegbar_erreicht_alter(w.intervall_text, getattr(kontext, "kilometerstand", None),
                                                         getattr(kontext, "fahrzeugalter_jahre", None)))
                else _R_WARTUNG)
        pos = positionen.get(w.evidence_id)
        bedingung = getattr(w, "technische_bedingung", None)
        ungeklaert = getattr(w, "technische_bedingung_status", None) == "unresolved" and bool(bedingung)
        kompakt = _kompakt_wartung(bauteil, getattr(w, "taetigkeit", None), w.intervall_text, falls,
                                   technische_bedingung=bedingung if ungeklaert else None)
        # N21: strukturierte Sammelzeile hat Vorrang (überschreibt die aus dem Rohtext gekappte Zeile des Web-Pfads).
        kompakt_neu = _kompakt_aus_hinweis(w, bauteil, falls)
        if kompakt_neu:
            kompakt = kompakt_neu
            for bereich_ in (VERKAEUFERFRAGEN, DOKUMENTE):
                s._kompakt[(bereich_, schluessel)] = kompakt_neu
        if ungeklaert:
            # N12-Fix: ungeklärte technische Anwendbarkeit zuerst klären --
            # der laufleistungsbezogene Hinweis (`w.hinweis`) bleibt als
            # Kontext erhalten, ersetzt aber nicht die vorrangige Frage nach
            # der Anwendbarkeit selbst.
            frage, hinweis = _technik_anwendbarkeit_frage(
                w.bauteil, bedingung, _taetigkeit_verb(getattr(w, "taetigkeit", None)))
            dok_titel, dok_text = _technik_anwendbarkeit_dokument(w.bauteil, bedingung)
            s.add(VERKAEUFERFRAGEN, schluessel, frage,
                  _wartung_frage_text(w) if getattr(w, "kurz", None) else f"{w.hinweis} {hinweis}",
                  rang, evidence_ids=[w.evidence_id], kategorie="wartung",
                  gruppe="Wartung und Technik", bauteil=bauteil, ordnung=pos, kompakt=kompakt)
            s.add(DOKUMENTE, schluessel, dok_titel,
                  f"{dok_text} Bezug laut Quelle: {_wartung_bezug(w)}." if getattr(w, "kurz", None)
                  else f"{w.hinweis} {dok_text}",
                  rang, evidence_ids=[w.evidence_id], kategorie="wartung",
                  gruppe="Prüfungen und Wartung", bauteil=bauteil, ordnung=pos, kompakt=kompakt)
            continue

        # N13-Fix: belegtes Verb statt des tätigkeitsneutralen "gemacht",
        # wenn die Quelle Kontrolle/Inspektion oder Wechsel/Austausch
        # tatsächlich belegt -- sonst bleibt der bisherige, ehrliche Default.
        verb = _taetigkeit_verb(getattr(w, "taetigkeit", None))
        dok_titel = _taetigkeit_dok_titel(getattr(w, "taetigkeit", None))
        s.add(VERKAEUFERFRAGEN, schluessel,
              f"{falls}{_wartungsfrage(bauteil, getattr(w, 'taetigkeit', None))}",
              _wartung_frage_text(w),
              rang, evidence_ids=[w.evidence_id], kategorie="wartung",
              gruppe="Wartung und Technik", bauteil=bauteil, ordnung=pos, kompakt=kompakt)

        s.add(DOKUMENTE, schluessel, f"{falls}{dok_titel} {bauteil}",
              _wartung_dokument_text(w),
              rang, evidence_ids=[w.evidence_id], kategorie="wartung",
              gruppe="Prüfungen und Wartung", bauteil=bauteil, ordnung=pos, kompakt=kompakt)


# ── 5) Inserat-Angaben (§8 — nur was der Nutzer tatsächlich angegeben hat) ───

def _aus_bauteilangaben(s: _Sammler, req) -> None:
    """KCR-02/KCR-08: ausdrückliche Bauteilangaben des Inserats (app/bauteil_angabe.py).

    Gibt es zum Bauteil bereits einen Wartungspunkt (Frage/Unterlage), wird DIESER geschärft:
    nicht mehr "wurde es gemacht, wann, bei welchem Kilometerstand?", sondern die Angabe des
    Inserats plus Beleg. Die hinterlegte Datenangabe bleibt als Bezug im Text. Ohne
    Wartungspunkt entsteht je Angabe EINE Frage und EINE Unterlage. Läuft nach allen anderen
    Quellen, weil der `_Sammler` sonst den zuerst eingetragenen Text behält.
    """
    from app import bauteil_angabe as ba
    for gruppe in ba.gruppen(ba.aus_request(req)):
        namen = {a.bauteil for a in gruppe}
        frage, frage_text = ba.frage(gruppe)
        dok_titel, dok_text = ba.dokument(gruppe)
        getroffen = False
        for bereich, titel, text in ((VERKAEUFERFRAGEN, frage, frage_text), (DOKUMENTE, dok_titel, dok_text)):
            for schluessel, aktion in s._pro_bereich[bereich].items():
                if aktion.kategorie != "wartung":
                    continue
                if ba.komponente(s._erstes_bauteil.get((bereich, schluessel))) not in namen:
                    continue
                falls = re.match(r"Falls [^:]{1,60}:\s*", aktion.titel or "")
                aktion.titel = (falls.group(0) if falls else "") + titel
                aktion.aktion = f"{text} Hinterlegte Datenangabe zum Bezug: {aktion.aktion}"
                aktion.rang = max(aktion.rang, _R_ANGABE_FEHLT + 40)
                aktion.prioritaet = _prioritaet(aktion.rang)
                # UI-03 (Passat): Titel und Text beruhen jetzt auf der Inseratangabe, der Punkt hängt aber weiter am
                # DB-Wartungsinsight -- ohne Kennzeichen zeigte die Oberfläche nur "Grundlage: Datenbankabgleich".
                aktion.inseratangabe = True
                getroffen = True
        if getroffen:
            continue
        schluessel = "bauteil-inserat-" + "-".join(sorted(_norm(n) for n in namen))
        s.add(VERKAEUFERFRAGEN, schluessel, frage, frage_text, _R_ANGABE_FEHLT + 40,
              kategorie="inserat", gruppe="Angaben aus dem Inserat")
        s.add(DOKUMENTE, schluessel, dok_titel, dok_text, _R_DOKUMENT_STANDARD + 30,
              kategorie="inserat", gruppe="Angaben aus dem Inserat")
        for bereich in (VERKAEUFERFRAGEN, DOKUMENTE):
            if schluessel in s._pro_bereich[bereich]:
                s._pro_bereich[bereich][schluessel].inseratangabe = True


def _aus_inserat(s: _Sammler, req, hu=None) -> None:
    """Dokumenten- und Nachfrage-Aktionen aus den Inserat-Angaben.

    Strikte Regel (§8): Es wird NIE behauptet, ein Dokument fehle, wenn die Daten das
    nicht hergeben. Die beste Servicehistorie-Angabe erzeugt eine PRÜF-Aktion
    ("Nachweise ansehen"), niemals eine Mangel-Aussage — und sie entfernt kein
    Risiko. Fehlt eine Angabe ganz (None), ist das eine offene FRAGE — keine
    Feststellung.
    """
    # Servicehistorie: vier Zustände statt eines Ja/Nein. Jeder Zustand führt zu
    # einer ANDEREN Handlung — genau das war mit einer Checkbox nicht möglich.
    # `servicehistorie_status` liest das neue Feld und bildet die alte Checkbox ab,
    # gespeicherte Checks verhalten sich also unverändert.
    sh = servicehistorie_status(req)
    # KCR-12: der konkrete Inseratsatz zur Servicehistorie ("Die Wartungsrechnungen ab 2022 liegen vor, frühere
    # Nachweise fehlen.") wird wörtlich angehängt -- als Angabe, nicht als Nachweis.
    from app.bekannte_fakten import serviceangabe
    _sz = serviceangabe(req)
    zitat = f" Laut Inserat: „{_sz}“" if _sz else ""
    if sh == SH_VOLLSTAENDIG:
        # Kein Risiko-Abzug: "vollständig angegeben" ist eine Behauptung des
        # Inserats. Die Aktion prüft genau diese Behauptung.
        s.add(DOKUMENTE, "scheckheft", "Angegebene Servicehistorie belegen lassen",
              "Laut Inserat wird eine vollständige Servicehistorie angegeben. Serviceheft "
              "bzw. digitales Serviceprotokoll durchsehen und auf durchgehende Einträge mit "
              "Stempel, Datum und Kilometerstand achten; die passenden Rechnungen dazu "
              "zeigen lassen." + zitat,
              _R_DOKUMENT_STANDARD, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    elif sh == SH_TEILWEISE:
        s.add(DOKUMENTE, "scheckheft", "Fehlende Zeiträume der Servicehistorie klären",
              "Die Servicehistorie ist laut Inserat nur teilweise vorhanden. Vorhandene "
              "Einträge und Rechnungen chronologisch durchgehen und festhalten, welche "
              "Zeiträume und Kilometerstände nicht belegt sind. Diese Lücken vor dem Kauf "
              "ansprechen." + zitat + (" Für die als fehlend genannten Zeiträume nachfragen, ob sich Belege "
                                       "bei der Werkstatt beschaffen lassen." if zitat else ""),
              _R_DOKUMENT_STANDARD + 20, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    elif sh == SH_UMFANG_UNKLAR:
        s.add(VERKAEUFERFRAGEN, "scheckheft",
              "Welche Serviceunterlagen liegen konkret vor?",
              "Laut Inserat ist eine Servicehistorie vorhanden, ihr Umfang bleibt offen: vor "
              "der Besichtigung erfragen, ob Serviceheft, digitales Serviceprotokoll oder "
              "einzelne Rechnungen vorliegen, und die Unterlagen vor Ort zeigen lassen." + zitat,
              _R_ANGABE_FEHLT + 30, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    elif sh == SH_NICHT_VORHANDEN:
        s.add(DOKUMENTE, "scheckheft", "Wartung ohne Serviceunterlagen einschätzen",
              "Laut Inserat liegt keine Servicehistorie vor. Damit ist der Wartungsstand "
              "dieses Fahrzeugs nicht nachvollziehbar: nach einzelnen Werkstattrechnungen "
              "fragen und offene Wartungspunkte im Kaufpreis berücksichtigen." + zitat,
              _R_DOKUMENT_STANDARD + 40, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    else:
        s.add(VERKAEUFERFRAGEN, "scheckheft",
              "Gibt es ein durchgehend geführtes Scheckheft oder eine digitale Servicehistorie?",
              "Die Wartungshistorie geht aus dem Inserat nicht hervor: vor der Besichtigung "
              "klären und die Nachweise vor Ort zeigen lassen.",
              _R_ANGABE_FEHLT, kategorie="inserat", gruppe="Angaben aus dem Inserat")

    # LIVE-RUN-BEFUND: nennt das Inserat eine konkrete letzte Wartung
    # ("bei ca. 72.000 km"), darf der Bericht nicht weiter fragen, wann sie war.
    # Der Schlüssel "wartung-inserat" blendet die allgemeine Katalogfrage aus
    # (app/pruefplan_basis.py, `deckt`). Die Angabe bleibt eine ANGABE: geprüft
    # wird der Beleg, nicht behauptet, dass gewartet wurde.
    wartung = wartungsangabe_aus_request(req)
    if wartung is not None:
        km_jetzt = getattr(req, "kilometerstand", None)
        # Frage und Text aus EINER Quelle (app/bekannte_fakten.py): dieselbe
        # Fassung steht auch im Katalogpunkt, falls diese Aktion das Limit nicht
        # überlebt.
        frage, erlaeuterung = wartung_frage(bekannte_fakten_aus_request(req))
        if wartung_widerspruch_km(wartung, km_jetzt):
            # Wartung oberhalb des aktuellen Tachostands: kein Nachweiswunsch,
            # sondern ein Widerspruch im Inserat. Er wird benannt, nicht geglättet.
            s.add(VERKAEUFERFRAGEN, "wartung-inserat", frage, erlaeuterung,
                  _R_DOKUMENT_KERN, kategorie="inserat", gruppe="Angaben aus dem Inserat")
        else:
            # Die ANGABE nennt Kilometerstand bzw. Datum, aber nie den Umfang.
            # Deshalb wird die allgemeine Katalogfrage nicht ersatzlos gestrichen,
            # sondern durch die geschärfte ersetzt: nicht mehr "wann war sie",
            # sondern "was wurde gemacht und wo ist der Beleg". Derselbe
            # Schlüssel blendet den Katalogpunkt aus.
            s.add(VERKAEUFERFRAGEN, "wartung-inserat", frage, erlaeuterung,
                  _R_ANGABE_FEHLT + 40, kategorie="inserat",
                  gruppe="Angaben aus dem Inserat")
            fehlt = getattr(wartung, "beleg", None) == "fehlt"
            s.add(DOKUMENTE, "wartung-inserat",
                  "Fehlenden Beleg zur letzten Wartung klären" if fehlt
                  else "Beleg zur angegebenen letzten Wartung ansehen",
                  (f"Im Inserat wird eine letzte Wartung {wartung.anzeige_mit_art()} angegeben; laut Inserat fehlt "
                   f"ein Beleg dazu. Nach einem Eintrag im Serviceheft oder digitalen Serviceprotokoll sehen und "
                   f"klären, ob sich ein Nachweis bei der Werkstatt beschaffen lässt. Die Angabe allein belegt "
                   f"nicht, dass die Arbeiten ausgeführt wurden.") if fehlt else
                  f"Im Inserat wird eine letzte Wartung {wartung.anzeige_mit_art()} angegeben"
                  f"{', laut Inserat mit vorliegender Rechnung' if getattr(wartung, 'beleg', None) == 'vorhanden' else ''}. "
                  f"Datum, Umfang und Kilometerstand am Beleg nachvollziehen: Rechnung, "
                  f"Serviceheft-Eintrag oder digitales Serviceprotokoll zeigen lassen. "
                  f"Die Angabe allein belegt nicht, dass die Arbeiten ausgeführt wurden.",
                  _R_DOKUMENT_STANDARD + 30, kategorie="inserat",
                  gruppe="Angaben aus dem Inserat")

    tuev = (getattr(req, "tuev_bis", None) or "").strip()
    from app.hu_termin import konflikt_aus_request
    hu_k = konflikt_aus_request(req)
    if hu_k is not None:
        s.add(DOKUMENTE, "hu-bericht",
              f"HU-Bericht prüfen: Termin {hu_k.formular} oder {hu_k.inserat}?",
              f"Im Formular steht {hu_k.formular}, im Inserattext {hu_k.inserat}. Welcher Termin "
              "gilt, bitte im HU-Bericht prüfen: Bericht und Plakette zeigen lassen. Keine der "
              "Angaben ist belegt; die vermerkten Mängel und der Kilometerstand zeigen, was "
              "zuletzt beanstandet wurde.",
              _R_DOKUMENT_KERN, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    elif tuev and getattr(hu, "status", None) == "abgelaufen":
        # KCR-03: ein abgelaufener Termin ist kein "angegebener Termin" zum Ansehen,
        # sondern ein offener Kaufpunkt (neue HU oder deren Kosten).
        s.add(DOKUMENTE, "hu-bericht", f"HU abgelaufen ({hu.anzeige}): neue HU vor dem Kauf klären",
              f"{hu.hinweis} Den letzten Prüfbericht trotzdem zeigen lassen: die dort "
              "vermerkten Mängel und der Kilometerstand zeigen, was zuletzt beanstandet wurde.",
              _R_DOKUMENT_KERN, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    elif tuev and getattr(hu, "status", None) in ("ungewoehnlich_weit", "unlesbar"):
        s.add(DOKUMENTE, "hu-bericht", f"HU-Termin ({hu.anzeige}) im Fahrzeugschein und Prüfbericht prüfen",
              f"{hu.hinweis} Die im Prüfbericht vermerkten Mängel und der Kilometerstand "
              "zeigen, was zuletzt beanstandet wurde.",
              _R_DOKUMENT_KERN, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    elif tuev:
        s.add(DOKUMENTE, "hu-bericht", f"HU-Bericht zum angegebenen Termin ({tuev}) ansehen",
              "Den letzten Prüfbericht der Hauptuntersuchung zeigen lassen: die dort vermerkten "
              "Mängel und der Kilometerstand zeigen, was zuletzt beanstandet wurde.",
              _R_DOKUMENT_KERN, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    else:
        s.add(VERKAEUFERFRAGEN, "hu-bericht",
              "Bis wann läuft die HU, und liegt der letzte Prüfbericht vor?",
              "Das Inserat nennt kein HU-Datum. Termin und Prüfbericht erfragen, denn eine "
              "fällige Hauptuntersuchung kann kurzfristig Kosten verursachen.",
              _R_ANGABE_FEHLT + 20, kategorie="inserat", gruppe="Angaben aus dem Inserat")

    from app.bekannte_fakten import unfall_status, UNFALL, UNFALLFREI, schadensangabe, _unterlagen_satz, schadens_status, SCHADEN_TEXTE, je_schaden, schadenszitat
    unfall = unfall_status(req)
    schaden = schadensangabe(req) if unfall == UNFALL else None
    if unfall == UNFALL and schaden:
        # KCR-12: die konkrete Reparaturangabe des Inserats wörtlich, mit gezielter Bitte um die genannten Belege.
        texte = SCHADEN_TEXTE[schadens_status(schaden)]
        einzeln = je_schaden(schaden)
        inhalt = (f"{einzeln['angaben']} {einzeln['nachweise']}" if einzeln
                  else f"{_unterlagen_satz(schaden)} {texte['grenze']}")
        s.add(DOKUMENTE, "unfall", texte["dokument"], f"Laut Inserat: „{schadenszitat(schaden)}“ {inhalt}",
              _R_DOKUMENT_KERN + 40, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    elif unfall == UNFALL:
        # B3: ohne Reparaturangabe ist der Status unbekannt -- Reparaturbelege nur bedingt nennen.
        s.add(DOKUMENTE, "unfall", "Unterlagen zum Schaden zeigen lassen",
              "Das Inserat weist das Fahrzeug als nicht unfallfrei aus, sagt aber nicht, ob repariert "
              "wurde. Nach dem Schadensumfang fragen und, falls vorhanden, Fotos, Gutachten oder "
              "Kostenvoranschlag zeigen lassen. Falls tatsächlich repariert wurde, auch die "
              "Reparaturrechnung.",
              _R_DOKUMENT_KERN + 40, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    elif unfall == UNFALLFREI:
        s.add(DOKUMENTE, "unfall", "Unfallfreiheit schriftlich festhalten",
              "Das Inserat gibt das Fahrzeug als unfallfrei an: diese Zusicherung in den "
              "Kaufvertrag aufnehmen statt sie nur mündlich zu vereinbaren.",
              _R_DOKUMENT_STANDARD, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    else:
        s.add(VERKAEUFERFRAGEN, "unfall",
              "Welche Schäden, Nachlackierungen oder Reparaturen gab es?",
              "Das Inserat macht dazu keine eindeutige Angabe: vor der Besichtigung klären "
              "und die Antwort später im Kaufvertrag festhalten.",
              _R_ANGABE_FEHLT + 10, kategorie="inserat", gruppe="Angaben aus dem Inserat")

    if getattr(req, "vorbesitzer", None) is None:
        s.add(VERKAEUFERFRAGEN, "vorbesitzer",
              "Wie viele Vorbesitzer hat das Fahrzeug, und wer ist im Fahrzeugbrief eingetragen?",
              "Die Zahl der Vorbesitzer fehlt im Inserat: vor Ort mit Teil II der "
              "Zulassungsbescheinigung (Fahrzeugbrief) abgleichen.",
              _R_ANGABE_FEHLT, kategorie="inserat", gruppe="Angaben aus dem Inserat")
    # Ist die Zahl der Vorbesitzer angegeben, entsteht hier KEINE eigene Aktion:
    # sie schärft stattdessen den Basis-Punkt zur Zulassungsbescheinigung
    # (`_inserat_basistexte`). Grund ist gemessen, nicht ästhetisch — siehe dort.
