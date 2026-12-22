from __future__ import annotations

import logging
import sqlite3
import json
import time
from contextlib import contextmanager
from app.config import DB_PATH
# VERIFICATION-PILOT: haengt jedem Fahrzeugfakt seine EINZELfakt-Verifikation an.
# Import unter Alias, damit im Lesepfad sofort erkennbar bleibt, dass hier eine
# Anreicherung und keine Filterung passiert.
from app.fakt_verifikation import annotiere as annotiere_fakten
from app.fakt_verifikation import sichtbare_fakten

log = logging.getLogger(__name__)

# ── Schema ────────────────────────────────────────────────────────────────────
# Alle CREATE TABLE IF NOT EXISTS hier gebündelt.
# ensure_tables() wird beim App-Start aufgerufen → Tabellen existieren IMMER,
# egal auf welche DB_PATH zeigt oder ob Migrationen vorher liefen.

_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    email               TEXT    UNIQUE NOT NULL,
    password_hash       TEXT    NOT NULL,
    created_at          DATETIME DEFAULT CURRENT_TIMESTAMP,
    abo_typ             TEXT    NOT NULL DEFAULT 'none'
                                CHECK(abo_typ IN ('none','light','pro','max')),
    checks_verbleibend  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);

CREATE TABLE IF NOT EXISTS conversations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title       TEXT    NOT NULL DEFAULT 'Neuer Chat',
    created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at  DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_conversations_user_id ON conversations(user_id);

CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role            TEXT    NOT NULL CHECK(role IN ('user','assistant')),
    content         TEXT    NOT NULL,
    created_at      DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation_id ON messages(conversation_id);

CREATE TABLE IF NOT EXISTS checks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    typ         TEXT    NOT NULL CHECK(typ IN ('kauf','verkauf')),
    titel       TEXT    NOT NULL,
    eingabe     TEXT    NOT NULL,
    ergebnis    TEXT    NOT NULL,
    created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_checks_user_id ON checks(user_id);

-- Nachweis eines TATSAECHLICH serverseitig gelaufenen Checks (Security Block 2,
-- P1-4). POST /checks speichert, was der Client schickt — daraus allein laesst
-- sich nicht ableiten, ob je ein bezahlter Check-Lauf stattgefunden hat. Der
-- Check-Router legt deshalb nach jedem erfolgreichen Lauf hier eine Zeile an und
-- gibt ihre ID zurueck; beim Speichern wird sie GENAU EINMAL eingeloest und am
-- Check vermerkt (checks.lauf_id). Folgewerkzeuge wie die Inserats-Optimierung
-- verlangen diesen Nachweis.
CREATE TABLE IF NOT EXISTS check_lauf (
    lauf_id      TEXT    PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    typ          TEXT    NOT NULL CHECK(typ IN ('kauf','verkauf')),
    erstellt_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
    eingeloest_at DATETIME,
    -- HIST-2A (siehe app/check_lauf.py): Zustand des bezahlten Laufs.
    status       TEXT,      -- laufend | ergebnis | abgeschlossen | erstattet | legacy_offen
    quelle       TEXT,      -- Kontingent-Topf der Entnahme (fuer genau eine Erstattung)
    formular     TEXT,      -- Anzeigeform der Eingabe (JSON), nur neue Clients
    ergebnis     TEXT,      -- Analyseergebnis (JSON), sobald vorhanden
    grund        TEXT,      -- Abschluss-/Erstattungsgrund
    beendet_at   DATETIME
);
CREATE INDEX IF NOT EXISTS idx_check_lauf_user ON check_lauf(user_id);

-- E-Mail-Verifikation (Security Block 3, P2-5). Gespeichert wird NUR der
-- SHA-256-Hash des Tokens: wer die Datenbank liest, kann damit kein Konto
-- verifizieren. Einmalig einloesbar (eingeloest_at) und zeitlich begrenzt.
CREATE TABLE IF NOT EXISTS email_verifikation (
    token_hash   TEXT    PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    erstellt_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
    laeuft_ab_at DATETIME NOT NULL,
    eingeloest_at DATETIME
);
CREATE INDEX IF NOT EXISTS idx_email_verifikation_user ON email_verifikation(user_id);

-- Passwort zuruecksetzen (R-05): gleiche Bauart wie email_verifikation. Gespeichert wird
-- nur der SHA-256-Hash des Einmal-Tokens; kurze Gueltigkeit, genau einmal einloesbar.
CREATE TABLE IF NOT EXISTS passwort_reset (
    token_hash   TEXT    PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    erstellt_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
    laeuft_ab_at DATETIME NOT NULL,
    eingeloest_at DATETIME
);
CREATE INDEX IF NOT EXISTS idx_passwort_reset_user ON passwort_reset(user_id);

-- Closed-Beta-Einladungen (Schritt 10). Gleiche Bauart wie email_verifikation:
-- gespeichert wird NUR der SHA-256-Hash des Tokens — wer die Datenbank liest,
-- haelt damit keinen nutzbaren Einladungslink in der Hand.
--
-- `email` ist die bereits kanonisch normalisierte Adresse (strip+lower, exakt
-- wie app/routers/user_auth.py::_pruefe_email). Nur ein Konto mit GENAU dieser
-- Adresse kann die Einladung einloesen.
--
-- Was das Paket ENTHAELT, steht bewusst NICHT hier, sondern als Konstante in
-- app/beta_invite.py. In der Zeile steht nur, WELCHES Paket gemeint ist
-- (`paket`) — sonst waere die Credit-Menge ein aenderbares Datum statt einer
-- serverseitigen Festlegung.
--
-- Drei Endzustaende, bewusst getrennt:
--   eingeloest_at gesetzt -> Credits wurden vergeben, nie wieder (Welle 1: ein
--                            Paket pro Adresse)
--   entwertet_at  gesetzt -> durch eine Neuausstellung ersetzt (Link verloren)
--   beides NULL, laeuft_ab_at in der Zukunft -> offen
CREATE TABLE IF NOT EXISTS beta_invite (
    token_hash     TEXT    PRIMARY KEY,
    email          TEXT    NOT NULL,
    paket          TEXT    NOT NULL,
    erstellt_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
    laeuft_ab_at   DATETIME NOT NULL,
    eingeloest_at  DATETIME,
    eingeloest_von INTEGER REFERENCES users(id) ON DELETE SET NULL,
    entwertet_at   DATETIME
);
CREATE INDEX IF NOT EXISTS idx_beta_invite_email ON beta_invite(email);

-- Zuordnung Stripe-Zahlung -> erteilte Berechtigung (Security Block 3, P2-9).
-- Ohne sie laesst sich bei einer Rueckerstattung/Chargeback nicht sagen, WELCHE
-- Berechtigung zurueckzunehmen ist. `status` verhindert ausserdem, dass eine
-- bereits rueckabgewickelte Zahlung jemals erneut Anspruch erzeugt.
CREATE TABLE IF NOT EXISTS kauf_zahlung (
    zahlung_id   TEXT    PRIMARY KEY,   -- payment_intent (Fallback: Session-ID)
    session_id   TEXT,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    produkt      TEXT    NOT NULL,      -- kaufcheck | verkaufscheck | einzelkauf | plus | abo
    spalte       TEXT,                  -- gutgeschriebene Kontingent-Spalte (NULL bei Abos)
    anzahl       INTEGER NOT NULL DEFAULT 1,
    subscription_id TEXT,
    status       TEXT    NOT NULL DEFAULT 'bezahlt',  -- bezahlt | erstattet | angefochten
    erstellt_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
    beendet_at   DATETIME
);
CREATE INDEX IF NOT EXISTS idx_kauf_zahlung_user ON kauf_zahlung(user_id);
CREATE INDEX IF NOT EXISTS idx_kauf_zahlung_sub ON kauf_zahlung(subscription_id);

-- Kontextgebundene Analyse-Rückfragen (Q&A) pro gespeichertem Check. Bleibt an
-- den Check gekoppelt und wird beim erneuten Öffnen wiederhergestellt. Löscht der
-- Nutzer den Check, verschwinden die Fragen mit (ON DELETE CASCADE).
CREATE TABLE IF NOT EXISTS check_frage (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id    INTEGER NOT NULL REFERENCES checks(id) ON DELETE CASCADE,
    frage       TEXT    NOT NULL,
    antwort     TEXT    NOT NULL,
    created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_check_frage_check ON check_frage(check_id);

CREATE TABLE IF NOT EXISTS stripe_events (
    event_id     TEXT PRIMARY KEY,
    processed_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- Taegliche Nutzungszaehler: ein Zaehler je (Schluessel, Art, UTC-Kalendertag).
-- PRIMARY KEY macht das Hochzaehlen per UPSERT atomar; ohne ihn waere
-- "lesen, pruefen, schreiben" zwischen zwei parallelen Requests umgehbar.
--
-- Aktuell genutzt fuer GENAU EINEN Zweck: den anonymen AutoFinder-Demo-Zugang
-- (art='autofinder_demo', Schluessel 'ip:<adresse>', 1 Suche pro Tag). Ein
-- TAGES-Bucket ist hier richtig, weil der IP-Anker kein Monatskontingent
-- tragen kann — hinter geteilten Adressen (NAT/CGNAT) waere es nach kurzer
-- Zeit fuer alle aufgebraucht (Begruendung: app/usage_limit.py).
--
-- Die Tarif-Kontingente (Chat, AutoFinder je Konto) zaehlen dagegen monatlich
-- in `usage_monat` — verkauft wird in Monatskontingenten. Alte Tageszaehler
-- aus der Vorgaengerfassung bleiben stehen und werden nicht mehr gelesen.
CREATE TABLE IF NOT EXISTS usage_taeglich (
    schluessel  TEXT    NOT NULL,
    art         TEXT    NOT NULL,
    tag_utc     TEXT    NOT NULL,
    anzahl      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (schluessel, art, tag_utc)
);
CREATE INDEX IF NOT EXISTS idx_usage_taeglich_tag ON usage_taeglich(tag_utc);

-- Consumer Pricing V1 FINAL: Nutzungszaehler je KALENDERMONAT (UTC, 'YYYY-MM').
-- Loest usage_taeglich fachlich ab: verkauft wird in Monatskontingenten, also
-- muss auch so gezaehlt werden. usage_taeglich bleibt stehen (keine Migration
-- noetig, es enthaelt nur fluechtige Zaehlerstaende) und wird nicht mehr
-- beschrieben.
CREATE TABLE IF NOT EXISTS usage_monat (
    schluessel  TEXT    NOT NULL,
    art         TEXT    NOT NULL,
    monat_utc   TEXT    NOT NULL,
    anzahl      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (schluessel, art, monat_utc)
);
CREATE INDEX IF NOT EXISTS idx_usage_monat ON usage_monat(monat_utc);

-- Phase 5: VIRA Dealer — Fahrzeugakte pro Händler (Bestand/Beobachtung).
-- Ownership über user_id (CASCADE: Konto weg -> Fahrzeuge weg). Verknüpfte Checks
-- sind bewusst SET NULL: ein gelöschter Kauf-/Verkaufscheck darf den Händlerbestand
-- NICHT mitlöschen (die Fahrzeugakte bleibt, nur die Analyse-Verknüpfung entfällt).
CREATE TABLE IF NOT EXISTS dealer_vehicle (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id                     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kaufcheck_id                INTEGER REFERENCES checks(id) ON DELETE SET NULL,
    verkaufscheck_id            INTEGER REFERENCES checks(id) ON DELETE SET NULL,
    marke                       TEXT,
    modell                      TEXT,
    baureihe                    TEXT,
    motor                       TEXT,
    baujahr                     INTEGER,
    kilometerstand              INTEGER,
    status                      TEXT NOT NULL DEFAULT 'beobachtung'
                                     CHECK(status IN ('beobachtung','einkauf_geplant','im_bestand','verkauft')),
    einkaufspreis               INTEGER,
    nebenkosten                 INTEGER,
    geplanter_verkaufspreis     INTEGER,
    tatsaechlicher_verkaufspreis INTEGER,
    interne_notiz               TEXT,
    created_at                  DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at                  DATETIME DEFAULT CURRENT_TIMESTAMP,
    sold_at                     DATETIME
);
CREATE INDEX IF NOT EXISTS idx_dealer_vehicle_user ON dealer_vehicle(user_id);
-- Ein Kaufcheck darf pro Händler höchstens EIN Fahrzeug erzeugen (kein Duplikat bei
-- mehrfachem "Zum Händlerbereich hinzufügen"). Partieller Index: NULL-kaufcheck_id
-- (manuell angelegte Fahrzeuge) sind davon ausgenommen -> beliebig viele erlaubt.
CREATE UNIQUE INDEX IF NOT EXISTS idx_dealer_vehicle_user_kaufcheck
    ON dealer_vehicle(user_id, kaufcheck_id) WHERE kaufcheck_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS schema_migrations (
    name        TEXT PRIMARY KEY,
    applied_at  DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS poster (
    id           TEXT PRIMARY KEY,
    titel        TEXT NOT NULL,
    beschreibung TEXT NOT NULL DEFAULT '',
    preis_normal REAL NOT NULL,
    preis_abo    REAL NOT NULL,
    bildpfad     TEXT,
    aktiv        INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS poster_bestellung (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id                  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    poster_id                TEXT    NOT NULL REFERENCES poster(id),
    preis_bezahlt            REAL    NOT NULL,
    stripe_session_id        TEXT    UNIQUE NOT NULL,
    stripe_payment_intent_id TEXT,
    status                   TEXT    NOT NULL DEFAULT 'offen'
                                     CHECK(status IN ('offen','bezahlt','versendet','storniert','erstattet')),
    paid_at                  DATETIME,
    created_at               DATETIME DEFAULT CURRENT_TIMESTAMP,
    adresse_name             TEXT    NOT NULL,
    adresse_strasse          TEXT    NOT NULL,
    adresse_plz              TEXT    NOT NULL,
    adresse_ort              TEXT    NOT NULL,
    adresse_land             TEXT    NOT NULL DEFAULT 'DE'
);
CREATE INDEX IF NOT EXISTS idx_poster_bestellung_user ON poster_bestellung(user_id);
CREATE INDEX IF NOT EXISTS idx_poster_bestellung_session ON poster_bestellung(stripe_session_id);

CREATE TABLE IF NOT EXISTS gespeicherte_adresse (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    strasse    TEXT NOT NULL,
    plz        TEXT NOT NULL,
    ort        TEXT NOT NULL,
    land       TEXT NOT NULL DEFAULT 'DE',
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ebook (
    id           TEXT PRIMARY KEY,
    titel        TEXT NOT NULL,
    untertitel   TEXT NOT NULL DEFAULT '',
    beschreibung TEXT NOT NULL DEFAULT '',
    zielgruppe   TEXT NOT NULL DEFAULT '',
    preis_normal REAL NOT NULL,
    preis_abo    REAL NOT NULL,
    aktiv        INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS ebook_bestellung (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id                  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ebook_id                 TEXT    NOT NULL REFERENCES ebook(id),
    preis_bezahlt            REAL    NOT NULL,
    stripe_session_id        TEXT    UNIQUE NOT NULL,
    stripe_payment_intent_id TEXT,
    status                   TEXT    NOT NULL DEFAULT 'offen'
                                     CHECK(status IN ('offen','bezahlt','storniert','erstattet')),
    paid_at                  DATETIME,
    created_at               DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_ebook_bestellung_user    ON ebook_bestellung(user_id);
CREATE INDEX IF NOT EXISTS idx_ebook_bestellung_session ON ebook_bestellung(stripe_session_id);

-- Nachweis erteilter Einwilligungen (AGB/Datenschutz-Zustimmung, Widerrufs-Verzicht
-- bei sofortiger Ausfuehrung). Append-only-Audit-Log: pro Zustimmung eine Zeile mit
-- Zeitstempel und Kontext (Registrierung / konkreter Kauf) — belastbarer Nachweis.
CREATE TABLE IF NOT EXISTS einwilligung (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER REFERENCES users(id) ON DELETE CASCADE,
    art           TEXT    NOT NULL,   -- 'agb_datenschutz' | 'widerruf_verzicht'
    kontext       TEXT    NOT NULL,   -- 'registrierung' | 'ebook:<id>' | 'abo:<typ>' | 'einzelkauf'
    akzeptiert_am DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_einwilligung_user ON einwilligung(user_id);

-- Release-Hardening ("Recall Freshness", Root Cause 1): Amtliche KBA-Rückrufe,
-- deren Zuordnung zu einer VIRA-Baureihe NICHT eindeutig genug ist, um sie
-- automatisch in `rueckruf` zu übernehmen (AMBIGUOUS_GENERATION,
-- VARIANT_SCOPE_UNCLEAR, POSSIBLE_DUPLICATE, UNSUPPORTED_MODEL_MAPPING, oder
-- SAFE_IMPORT mit offener Zielgeneration — siehe app/kba_import_kandidaten.py).
-- Ein amtlicher Rückruf ist eine reale Sicherheitsaussage; er wird deshalb
-- NIE verworfen, nur weil VIRA das Fahrzeugmapping nicht sicher auflösen kann
-- — er landet hier zur menschlichen Prüfung statt in der fahrzeugsichtbaren
-- `rueckruf`-Tabelle. `kba_referenz` als alleiniger Primärschlüssel (statt
-- Paar mit Baureihe): ein amtlicher Rückruf kann mehrere ambige Zielbaureihen
-- haben, die werden hier als EINE Zeile mit `moegliche_baureihen`
-- (JSON-Liste) geführt, nie künstlich auf eine davon reduziert.
--
-- Match-Staerke + sicherer Ambiguitaets-Fallback (Audi-A4-B9-Root-Cause-
-- Fund): `fallback_baureihen` (JSON-Teilmenge von `moegliche_baureihen`) und
-- `eingrenzung_amtlich` machen eine schmale Auswahl dieser Zeilen (nur
-- klasse=AMBIGUOUS_GENERATION mit echter Modell-/Generationsaufloesung, s.
-- app/recall_ambiguity_fallback.py) seit RC-X doch ueber den KaufCheck-Pfad
-- sichtbar — strukturiert, dieselbe Scope-/Contradiction-Pruefung wie jede
-- kanonische Zeile, nie als "bestaetigt betroffen". Alles andere bleibt rein
-- administrativ (siehe app/kba_recall_refresh.py).
CREATE TABLE IF NOT EXISTS kba_rueckruf_review (
    kba_referenz            TEXT PRIMARY KEY,
    klasse                  TEXT NOT NULL,
    begruendung             TEXT,
    marke                   TEXT,
    modell                  TEXT,
    mangel                  TEXT,
    produktionszeitraum     TEXT,
    veroeffentlichungsdatum TEXT,
    moegliche_baureihen     TEXT,       -- JSON-Liste von baureihe-IDs, ggf. leer
    zuerst_gesehen_am       TEXT NOT NULL,
    zuletzt_gesehen_am      TEXT NOT NULL,
    eingrenzung_amtlich     TEXT,       -- additiv, s. _migrate_schema
    fallback_baureihen      TEXT        -- additiv, JSON-Teilmenge von moegliche_baureihen
);
"""


_POSTER_SEED = [
    ("bmw-m3",              "BMW M3 — Iconic Stance",            "Minimalistisches Kunstposter des BMW M3 in klassischer Seitenansicht. Hochformat, Druckqualität 300 dpi.",                          24.99, 19.99),
    ("porsche-911",         "Porsche 911 — Timeless",            "Das ikonische Silhouetten-Poster des Porsche 911. Schlichte Linien, maximale Wirkung.",                                             24.99, 19.99),
    ("mercedes-amg-gt",     "Mercedes-AMG GT — Black Series",    "Dramatische Frontalansicht des AMG GT Black Series in Studiobeleuchtung.",                                                          29.99, 23.99),
    ("audi-r8",             "Audi R8 — Quattro Legend",          "Der R8 in einer dramatischen Dreiviertelansicht. Perfekt für Technik-Enthusiasten.",                                               24.99, 19.99),
    ("lamborghini-huracan", "Lamborghini Huracán — Fire & Form", "Futuristisches Design-Poster mit dem Huracán als skulpturales Objekt. Limitierte Auflage.",                                       34.99, 27.99),
    ("ferrari-488",         "Ferrari 488 — Rosso Corsa",         "Ferrari 488 in Rosso Corsa auf neutralem Hintergrund. Klassisches Rennfoto-Feeling.",                                             34.99, 27.99),
    ("mclaren-720s",        "McLaren 720S — Speed Art",          "Aerodynamische Formsprache des 720S in abstrakter Darstellung. Für moderne Wände.",                                               29.99, 23.99),
    ("nissan-gtr",          "Nissan GT-R — Godzilla",            "Der legendäre GT-R in nächtlicher Kulisse. Neonakzente treffen Motorsport-Erbe.",                                                 22.99, 17.99),
]


_EBOOK_SEED = [
    (
        "kauf-kein-risiko",
        "Kauf kein Risiko",
        "Der ehrliche Gebrauchtwagen-Guide",
        "Alles was du wissen musst, bevor du einen Gebrauchtwagen kaufst: Worauf achten, wie verhandeln, welche Fallen es gibt — direkt, ehrlich, ohne Blatt vor dem Mund.",
        "Gebrauchtwagenkäufer",
        17.99, 16.19,
    ),
    (
        "dein-erstes-auto",
        "Dein erstes Auto",
        "Der ehrliche Ratgeber für Erstkäufer",
        "Der Ratgeber für alle, die ihr erstes Auto kaufen: Budget planen, richtige Wahl treffen, typische Anfängerfehler vermeiden — verständlich erklärt.",
        "Erstkäufer 18–30",
        14.99, 13.49,
    ),
    (
        "elektro-oder-verbrenner",
        "Elektro oder Verbrenner?",
        "Die ehrliche Entscheidungshilfe",
        "Kein Marketing, keine Ideologie: Eine sachliche Analyse was Elektro und Verbrenner im Alltag wirklich bedeuten — Kosten, Reichweite, Ladeinfrastruktur, Restwert.",
        "Alle Autokäufer 2026",
        19.99, 17.99,
    ),
]


def _seed_ebook(conn: sqlite3.Connection) -> None:
    """Füllt ebook-Tabelle mit Initialdaten (nur wenn leer)."""
    if conn.execute("SELECT COUNT(*) FROM ebook").fetchone()[0] > 0:
        return
    conn.executemany(
        "INSERT INTO ebook (id, titel, untertitel, beschreibung, zielgruppe, preis_normal, preis_abo) VALUES (?,?,?,?,?,?,?)",
        _EBOOK_SEED,
    )
    conn.commit()
    log.info("Ebook-Seed: %d Einträge angelegt.", len(_EBOOK_SEED))


def _seed_poster(conn: sqlite3.Connection) -> None:
    """Füllt poster-Tabelle mit Initialdaten (nur wenn leer)."""
    if conn.execute("SELECT COUNT(*) FROM poster").fetchone()[0] > 0:
        return
    conn.executemany(
        "INSERT INTO poster (id, titel, beschreibung, preis_normal, preis_abo) VALUES (?,?,?,?,?)",
        _POSTER_SEED,
    )
    conn.commit()
    log.info("Poster-Seed: %d Einträge angelegt.", len(_POSTER_SEED))


_MOTORVARIANTE_NEUE_SPALTEN = {
    # Standard-Fahrzeugdaten, nach denen Nutzer häufig fragen (Phase 1 Wissensqualität).
    # Auf motorvariante-Ebene, da Tankgröße/Kofferraum/Anhängelast oft je Motorisierung
    # (Kraftstoffart, Antrieb, PHEV-Batterie) variieren — nicht nur je Baureihe.
    "tankgroesse_liter":          "INTEGER",
    "kofferraum_liter":           "INTEGER",
    "batteriekapazitaet_kwh":     "REAL",     # nur BEV/PHEV, sonst NULL
    "anhaengelast_gebremst_kg":   "INTEGER",
    "anhaengelast_ungebremst_kg": "INTEGER",
    "abgasnorm":                  "TEXT",     # z.B. "Euro 6d-ISC-FCM"
    "felgengroesse_serie":        "TEXT",     # z.B. "17 Zoll (Serie), bis 20 Zoll optional"
}


# ── HIST-2A: Persistenz bezahlter Check-Laeufe ───────────────────────────────
#
# Neue Spalten an `check_lauf` (additiv) und ein Unique-Index auf
# `checks.lauf_id`. Der Index ist die DB-seitige Garantie "ein Lauf -> hoechstens
# ein Check". Gibt es im Bestand bereits doppelte `lauf_id`, wird NICHTS geloescht
# oder veraendert und der Index NICHT angelegt; `app.check_lauf.persistenz_gesichert`
# meldet dann False und der neue Speicherpfad bleibt gesperrt (kein stilles
# Ueberspringen mit anschliessender Idempotenz-Behauptung).
LAUF_SPALTEN_HIST2A = {
    "status": "TEXT", "quelle": "TEXT", "formular": "TEXT",
    "ergebnis": "TEXT", "grund": "TEXT", "beendet_at": "DATETIME",
}
UX_CHECKS_LAUF = "ux_checks_lauf_id"


def _migriere_lauf_persistenz(conn: sqlite3.Connection) -> None:
    def _tabelle(name: str) -> bool:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone() is not None

    if _tabelle("check_lauf"):
        spalten = {r[1] for r in conn.execute("PRAGMA table_info(check_lauf)").fetchall()}
        for name, typ in LAUF_SPALTEN_HIST2A.items():
            if name not in spalten:
                conn.execute(f"ALTER TABLE check_lauf ADD COLUMN {name} {typ}")
        # Bestandszeilen bekommen einen Zustand, der ihrem alten Vertrag entspricht.
        conn.execute("UPDATE check_lauf SET status='abgeschlossen' "
                     "WHERE status IS NULL AND eingeloest_at IS NOT NULL")
        conn.execute("UPDATE check_lauf SET status='legacy_offen' WHERE status IS NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_check_lauf_status "
                     "ON check_lauf(status, erstellt_at)")

    if _tabelle("checks"):
        spalten = {r[1] for r in conn.execute("PRAGMA table_info(checks)").fetchall()}
        if "lauf_id" not in spalten:
            return
        vorhanden = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (UX_CHECKS_LAUF,)
        ).fetchone() is not None
        if vorhanden:
            return
        doppelt = conn.execute(
            "SELECT lauf_id, COUNT(*) FROM checks WHERE lauf_id IS NOT NULL "
            "GROUP BY lauf_id HAVING COUNT(*) > 1"
        ).fetchall()
        if doppelt:
            log.critical(
                "HIST-2A: %d lauf_id-Wert(e) sind in `checks` mehrfach vergeben. Unique-Index "
                "%s NICHT angelegt, Bestandsdaten unveraendert. Der neue Check-Speicherpfad "
                "bleibt gesperrt, bis die Duplikate geklaert sind.",
                len(doppelt), UX_CHECKS_LAUF,
            )
            return
        conn.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {UX_CHECKS_LAUF} "
            "ON checks(lauf_id) WHERE lauf_id IS NOT NULL"
        )


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """Fügt neue Spalten zur users-Tabelle hinzu (idempotent, sicher mehrfach ausführbar)."""
    existing = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "stripe_customer_id" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN stripe_customer_id TEXT")
    if "stripe_subscription_id" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN stripe_subscription_id TEXT")
    if "deleted_at" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN deleted_at DATETIME")
    if "abo_kuendigt_zum" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN abo_kuendigt_zum TEXT")
    if "ist_haendler" not in existing:
        # Phase 5: Dealer-Berechtigung (orthogonal zum abo_typ/Check-Kontingent).
        # DEFAULT 0 -> alle Bestandsnutzer bleiben normale Kunden; Freischaltung
        # erfolgt gezielt (z.B. Admin/Stripe-Händlertarif später).
        conn.execute("ALTER TABLE users ADD COLUMN ist_haendler INTEGER NOT NULL DEFAULT 0")
    # Security Block 2 (P1-4): Herkunftsnachweis am gespeicherten Check.
    # NULL = kein Nachweis (historische Checks und alles, was der Client selbst
    # angelegt hat). Bewusst KEIN Backfill: ein nachtraeglich gesetzter Wert waere
    # eine erfundene Herkunft.
    # `_migrate_schema` laeuft auch auf Teil-Schemata (Migrationstests, aeltere
    # Datenbanken) — die Existenz der Tabelle ist nicht garantiert.
    hat_checks = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='checks'"
    ).fetchone() is not None
    if hat_checks:
        checks_spalten = {r[1] for r in conn.execute("PRAGMA table_info(checks)").fetchall()}
        if "lauf_id" not in checks_spalten:
            conn.execute("ALTER TABLE checks ADD COLUMN lauf_id TEXT")
    # HIST-2A: Laufzustand + Eindeutigkeit von checks.lauf_id (siehe unten).
    _migriere_lauf_persistenz(conn)
    # Security Block 3 (P2-3): Token-Version. Jede Erhoehung entwertet alle
    # ausgestellten JWTs dieses Kontos sofort (Logout, Passwortwechsel, Loeschung).
    if "auth_version" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN auth_version INTEGER NOT NULL DEFAULT 1")
    # Security Block 3 (P2-5): E-Mail-Verifikation. Bestandskonten gelten als
    # verifiziert — sie sind vor der Einfuehrung entstanden und sollen nicht
    # nachtraeglich ausgesperrt werden; die Abuse-Luecke betrifft NEUE Konten.
    if "email_verified" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE users SET email_verified=1")
    if "ersatzteil_suchen_verbleibend" not in existing:
        # DEFAULT 1 gilt auch für bestehende Zeilen → 1 Gratis-Suche für alle Bestandsnutzer.
        # Bestehende Abo-Kunden (light/pro) werden unten per Backfill auf ihr echtes Kontingent gehoben,
        # da für sie kein neues Stripe-Event feuert, das den Wert sonst setzen würde.
        conn.execute("ALTER TABLE users ADD COLUMN ersatzteil_suchen_verbleibend INTEGER NOT NULL DEFAULT 1")
    if "kaufchecks_verbleibend" not in existing:
        # Consumer Pricing V1: getrennte Kontingente je Check-Art. DEFAULT 0 ist
        # hier richtig und KEIN Rechteverlust — das bestehende generische
        # `checks_verbleibend` bleibt unangetastet und wird vom Gate weiterhin
        # als Fallback für BEIDE Check-Arten akzeptiert (siehe app/check_gate.py).
        # Bestandsnutzer behalten damit exakt die Ansprüche, die sie heute haben;
        # nur NEU gekaufte Checks sind ab jetzt typgebunden.
        conn.execute("ALTER TABLE users ADD COLUMN kaufchecks_verbleibend INTEGER NOT NULL DEFAULT 0")
    if "verkaufschecks_verbleibend" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN verkaufschecks_verbleibend INTEGER NOT NULL DEFAULT 0")

    # ── VIRA Plus (Consumer Pricing V1 FINAL) ────────────────────────────────
    # Plus bekommt EIGENE Spalten und laesst `abo_typ` unangetastet. Zwei Gruende:
    #   1. `abo_typ` traegt einen CHECK-Constraint (none/light/pro/max). SQLite
    #      kann den nicht per ALTER aendern — ein Tabellen-Rebuild auf der
    #      Live-DB waere ein unnoetiges Risiko fuer Bestandskunden.
    #   2. Die monatliche Plus-Leistung und dauerhaft GEKAUFTES Guthaben duerfen
    #      sich nie vermischen: Plus-Kontingente werden je Abrechnungszeitraum
    #      zurueckgesetzt, gekaufte Checks verfallen nie. In einem gemeinsamen
    #      Feld waere das nicht unterscheidbar.
    # Plus ist aktiv, solange plus_period_end in der Zukunft liegt — abgeleitet
    # aus dem von Stripe bezahlten Zeitraum, nicht aus einem lokalen Flag.
    if "plus_kaufchecks_verbleibend" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN plus_kaufchecks_verbleibend INTEGER NOT NULL DEFAULT 0")
    if "plus_verkaufschecks_verbleibend" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN plus_verkaufschecks_verbleibend INTEGER NOT NULL DEFAULT 0")
    if "plus_period_start" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN plus_period_start TEXT")
    if "plus_period_end" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN plus_period_end TEXT")
    if "plus_subscription_id" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN plus_subscription_id TEXT")
    if "plus_kuendigt_zum" not in existing:
        conn.execute("ALTER TABLE users ADD COLUMN plus_kuendigt_zum TEXT")

    # Einmaliger Backfill: bestehende Abo-Kunden bekamen durch obigen DEFAULT 1 fälschlich
    # nur 1 statt ihres Abo-Kontingents (light=5, pro=20, max=unbegrenzt). Läuft nur einmal
    # (Marker in schema_migrations), damit spätere manuelle Anpassungen nicht überschrieben werden.
    already_ran = conn.execute(
        "SELECT 1 FROM schema_migrations WHERE name='ersatzteil_quota_backfill'"
    ).fetchone()
    if not already_ran:
        conn.execute("UPDATE users SET ersatzteil_suchen_verbleibend=5  WHERE abo_typ='light'")
        conn.execute("UPDATE users SET ersatzteil_suchen_verbleibend=20 WHERE abo_typ='pro'")
        conn.execute("UPDATE users SET ersatzteil_suchen_verbleibend=0  WHERE abo_typ='max'")
        conn.execute("INSERT INTO schema_migrations (name) VALUES ('ersatzteil_quota_backfill')")
        log.info("Ersatzteil-Quota-Backfill für bestehende Abo-Kunden ausgeführt.")

    # motorvariante-Tabelle existiert nicht in _SCHEMA_SQL (wird separat via db/schema.sql
    # angelegt) — Migration daher defensiv nur ausführen wenn die Tabelle bereits existiert.
    mv_table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='motorvariante'"
    ).fetchone()
    if mv_table_exists:
        mv_existing = {r[1] for r in conn.execute("PRAGMA table_info(motorvariante)").fetchall()}
        for spalte, sql_typ in _MOTORVARIANTE_NEUE_SPALTEN.items():
            if spalte not in mv_existing:
                conn.execute(f"ALTER TABLE motorvariante ADD COLUMN {spalte} {sql_typ}")

    # Root-Cause-Audit RC-2/RC-3 ("Official recall scope is not retained" /
    # "Conditional recalls disappear into review"): die amtliche Eingrenzung
    # und das amtliche Produktionsfenster wurden bisher beim Import GELESEN
    # (um SAFE_IMPORT/VARIANT_SCOPE_UNCLEAR zu entscheiden) und danach
    # VERWORFEN — keine Spalte hielt den Rohwert fest. Drei additive, NULLable
    # Spalten schliessen das verlustfrei:
    #   eingrenzung_amtlich — der rohe Text aus "Mögliche Eingrenzung der
    #     betroffenen Modelle" (auch wörtlich "N/A"/"keine", wenn das amtlich
    #     so steht — siehe app/recall_filter.py::rueckruf_scope, das diese
    #     Werte wie eine fehlende Eingrenzung behandelt, nicht wie eine
    #     fehlende Spalte).
    #   prod_von_amtlich/prod_bis_amtlich — das amtliche Produktionsfenster
    #     VOR der Verengung auf den VIRA-Bauzeitraum (betroffene_baujahre
    #     bleibt die bereits geschnittene, angezeigte Spanne; diese beiden
    #     sind die ungeschnittene amtliche Quelle für künftige Auswertung).
    # NULL bei jeder Bestandszeile bis zum Backfill (separates, read-only
    # Dry-Run-/Apply-Kommando — siehe app/kba_scope_backfill.py). Kein
    # Rueckruf verliert dadurch Daten; es wird nur ergaenzt.
    rr_table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rueckruf'"
    ).fetchone()
    if rr_table_exists:
        rr_existing = {r[1] for r in conn.execute("PRAGMA table_info(rueckruf)").fetchall()}
        if "eingrenzung_amtlich" not in rr_existing:
            conn.execute("ALTER TABLE rueckruf ADD COLUMN eingrenzung_amtlich TEXT")
        if "prod_von_amtlich" not in rr_existing:
            conn.execute("ALTER TABLE rueckruf ADD COLUMN prod_von_amtlich INTEGER")
        if "prod_bis_amtlich" not in rr_existing:
            conn.execute("ALTER TABLE rueckruf ADD COLUMN prod_bis_amtlich INTEGER")

    # Match-Staerke + sicherer Ambiguitaets-Fallback (Audi-A4-B9-Root-Cause-
    # Fund): zwei additive, NULLable Spalten auf `kba_rueckruf_review`.
    #   eingrenzung_amtlich — derselbe Rohtext wie auf `rueckruf` (oben), hier
    #     zusaetzlich fuer NICHT kanonisch gewordene, aber generisch
    #     fallback-faehige Kandidaten (siehe app/recall_ambiguity_fallback.py)
    #     — ohne ihn koennte der Fallback keine Kraftstoff-/Antriebsart-
    #     Widerspruchspruefung gegen `app.recall_filter.rueckruf_scope()`
    #     durchfuehren und muesste JEDEN Kandidaten blind anzeigen.
    #   fallback_baureihen — JSON-Teilmenge von `moegliche_baureihen`: NUR
    #     die Baureihen, deren Unsicherheit aus echter Modell-/Generations-
    #     aufloesung stammt (die Haupt-Ambiguitaetsregel in
    #     `kba_import_kandidaten.klassifiziere_kandidat`), NICHT aus einer
    #     reinen Randueberlappung oder einer ueberdehnten offenen Generation
    #     (andere Unsicherheitsarten, fuer die der sichere Fallback laut
    #     Auftrag NICHT gedacht ist). Wird beim Review-Schreiben einmalig aus
    #     `kand.paare` abgeleitet (siehe app/kba_recall_refresh.py), nicht
    #     spaeter aus Freitext geraten.
    rr_review_existiert = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kba_rueckruf_review'"
    ).fetchone()
    if rr_review_existiert:
        rrr_existing = {r[1] for r in conn.execute(
            "PRAGMA table_info(kba_rueckruf_review)").fetchall()}
        if "eingrenzung_amtlich" not in rrr_existing:
            conn.execute("ALTER TABLE kba_rueckruf_review ADD COLUMN eingrenzung_amtlich TEXT")
        if "fallback_baureihen" not in rrr_existing:
            conn.execute("ALTER TABLE kba_rueckruf_review ADD COLUMN fallback_baureihen TEXT")

    _migriere_chassis_codes(conn)
    _migriere_verification(conn)
    _migriere_geltung_spalten(conn)
    conn.commit()

    # Eigene, von der obigen Transaktion getrennte Commit-Grenze (Tabellen-
    # Rebuild statt additivem ALTER TABLE) — ein Fehlschlag rollt intern
    # zurueck und darf den Serverstart trotzdem nicht verhindern (gleiche
    # "nicht fatal"-Konvention wie app/data_migrations.py).
    try:
        _migriere_rueckruf_canonical(conn)
    except Exception:
        log.exception("RC-W6-Schema-Migration uebersprungen — App startet mit "
                      "unveraendertem rueckruf-Schema weiter.")
    # NACH dem RC-W6-Rebuild (der nur die ihm bekannten Spalten kopiert).
    _migriere_rueckruf_abgleich(conn)


# Amtliche Abgleichsmerkmale je Rückruf (app/rueckruf_abgleich.py): additiv, NULLable,
# NULL bei jeder Bestandszeile bis zum Nachtrag. Herstellercode, amtliche Modellspalte,
# Veröffentlichungsdatum, Fallzahlen DE/weltweit und ob der Merkmalsschlüssel im
# vollständigen amtlichen Bestand eindeutig ist. Kein Fingerprint-Feld -- eine bestehende
# Verifikation bleibt gültig.
_RUECKRUF_ABGLEICH_SPALTEN = (
    ("herstellercode_amtlich", "TEXT"), ("modell_amtlich", "TEXT"),
    ("veroeffentlicht_amtlich", "TEXT"), ("anzahl_de_amtlich", "INTEGER"),
    ("anzahl_weltweit_amtlich", "INTEGER"), ("abgleich_eindeutig_amtlich", "INTEGER"),
)


def _migriere_rueckruf_abgleich(conn: sqlite3.Connection) -> None:
    if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rueckruf'").fetchone():
        return
    vorhanden = {r[1] for r in conn.execute("PRAGMA table_info(rueckruf)").fetchall()}
    for name, typ in _RUECKRUF_ABGLEICH_SPALTEN:
        if name not in vorhanden:
            conn.execute(f"ALTER TABLE rueckruf ADD COLUMN {name} {typ}")
    conn.commit()


def _migriere_geltung_spalten(conn: sqlite3.Connection) -> None:
    """AF-10/12: ergaenzt die optionalen Spalten von `motorvariante_geltung` auf einer bereits
    angelegten Tabelle (additiv, idempotent, keine Zeile wird veraendert)."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='motorvariante_geltung'").fetchone():
        return
    vorhanden = {r[1] for r in conn.execute("PRAGMA table_info(motorvariante_geltung)")}
    # GAS-1: `verbrauch_bezug` (worauf sich ein Verbrauchswert eines Gasfahrzeugs bezieht).
    for name in ("antriebsgas", "verbrauch_einheit", "verbrauch_zyklus", "kraftstoff_hinweis",
                 "verbrauch_bezug"):
        if name not in vorhanden:
            conn.execute(f"ALTER TABLE motorvariante_geltung ADD COLUMN {name} TEXT")


def _migriere_verification(conn: sqlite3.Connection) -> None:
    """Vertrauensstufen je Fakt (additiv, idempotent, ohne Datenschreiben).

    Legt ausschließlich die Spalte `verification` an. Es wird KEINE Zeile befüllt:
    ein fehlender Eintrag gilt in app/verification.py als `unverified`, und genau
    das ist für die bestehenden Daten die ehrliche Aussage. Ein Massenschreiben
    über 421 Baureihen würde nur eine Verifikation vortäuschen, die nie
    stattgefunden hat.

    Format (JSON-Objekt je Baureihe), Beispiel:
        {"generation": {"status": "verified", "source": "...", "date": "2026-08-18"},
         "chassis_codes": {"status": "reviewed"}}
    """
    br_existiert = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='baureihe'"
    ).fetchone()
    if not br_existiert:
        return
    spalten = {r[1] for r in conn.execute("PRAGMA table_info(baureihe)").fetchall()}
    if "verification" not in spalten:
        conn.execute("ALTER TABLE baureihe ADD COLUMN verification TEXT")
        log.info("Spalte baureihe.verification angelegt (alle Werte NULL = unverified).")


def _migriere_chassis_codes(conn: sqlite3.Connection) -> None:
    """Zuordnung Chassiscode -> Karosserie je Baureihenfamilie (additiv, idempotent).

    Ein `generation`-Feld wie "G20/G21" fasst zwei Werkscodes zusammen, die sich nur
    in der Karosserie unterscheiden. Diese Spalte hält die geprüfte Auflösung, damit
    der Marktvergleich aus "Limousine" auf G20 und aus "Touring" auf G21 schließen
    kann.

    Zwei bewusste Entscheidungen:

    1. `generation` bleibt UNVERÄNDERT. Der String ist Teil des Lookup-Schlüssels
       (`get_baureihe(marke, modell, generation)`) — ihn umzuschreiben würde die
       Fahrzeugerkennung brechen.
    2. Gefüllt wird ausschließlich aus der explizit verifizierten Liste in
       app/chassis_codes.py, nicht aus einer Ableitungsregel. Begründung dort.

    Der Seed läuft genau einmal (Marker in `schema_migrations`), damit spätere
    manuelle Korrekturen an einzelnen Baureihen nicht bei jedem App-Start wieder
    überschrieben werden. Bestehende Zeilen werden nie gelöscht; gesetzt wird nur
    die neue Spalte, und auch die nur, wenn sie noch leer ist.
    """
    from app.chassis_codes import SEED_MARKER, VERIFIZIERTE_CHASSIS_CODES

    br_existiert = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='baureihe'"
    ).fetchone()
    if not br_existiert:
        return

    spalten = {r[1] for r in conn.execute("PRAGMA table_info(baureihe)").fetchall()}
    if "chassis_codes" not in spalten:
        conn.execute("ALTER TABLE baureihe ADD COLUMN chassis_codes TEXT")

    if conn.execute("SELECT 1 FROM schema_migrations WHERE name=?", (SEED_MARKER,)).fetchone():
        return

    gesetzt, fehlend = 0, []
    for baureihe_id, mapping in VERIFIZIERTE_CHASSIS_CODES.items():
        treffer = conn.execute("SELECT chassis_codes FROM baureihe WHERE id=?",
                               (baureihe_id,)).fetchone()
        if treffer is None:
            fehlend.append(baureihe_id)
            continue
        if treffer[0]:                      # bereits gepflegt -> nicht überschreiben
            continue
        conn.execute("UPDATE baureihe SET chassis_codes=? WHERE id=?",
                     (json.dumps(mapping, ensure_ascii=False), baureihe_id))
        gesetzt += 1
    conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (SEED_MARKER,))
    log.info("chassis_codes-Seed: %d Baureihen gesetzt, %d nicht gefunden (%s).",
             gesetzt, len(fehlend), fehlend or "-")


_ABGLEICH_SPALTEN_NAMEN = ("herstellercode_amtlich", "modell_amtlich", "veroeffentlicht_amtlich",
                           "anzahl_de_amtlich", "anzahl_weltweit_amtlich", "abgleich_eindeutig_amtlich")


def _abgleich_select(conn: sqlite3.Connection) -> str:
    """', <Abgleichsspalten>' fuer SELECTs auf `rueckruf` -- nur die Spalten, die es in DIESER
    Datenbank gibt. Eine (noch) nicht migrierte DB bleibt damit voll lesbar; fehlende Spalten
    erscheinen als NULL ('keine Merkmale' -> kein strukturierter Abgleich)."""
    vorhanden = {r[1] for r in conn.execute("PRAGMA table_info(rueckruf)").fetchall()}
    return "".join(f", {s}" if s in vorhanden else f", NULL AS {s}" for s in _ABGLEICH_SPALTEN_NAMEN)

_RUECKRUF_SPALTEN = ("id", "baureihe_id", "datum", "betroffene_baujahre", "mangel",
                    "abhilfe", "kba_referenz", "eingrenzung_amtlich",
                    "prod_von_amtlich", "prod_bis_amtlich")


def _migriere_rueckruf_canonical(conn: sqlite3.Connection) -> None:
    """RC-W6: `rueckruf.baureihe_id` NULLABLE machen + `canonical_make`/
    `canonical_nameplate` ergaenzen — fuer amtliche KBA-Rueckrufe OHNE
    ENFAL-Baureihen-Katalogeintrag (app/kba_canonical_import.py).

    SQLite kennt kein `ALTER TABLE ... ALTER COLUMN ... DROP NOT NULL` —
    einzig moeglicher Weg ist ein Tabellen-Neubau. Diese Funktion macht das
    TRANSAKTIONAL, mit Row-Count- und FK-Integritaetspruefung VOR dem Commit:
    weicht irgendetwas ab, wird zurueckgerollt, die alte Tabelle bleibt
    unveraendert stehen, und die Funktion wirft (kein stilles Weiterlaufen
    mit einem halb migrierten Schema).

    Idempotent: eine bereits migrierte Tabelle (baureihe_id nullable UND
    beide neuen Spalten vorhanden — z.B. eine frisch aus db/schema.sql
    angelegte DB, die das neue Schema direkt mitbringt) wird nicht erneut
    angefasst.

    Bewusst NICHT in `_migrate_schema` selbst: die anderen Migrationen dort
    sind additive `ALTER TABLE ADD COLUMN`-Aufrufe ohne eigenes Risiko; diese
    hier ist ein Tabellen-Rebuild und braucht eine eigene, von der
    vorangehenden Transaktion getrennte Commit-Grenze (siehe Aufrufer).
    """
    existiert = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rueckruf'").fetchone()
    if not existiert:
        return
    cols = {r[1]: r for r in conn.execute("PRAGMA table_info(rueckruf)").fetchall()}
    # PRAGMA table_info Zeile: (cid, name, type, notnull, dflt_value, pk)
    baureihe_id_nullable = cols["baureihe_id"][3] == 0
    hat_canonical_spalten = "canonical_make" in cols and "canonical_nameplate" in cols
    if baureihe_id_nullable and hat_canonical_spalten:
        return

    vorher = conn.execute("SELECT COUNT(*) FROM rueckruf").fetchone()[0]
    log.info("RC-W6-Migration: baue Tabelle 'rueckruf' neu (baureihe_id nullable, "
             "canonical_make/canonical_nameplate ergaenzt), %d Bestandszeilen ...", vorher)
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE rueckruf_rcw6_neu (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                baureihe_id         TEXT REFERENCES baureihe(id) ON DELETE CASCADE,
                datum               TEXT,
                betroffene_baujahre TEXT,
                mangel              TEXT NOT NULL,
                abhilfe             TEXT,
                kba_referenz        TEXT,
                eingrenzung_amtlich TEXT,
                prod_von_amtlich    INTEGER,
                prod_bis_amtlich    INTEGER,
                canonical_make      TEXT,
                canonical_nameplate TEXT,
                CHECK (baureihe_id IS NOT NULL
                       OR (canonical_make IS NOT NULL AND canonical_nameplate IS NOT NULL))
            )
        """)
        # Bereits per ALTER TABLE vorhandene canonical-Spalten (teilmigrierter
        # Zwischenzustand) mitnehmen statt zu verlieren; sonst NULL (Bestand).
        if "canonical_make" in cols:
            select_cols = list(_RUECKRUF_SPALTEN) + ["canonical_make", "canonical_nameplate"]
        else:
            select_cols = list(_RUECKRUF_SPALTEN) + ["NULL", "NULL"]
        spalten_sql = ", ".join(_RUECKRUF_SPALTEN) + ", canonical_make, canonical_nameplate"
        auswahl_sql = ", ".join(select_cols)
        conn.execute(f"INSERT INTO rueckruf_rcw6_neu ({spalten_sql}) "
                    f"SELECT {auswahl_sql} FROM rueckruf")
        nachher = conn.execute("SELECT COUNT(*) FROM rueckruf_rcw6_neu").fetchone()[0]
        if nachher != vorher:
            raise RuntimeError(
                f"RC-W6-Migration: Zeilenzahl weicht ab ({vorher} vorher, "
                f"{nachher} in der neuen Tabelle) — Abbruch ohne Swap.")
        alte_refs = {r[0] for r in conn.execute(
            "SELECT kba_referenz FROM rueckruf WHERE kba_referenz IS NOT NULL")}
        neue_refs = {r[0] for r in conn.execute(
            "SELECT kba_referenz FROM rueckruf_rcw6_neu WHERE kba_referenz IS NOT NULL")}
        if alte_refs != neue_refs:
            raise RuntimeError("RC-W6-Migration: KBA-Referenzen vor/nach Rebuild weichen ab.")
        alte_links = {(r[0], r[1]) for r in conn.execute(
            "SELECT id, baureihe_id FROM rueckruf")}
        neue_links = {(r[0], r[1]) for r in conn.execute(
            "SELECT id, baureihe_id FROM rueckruf_rcw6_neu")}
        if alte_links != neue_links:
            raise RuntimeError("RC-W6-Migration: Baureihe-Verknuepfungen (id, baureihe_id) "
                               "vor/nach Rebuild weichen ab.")
        conn.execute("DROP TABLE rueckruf")
        conn.execute("ALTER TABLE rueckruf_rcw6_neu RENAME TO rueckruf")
        fk_fehler = conn.execute("PRAGMA foreign_key_check(rueckruf)").fetchall()
        if fk_fehler:
            raise RuntimeError(f"RC-W6-Migration: FK-Integritaet verletzt: {fk_fehler}")
        conn.execute("COMMIT")
        log.info("RC-W6-Migration erfolgreich: 'rueckruf' neu aufgebaut, "
                 "%d Zeilen unveraendert erhalten.", vorher)
    except Exception:
        conn.execute("ROLLBACK")
        log.exception("RC-W6-Migration fehlgeschlagen — 'rueckruf' bleibt UNVERAENDERT "
                      "(alte Tabelle), App startet trotzdem mit altem Schema.")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def ensure_tables() -> None:
    """Erstellt beim App-Start alle Tabellen (idempotent, CREATE IF NOT EXISTS).
    Loggt den exakten DB-Pfad — so ist immer nachvollziehbar, welche Datei geöffnet wird."""
    db_path = str(DB_PATH)
    log.info("=== DB_PATH (aktiv): %s ===", db_path)
    print(f"[DB] Aktiver Pfad: {db_path}")   # auch ohne Log-Config sichtbar

    # Schritt 1: Schema via executescript (eigene Connection, danach schließen)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(_SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()

    # Schritt 1b: FAHRZEUG-Schema (db/schema.sql).
    #
    # Es steht bewusst in einer eigenen Datei und wurde bisher nur vom manuellen
    # `python db/init_db.py` angewendet — ein frisch deployter Server hatte damit
    # ueberhaupt keine Fahrzeugtabellen. Die Datei benutzt durchgehend
    # CREATE TABLE/INDEX IF NOT EXISTS und ist auf einer bestehenden Datenbank
    # ein No-Op.
    #
    # Die Position ist wichtig: VOR `_migrate_schema`, weil das gleich darauf
    # `baureihe.verification` per ALTER TABLE ergaenzt und die Tabelle dafuer
    # existieren muss.
    conn1b = sqlite3.connect(db_path)
    try:
        from app.fahrzeug_seed import ensure_fahrzeug_schema
        ensure_fahrzeug_schema(conn1b)
    except Exception:
        log.exception("Fahrzeug-Schema konnte nicht angelegt werden — App startet trotzdem.")
    finally:
        conn1b.close()

    # Schritt 2: Spalten-Migration + Seed in FRISCHER Connection (vermeidet sqlite3-Modul-Bug
    # nach executescript, bei dem DDL-Statements in derselben Connection ignoriert werden)
    conn2 = sqlite3.connect(db_path)
    try:
        _migrate_schema(conn2)
        _seed_poster(conn2)
        _seed_ebook(conn2)
        tables = sorted(
            r[0] for r in conn2.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        )
        log.info("DB-Tabellen nach ensure_tables(): %s", tables)
        print(f"[DB] Tabellen: {tables}")
    finally:
        conn2.close()

    # Schritt 3: versionierte DATENmigrationen (app/data_migrations.py).
    #
    # Getrennt von den Schema-/Seed-Schritten oben und in EIGENER Connection, weil
    # sie eine eigene Transaktion mit eigener Integritaetspruefung fuehren und im
    # Fehlerfall vollstaendig zurueckrollen muessen, ohne die Schema-Arbeit
    # anzufassen. `foreign_keys=ON` ist Voraussetzung: der Cleanup verlaesst sich
    # auf CASCADE beim Loeschen ganzer Baureihen.
    #
    # Laeuft genau einmal pro Datenbank (Marker in `schema_migrations`) — nicht pro
    # Request. Auf einer frischen, leeren DB sind alle Schritte wirkungslos.
    # Ein Abbruch wird geloggt und laesst die App trotzdem starten (siehe Modulkopf
    # von app/data_migrations.py).
    conn3 = sqlite3.connect(db_path)
    try:
        conn3.execute("PRAGMA foreign_keys=ON")
        # Schritt 2b: kanonischer FAHRZEUG-SEED — nur wenn der Bestand leer ist.
        # Auf einer bestehenden Datenbank passiert hier garantiert nichts
        # (siehe app/fahrzeug_seed.py). Er laeuft NACH `_migrate_schema`, weil
        # der Seed die dort ergaenzte Spalte `baureihe.verification` mitliefert,
        # und VOR den Datenmigrationen, damit deren Korrekturen auf einem
        # vorhandenen Bestand greifen koennen.
        from app.fahrzeug_seed import seed_fahrzeugdaten
        seed_fahrzeugdaten(conn3)
        from app.data_migrations import run_data_migrations
        run_data_migrations(conn3)
    except Exception:
        log.exception("Datenmigrationen konnten nicht ausgefuehrt werden — App startet "
                      "trotzdem, Daten bleiben unveraendert.")
    finally:
        conn3.close()


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    # WAL: mehrere gleichzeitige Leser + ein Schreiber, statt sich gegenseitig zu blockieren.
    # busy_timeout: bei kurzzeitiger Schreibsperre (paralleler Request) automatisch retry
    # statt sofortigem "database is locked" — wichtig bei vielen gleichzeitigen Nutzern.
    # Beide PRAGMAs sind idempotent (kein Effekt wenn bereits gesetzt).
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _parse_json_field(value: str | None) -> list:
    if value is None:
        return []
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return [value]


def _parse_json_dict(value: str | None) -> dict:
    """JSON-Objektfeld -> dict. Alles Unerwartete ergibt {} (nie einen Teil-Treffer),
    damit eine beschädigte Zelle keine halbe Zuordnung liefert."""
    if not value:
        return {}
    try:
        geladen = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return {}
    return geladen if isinstance(geladen, dict) else {}


def get_baureihe(marke: str, modell: str, generation: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM baureihe WHERE marke=? AND modell=? AND generation=?",
            (marke, modell, generation),
        ).fetchone()

        if row is None:
            return None

        result = dict(row)
        baureihe_id = result["id"]

        result["karosserie"] = _parse_json_field(result.get("karosserie"))
        # Zuordnung Chassiscode -> Karosserie als DICT (nicht als Liste wie die
        # übrigen JSON-Felder). Fehlt die Spalte oder ist sie leer, bleibt {} —
        # der Aufrufer leitet dann keine Generation ab.
        result["chassis_codes"] = _parse_json_dict(result.get("chassis_codes"))

        result["ausstattungslinien"] = [
            dict(r) for r in conn.execute(
                "SELECT name,typ,optische_merkmale,abgrenzung FROM ausstattungslinie WHERE baureihe_id=?",
                (baureihe_id,),
            ).fetchall()
        ]

        # VERIFICATION-PILOT: `id` und `baureihe_id` kommen additiv mit, weil beide
        # in den Fingerprint der Einzelfakt-Verifikation eingehen
        # (app/fakt_verifikation.py). `annotiere` haengt danach `_verifikation`
        # und `_trust` an jeden Fakt — `app/evidence.py` entscheidet damit PRO
        # FAKT statt pro Kategorie.
        # `sichtbare_fakten` entfernt anschliessend die als `rejected` widerlegten
        # Fakten. Das passiert HIER und nur hier: alle Konsumenten — Evidence,
        # Kaufaktionen, Key Findings, LLM-DB-Kontext, Chat-Kontext, Floor und der
        # Fahrzeug-Endpunkt — lesen ueber `get_baureihe`, es gibt also keine zweite
        # Leseroute, die die Sperre umgehen koennte.
        result["schwachstellen_baureihe"] = sichtbare_fakten(
            annotiere_fakten(conn, "schwachstelle_baureihe", [
            dict(r) for r in conn.execute(
                "SELECT id,baureihe_id,bauteil,beschreibung,betroffene_baujahre,schweregrad "
                "FROM schwachstelle_baureihe WHERE baureihe_id=?",
                (baureihe_id,),
            ).fetchall()
        ]))

        # KAUFCHECK-RC1: zusaetzlich zur Sperre widerlegter Fakten nur BELEGTE
        # Rueckrufe (amtliche Referenz oder Einzelverifikation). Hier, am einzigen
        # Lesepunkt, damit kein Konsument die Sperre umgehen kann. Lokaler Import:
        # recall_filter importiert seinerseits aus diesem Modul.
        from app.recall_filter import nur_belegte_rueckrufe
        # Root-Cause-Audit RC-2/RC-3: `eingrenzung_amtlich`/`prod_von_amtlich`/
        # `prod_bis_amtlich` MIT auswählen — sonst sieht `recall_filter.
        # rueckruf_scope()` den amtlichen Rohtext zur Laufzeit nie, egal wie
        # vollständig Import und Backfill ihn gespeichert haben. Das ist der
        # EINZIGE Laufzeit-Lesepunkt für `baureihe["rueckrufe"]`.
        _alle_rueckrufe = sichtbare_fakten(annotiere_fakten(conn, "rueckruf", [
            dict(r) for r in conn.execute(
                "SELECT id,baureihe_id,datum,betroffene_baujahre,mangel,abhilfe,kba_referenz,"
                "eingrenzung_amtlich,prod_von_amtlich,prod_bis_amtlich"
                f"{_abgleich_select(conn)} "
                "FROM rueckruf WHERE baureihe_id=?",
                (baureihe_id,),
            ).fetchall()
        ]))
        result["rueckrufe"] = nur_belegte_rueckrufe(_alle_rueckrufe, marke=result.get("marke"))
        # Die gesperrten Rueckrufe werden NICHT angezeigt, aber dem Bericht-
        # Validator bekannt gemacht: erwaehnt ein Modell sie trotzdem (etwa aus
        # eigenem Vorwissen), entfernt app/report_validator.py die Aussage.
        _sichtbar = {id(r) for r in result["rueckrufe"]}
        result["rueckrufe_gesperrt"] = [r for r in _alle_rueckrufe if id(r) not in _sichtbar]

        result["quellen"] = [
            dict(r) for r in conn.execute(
                "SELECT quelle,url,abrufdatum FROM quelle WHERE baureihe_id=?",
                (baureihe_id,),
            ).fetchall()
        ]

        motoren_rows = conn.execute(
            "SELECT * FROM motorvariante WHERE baureihe_id=?",
            (baureihe_id,),
        ).fetchall()

        # Schwachstellen/Wartung für ALLE Motorvarianten dieser Baureihe in je EINER
        # Abfrage statt 2 Abfragen PRO Motor (vorher z.B. 16 Extra-Queries bei 8
        # Motorvarianten) — gleiche Daten, nur in Python nach variante_id gruppiert.
        variante_ids = [m["variante_id"] for m in motoren_rows]
        schwachstellen_by_variante: dict[str, list[dict]] = {}
        wartung_by_variante: dict[str, list[dict]] = {}
        if variante_ids:
            platzhalter = ",".join("?" * len(variante_ids))
            # VERIFICATION-PILOT: `id` kommt additiv mit, und `variante_id` bleibt
            # im Dict stehen (frueher: `pop`) — beide gehen in den Fingerprint der
            # Einzelfakt-Verifikation ein. Die Gruppierung nutzt den Wert weiterhin,
            # entfernt ihn aber nicht mehr aus dem Fakt.
            motorprobleme_roh, wartung_roh = [], []
            for r in conn.execute(
                f"SELECT id,variante_id,bauteil,beschreibung,baujahre,kosten_ca "
                f"FROM schwachstelle_motor WHERE variante_id IN ({platzhalter})",
                variante_ids,
            ).fetchall():
                motorprobleme_roh.append(dict(r))
            for r in conn.execute(
                f"SELECT id,variante_id,bauteil,intervall,hinweis "
                f"FROM kritische_wartung WHERE variante_id IN ({platzhalter})",
                variante_ids,
            ).fetchall():
                wartung_roh.append(dict(r))
            for d in sichtbare_fakten(
                    annotiere_fakten(conn, "schwachstelle_motor", motorprobleme_roh)):
                schwachstellen_by_variante.setdefault(d["variante_id"], []).append(d)
            for d in sichtbare_fakten(
                    annotiere_fakten(conn, "kritische_wartung", wartung_roh)):
                wartung_by_variante.setdefault(d["variante_id"], []).append(d)

        # Belegte Bauzeit-Grenzen je Variante (motorvariante_geltung, optional). Ohne Zeile
        # oder ohne Tabelle: keine Angabe (None), also keinerlei neue Annahme.
        geltung_by_variante: dict[str, tuple] = {}
        # GAS-1: dieselbe Zeile traegt Gasantrieb, Verbrauchseinheit/-zyklus/-bezug und den Anzeigetext.
        # Fehlen die additiven Spalten (aelterer Stand), bleiben sie None — keine Annahme.
        gas_by_variante: dict[str, dict] = {}
        gas_spalten = ("antriebsgas", "verbrauch_einheit", "verbrauch_zyklus", "kraftstoff_hinweis",
                       "verbrauch_bezug")
        if variante_ids:
            try:
                for r in conn.execute(
                        f"SELECT variante_id, bauzeit_von, bauzeit_bis FROM motorvariante_geltung "
                        f"WHERE variante_id IN ({platzhalter})", variante_ids).fetchall():
                    geltung_by_variante[r[0]] = (r[1], r[2])
            except sqlite3.OperationalError:
                pass
            try:
                vorhanden = {r[1] for r in conn.execute("PRAGMA table_info(motorvariante_geltung)")}
                spalten = [s for s in gas_spalten if s in vorhanden]
                if spalten:
                    for r in conn.execute(
                            f"SELECT variante_id, {', '.join(spalten)} FROM motorvariante_geltung "
                            f"WHERE variante_id IN ({platzhalter})", variante_ids).fetchall():
                        gas_by_variante[r[0]] = dict(zip(spalten, r[1:]))
            except sqlite3.OperationalError:
                pass

        motoren = []
        for m in motoren_rows:
            motor = dict(m)
            motor["motor_bauzeit_von"], motor["motor_bauzeit_bis"] = geltung_by_variante.get(
                motor["variante_id"], (None, None))
            gas = gas_by_variante.get(motor["variante_id"], {})
            for s in gas_spalten:
                motor[s] = gas.get(s)
            motor["getriebe"] = _parse_json_field(motor.get("getriebe"))
            motor["schwachstellen_motor"] = schwachstellen_by_variante.get(motor["variante_id"], [])
            motor["kritische_wartung"] = wartung_by_variante.get(motor["variante_id"], [])
            motoren.append(motor)

        result["motoren"] = motoren
        return result


def search_baureihen(query_marke: str | None = None, query_modell: str | None = None) -> list[dict]:
    """Suche für Chat-Endpunkt: gibt kompakte Übersicht zurück."""
    with get_conn() as conn:
        sql = "SELECT id,marke,modell,generation,bauzeitraum_von,bauzeitraum_bis,segment FROM baureihe WHERE 1=1"
        params: list = []
        if query_marke:
            sql += " AND LOWER(marke)=LOWER(?)"
            params.append(query_marke)
        if query_modell:
            sql += " AND LOWER(modell)=LOWER(?)"
            params.append(query_modell)
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


# ── Kurzlebiger In-Memory-Cache für Referenzdaten (Performance) ─────────────────
# Fahrzeugerkennung (Chat: llm._suche_baureihen_in_text, Kauf-/Verkaufscheck:
# car_lookup.find_baureihe) liest bei JEDER Anfrage die KOMPLETTE baureihe- und
# motorvariante-Tabelle, um lokal (in Python) zu matchen/scoren. Bei Mehrfahrzeug-
# Nachrichten (mehrere Text-Segmente) passierte das sogar mehrfach PRO Request.
# Diese Tabellen ändern sich nur über die Admin-Oberfläche (selten, nie während
# eines normalen Chat-/Check-Requests) — ein kurzes TTL von 60s spart die
# wiederholten Full-Table-Scans + Connection-Overhead, ohne dass Nutzer je einen
# veralteten Stand sehen (Admin-Schreibvorgänge rufen zusätzlich sofort
# invalidate_referenzdaten_cache() auf, siehe app/routers/admin.py).
_REF_CACHE_TTL_S = 60.0
_ref_cache: dict[str, tuple[float, list[dict]]] = {}


def _cached_alle(key: str, sql: str) -> list[dict]:
    now = time.monotonic()
    eintrag = _ref_cache.get(key)
    if eintrag is not None and (now - eintrag[0]) < _REF_CACHE_TTL_S:
        return eintrag[1]
    with get_conn() as conn:
        daten = [dict(r) for r in conn.execute(sql).fetchall()]
    _ref_cache[key] = (now, daten)
    return daten


def get_alle_baureihen_kurz() -> list[dict]:
    """id,marke,modell,generation,bauzeitraum_von,bauzeitraum_bis,karosserie für ALLE
    Baureihen — gecacht (siehe oben). Enthält die Spalten der bisherigen Direktabfragen
    in llm._suche_baureihen_in_text() und car_lookup.find_baureihe(); `karosserie` kam
    additiv hinzu, weil die Variantenerkennung (marktvergleich._variantenvokabular)
    einwortige Variantenphrasen gegen die real vorkommenden Karosseriewerte prüft.
    Der Wert bleibt hier der ROHE JSON-Text der Spalte."""
    return _cached_alle(
        "baureihen",
        "SELECT id,marke,modell,generation,bauzeitraum_von,bauzeitraum_bis,karosserie,"
        "verification FROM baureihe",
    )


def get_alle_motorvarianten_kurz() -> list[dict]:
    """baureihe_id,bezeichnung,motorcode für ALLE Motorvarianten — gecacht (siehe oben)."""
    return _cached_alle(
        "motorvarianten",
        "SELECT baureihe_id, bezeichnung, motorcode FROM motorvariante",
    )


def get_rueckruf_referenzen_kurz() -> list[dict]:
    """kba_referenz + marke für ALLE Rückrufe mit befüllter Referenz — gecacht
    (siehe oben). Grundlage der KBA-Referenz-Plausibilitätsprüfung
    (app/recall_filter.py): prüft, ob dieselbe Referenznummer bei UNTERSCHIEDLICHEN
    Herstellern auftaucht — eine amtliche KBA-Aktionsnummer ist je Aktion eindeutig
    und sollte markenübergreifend nicht kollidieren. Bewusst eine eigene, schlanke
    Abfrage statt die volle `rueckruf`-Tabelle zu laden."""
    return _cached_alle(
        "rueckruf_referenzen",
        "SELECT r.kba_referenz, b.marke FROM rueckruf r JOIN baureihe b ON b.id = r.baureihe_id "
        "WHERE r.kba_referenz IS NOT NULL AND TRIM(r.kba_referenz) <> ''",
    )


def get_alle_review_fallback_kurz() -> list[dict]:
    """Alle `kba_rueckruf_review`-Zeilen mit einer NICHT-leeren
    `fallback_baureihen`-Liste — gecacht (siehe oben, gleiches Muster).

    Match-Staerke + sicherer Ambiguitaets-Fallback (Audi-A4-B9-Root-Cause-
    Fund): die GRUNDLAGE fuer `app.recall_ambiguity_fallback`. Bewusst eine
    eigene, schlanke Abfrage statt der vollen Review-Tabelle (die auch
    tausende rein-administrative Zeilen ohne Fallback-Eignung enthaelt) —
    dieselbe Begruendung wie bei `get_rueckruf_referenzen_kurz` oben."""
    return _cached_alle(
        "review_fallback",
        "SELECT kba_referenz, klasse, marke, modell, mangel, produktionszeitraum, "
        "eingrenzung_amtlich, fallback_baureihen FROM kba_rueckruf_review "
        "WHERE fallback_baureihen IS NOT NULL AND fallback_baureihen <> '[]'",
    )


def get_alle_rueckruf_referenzen_mit_baureihe() -> list[dict]:
    """kba_referenz + baureihe_id für ALLE Rückrufe mit befüllter Referenz — gecacht
    (siehe oben, gleiches Muster wie `get_rueckruf_referenzen_kurz`).

    Release-Hardening ("Recall Freshness"): Grundlage für
    `app/kba_recall_refresh.py` — der generische, NIEMALS während eines
    KaufChecks aufgerufene Abgleich, welche amtlichen Referenzen bereits
    bekannt sind. `baureihe_id` statt `marke`, weil `import_kandidaten`
    (app/kba_import_kandidaten.py) Abdeckung PRO PAAR (Referenz, Baureihe)
    prüft, nicht nur pro Referenz."""
    return _cached_alle(
        "rueckruf_referenzen_baureihe",
        "SELECT kba_referenz, baureihe_id FROM rueckruf "
        "WHERE kba_referenz IS NOT NULL AND TRIM(kba_referenz) <> ''",
    )


def get_alle_rueckrufe_fuer_sync() -> list[dict]:
    """ALLE Spalten von `rueckruf`, für ALLE Zeilen (auch ohne Referenz) —
    UNGECACHT, bewusst keine `_cached_alle`-Hülle.

    Release-Hardening ("Recall Freshness", Root Cause 1): Grundlage für den
    Inhalts-Abgleich in `app/kba_recall_refresh.py` (erkennt geänderten
    amtlichen Mangel-/Abhilfetext auf bereits importierten Paaren). Läuft
    ausschließlich im Wartungskommando, nie im Request-Pfad — die 60s-TTL-
    Cache-Verzögerung der anderen `get_alle_*`-Funktionen wäre hier falsch:
    ein `--apply`-Lauf muss innerhalb desselben Prozesses sofort den eigenen
    Schreibstand sehen (Idempotenz-Test: zweimal hintereinander anwenden)."""
    with get_conn() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, baureihe_id, datum, betroffene_baujahre, mangel, abhilfe, "
            "kba_referenz, eingrenzung_amtlich, prod_von_amtlich, prod_bis_amtlich, "
            f"canonical_make{_abgleich_select(conn)} "
            "FROM rueckruf").fetchall()]


def get_alle_rueckrufe_canonical_bestand() -> set[tuple[str, str, str]]:
    """RC-W6: (normalisierte KBA-Referenz, canonical_make, canonical_nameplate)
    JEDER bereits vorhandenen canonical-only Zeile (`baureihe_id IS NULL`).

    Grundlage fuer die Idempotenz von `app.kba_canonical_import.
    canonical_kandidaten()` — ein bereits importiertes Paar wird nicht
    erneut als Kandidat vorgeschlagen. UNGECACHT, aus demselben Grund wie
    `get_alle_rueckrufe_fuer_sync()`: ein `--apply`-Lauf muss den eigenen,
    gerade erst geschriebenen Stand sofort sehen."""
    from app.kba_reconciliation import normalisiere_referenz
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT kba_referenz, canonical_make, canonical_nameplate FROM rueckruf "
            "WHERE baureihe_id IS NULL").fetchall()
    return {(normalisiere_referenz(r["kba_referenz"]), r["canonical_make"], r["canonical_nameplate"])
            for r in rows}


def insert_rueckruf_canonical(conn, zeile: dict) -> int:
    """RC-W6: fuegt EINE canonical-only `rueckruf`-Zeile ein (baureihe_id
    NULL, canonical_make/canonical_nameplate gesetzt — siehe
    `app.kba_canonical_import.zeile_fuer_insert`). Erwartet eine bereits
    offene Transaktion (wie jede andere Schreibfunktion dieses Projekts,
    vgl. `app/db_writer.py`); committet NICHT selbst. Gibt die neue
    `rueckruf.id` zurueck."""
    cur = conn.execute(
        "INSERT INTO rueckruf (baureihe_id,datum,betroffene_baujahre,mangel,abhilfe,"
        "kba_referenz,eingrenzung_amtlich,prod_von_amtlich,prod_bis_amtlich,"
        "canonical_make,canonical_nameplate) VALUES (NULL,?,?,?,?,?,?,?,?,?,?)",
        (zeile["datum"], zeile["betroffene_baujahre"], zeile["mangel"], zeile["abhilfe"],
         zeile["kba_referenz"], zeile["eingrenzung_amtlich"], zeile["prod_von_amtlich"],
         zeile["prod_bis_amtlich"], zeile["canonical_make"], zeile["canonical_nameplate"]))
    return cur.lastrowid


def get_rueckrufe_canonical_fuer_identity(canonical_make: str, nameplate_kandidaten: set[str],
                                          baujahr: int | None) -> list[dict]:
    """RC-W6: canonical-only KBA-Kandidaten fuer EXAKT diese Marke + eines der
    gegebenen Nameplate-Tokens, zeitlich gefiltert gegen `baujahr`.

    NUR der Lesepfad — der Aufrufer MUSS vorher `app.kba_canonical_trust.
    kba_lookup_vertrauen()` auf KBA_LOOKUP_ALLOWED geprueft haben (diese
    Funktion kennt die Identitaet selbst nicht und erzwingt das Trust-Gate
    deshalb nicht erneut). `canonical_make` MUSS bereits ueber
    `kba_marke()` normalisiert sein (derselbe Namensraum wie die beim
    Import gespeicherten Werte).

    Dieselbe Verifikations-/Sperr-Pipeline wie `get_baureihe()`
    (`annotiere_fakten` + `sichtbare_fakten` + `recall_filter.
    nur_belegte_rueckrufe`) — EIN Lesepfad, EINE Wahrheit, keine zweite
    Trust-Policy fuer canonical-only Zeilen."""
    from app.recall_filter import nur_belegte_rueckrufe
    if not nameplate_kandidaten:
        return []
    platzhalter = ",".join("?" for _ in nameplate_kandidaten)
    with get_conn() as conn:
        rows = [dict(r) for r in conn.execute(
            f"SELECT id,baureihe_id,datum,betroffene_baujahre,mangel,abhilfe,kba_referenz,"
            f"eingrenzung_amtlich,prod_von_amtlich,prod_bis_amtlich,canonical_make,"
            f"canonical_nameplate{_abgleich_select(conn)} FROM rueckruf WHERE baureihe_id IS NULL "
            f"AND canonical_make=? AND canonical_nameplate IN ({platzhalter}) "
            # Veroeffentlichungsdatum != Produktionszeitraum (Abschnitt 7 des
            # Audits): gefiltert wird AUSSCHLIESSLICH gegen das amtliche
            # Produktionsfenster, nie gegen `datum`.
            f"AND (prod_von_amtlich IS NULL OR ? IS NULL OR prod_von_amtlich<=?) "
            f"AND (prod_bis_amtlich IS NULL OR ? IS NULL OR prod_bis_amtlich>=?)",
            (canonical_make, *sorted(nameplate_kandidaten), baujahr, baujahr, baujahr, baujahr),
        ).fetchall()]
        rows = annotiere_fakten(conn, "rueckruf", rows)
    rows = sichtbare_fakten(rows)
    return nur_belegte_rueckrufe(rows, marke=canonical_make)


def invalidate_referenzdaten_cache() -> None:
    """Nach Admin-Schreibvorgängen (neue/geänderte Baureihe) aufrufen, damit die
    Fahrzeugerkennung sofort den aktuellen Stand sieht statt bis zu 60s zu warten."""
    _ref_cache.clear()
