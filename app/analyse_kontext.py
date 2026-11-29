"""Kontext für Rückfragen zu einem gespeicherten Check (CHAT-1, Punkt 5).

Der Rückfrage-Chat sieht NUR, was dieser Builder aus dem gespeicherten Check baut. Vorher war das
`bericht` plus 9 Kurzfelder, hart auf 8.000 Zeichen von vorn gekürzt (davor schon einmal auf
60.000): Vorbehalte, Nutzerangaben und Zuordnungen, die die sichtbare Ausgabe zeigt, erreichten den
Prompt nicht, und was hinter Zeichen 8.000 stand, fehlte ohne jeden Hinweis.

Jetzt gilt:
  - EINE gemeinsame Grenze (`app.llm.ANALYSE_KONTEXT_MAX`), keine zweite stille Kopfkürzung.
  - Herkunften bleiben getrennt: Angaben des Nutzers (kein Beleg), Vorbehalte und Grenzen der
    Analyse, Bericht.
  - Vorbehalte stehen vor dem Bericht und werden zusammen mit ihren Fakten erhalten; der Bericht
    bekommt, was übrig bleibt, und wird abschnittsweise ausgewählt.
  - Was nicht hineinpasst, wird unter "NICHT IM KONTEXT" benannt — der Assistent darf daraus nie
    schließen, der vollständige Bericht enthalte es nicht.

Der Builder liest nur bereits gespeicherte Felder; die Check-Produzenten bleiben unverändert.
"""
from __future__ import annotations

import json
import re
from typing import Any

# Obergrenzen je Block (Zeichen). Sie sorgen dafuer, dass der Bericht nicht von Vorbehalten
# verdraengt wird und umgekehrt nicht alle Vorbehalte vom Bericht.
_CAP_VORBEHALTE = 1500
_CAP_NUTZER = 900
_CAP_HINWEISE = 1600      # Kauf: Rueckruf-/Risikohinweise mit Beleglage
_CAP_WARTUNG = 2600       # Kauf: Wartung je Bauteil (Taetigkeit, Intervalle, Bedingungen, Marktvorbehalt zusammen)
_CAP_PLAN = 5600          # Verkauf (Plan-Layout): Obergrenze fuer den sichtbaren Verkaufsplan (der Freitext-Bericht
                          # wird dort nicht uebergeben); tatsaechlich gilt der noch freie Platz unter der Gesamtgrenze
_CAP_KEYFINDINGS = 700
_MIN_BERICHT = 1200       # darunter wird der Bericht nur noch als Abschnittsliste gefuehrt

_STATUS_TEXT = {
    "completed_high": "abgeschlossen mit belastbarer Marktdatenbasis",
    "completed_medium": "abgeschlossen mit eingeschränkter Marktdatenbasis",
    "completed_no_market": "abgeschlossen OHNE belastbaren Marktpreis (keine Preisangabe belegt)",
    "research_failed": "Recherche fehlgeschlagen",
}

_KURZFASSUNG = (
    ("empfehlung_anzeige", "Empfehlung"),
    ("empfehlung", "Empfehlung (Rohwert)"),
    ("preis_bewertung", "Preisbewertung"),
    ("marktpreis_min", "Marktpreis von (EUR)"),
    ("marktpreis_max", "Marktpreis bis (EUR)"),
    ("empfohlener_preis", "Empfohlener Preis (EUR)"),
    ("schnellverkaufs_preis", "Schnellverkaufspreis (EUR)"),
    ("maximal_preis", "Maximalpreis (EUR)"),
)

_NUTZER_KEYS_LANG = {"inserat_text", "beschreibung", "inserat_titel", "tuning", "vorschaeden"}
# Geldbetraege der Eingabe sind Wunsch oder Inseratsangabe des Nutzers, kein Marktpreis und kein Beleg.
_NUTZER_PREIS_KEYS = {
    "preis_vorstellung": "Preisvorstellung des Nutzers, kein Marktpreis",
    "preis_untergrenze": "Preisuntergrenze des Nutzers, kein Marktpreis",
    "preis": "Preis laut Inserat/Nutzer, kein Marktpreis",
}
_NUTZER_KEYS_SKIP = {"lauf_id", "bild_base64"}


def _js_wahr(v: Any) -> bool:
    """JavaScript-Wahrheitswert: das Frontend entscheidet mit `Boolean(result.verkaufsplan)` ueber das Layout."""
    if v is None or v is False or v == "":
        return False
    if isinstance(v, (int, float)) and not isinstance(v, bool) and (v == 0 or v != v):
        return False
    return True


def plan_layout(typ: str, e: dict) -> bool:
    """True, wenn die Ergebnisansicht des VerkaufChecks das PLAN-Layout zeigt (VerkaufsCheckView.tsx: `hatPlan =
    Boolean(result.verkaufsplan)`). Dort wird der Freitext `bericht` NICHT gerendert, ebenso nicht die Preiskarten,
    Key Findings und Insight-Begruendungen des Alt-Layouts. Ein Fehlschlag der Recherche zeigt dagegen die
    Fehlerkarte mit dem `bericht`-Text (kein Plan-Layout)."""
    return typ == "verkauf" and e.get("research_status") != "research_failed" and _js_wahr(e.get("verkaufsplan"))


def _kurz(text: Any, n: int) -> str:
    t = " ".join(str(text).split())
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _kurz_markiert(text: Any, n: int) -> str:
    """Wie `_kurz`, aber eine Kuerzung ist ausdruecklich benannt (keine scheinbar vollstaendige Teilregel)."""
    t = " ".join(str(text).split())
    return t if len(t) <= n else t[: n - 14].rstrip() + " […gekürzt]"


def _skalar(v: Any) -> bool:
    return isinstance(v, (str, int, float, bool))


def _block(zeilen: list[str], cap: int, name: str, nicht: list[str]) -> list[str]:
    """Nimmt Zeilen, solange `cap` reicht; Ausgelassenes wird gezaehlt und gemeldet."""
    out: list[str] = []
    used = 0
    for i, z in enumerate(zeilen):
        if used + len(z) + 1 > cap:
            rest = len(zeilen) - i
            nicht.append(f"{rest} weitere Einträge aus „{name}“")
            break
        out.append(z)
        used += len(z) + 1
    return out


# ── Blöcke ───────────────────────────────────────────────────────────────────

_ALT_PREISFELDER = {"preis_bewertung", "marktpreis_min", "marktpreis_max", "empfohlener_preis",
                    "schnellverkaufs_preis", "maximal_preis"}


def _kopf(typ: str, e: dict, im_plan_layout: bool = False) -> list[str]:
    z = [f"Art der Analyse: {'Kaufcheck' if typ == 'kauf' else 'Verkaufscheck'}"]
    for key, titel in _KURZFASSUNG:
        if im_plan_layout and key in _ALT_PREISFELDER:
            continue                      # in der Plan-Ansicht nicht sichtbar (nur die Marktaussage des Plans)
        v = e.get(key)
        if v in (None, "", []) or not _skalar(v):
            continue
        if key == "empfehlung" and e.get("empfehlung_anzeige"):
            continue
        z.append(f"{titel}: {v}")
    status = e.get("research_status")
    if status:
        z.append(f"Recherchestatus: {_STATUS_TEXT.get(status, status)}")
    return z


def _vorbehalte(typ: str, e: dict) -> list[str]:
    z: list[str] = []
    if e.get("vertrauen") or e.get("quelle"):
        z.append(f"Herkunft der Analyse: {e.get('quelle') or 'unbekannt'}; "
                 f"Vertrauensstufe der Analyse: {e.get('vertrauen') or 'unbekannt'}.")
    for key in ("empfehlung_hinweis",):
        if e.get(key):
            z.append(_kurz(e[key], 400))
    luecke = e.get("technik_datenluecke")
    if luecke:
        z.append("Datenlücken Technik: " + _kurz("; ".join(map(str, luecke)) if isinstance(luecke, list) else luecke, 350))
    ident = e.get("identitaet_aufloesung")
    if isinstance(ident, dict):
        fehlt = ident.get("fehlend") or []
        z.append(f"Fahrzeugidentität: Stufe {ident.get('stufe')}"
                 + (f"; nicht bestätigt: {', '.join(map(str, fehlt))}" if fehlt else "") + ".")
    hu = e.get("hu_pruefung")
    if isinstance(hu, dict) and hu.get("hinweis"):
        z.append("HU: " + _kurz(hu["hinweis"], 250))
    if typ == "verkauf":
        plan = e.get("verkaufsplan") if isinstance(e.get("verkaufsplan"), dict) else {}
        fz = plan.get("fahrzeug") if isinstance(plan.get("fahrzeug"), dict) else {}
        for h in (fz.get("hinweise") or [])[:3]:
            z.append("Fahrzeug: " + _kurz(h, 250))
        if fz and fz.get("belastbar") is False:
            z.append("Fahrzeugzuordnung: nicht belastbar bestätigt.")
        markt = plan.get("markt") if isinstance(plan.get("markt"), dict) else {}
        for k in ("orientierung", "dauer"):
            m = markt.get(k)
            if isinstance(m, dict) and m.get("text"):
                z.append(f"Markt ({k}, Status {m.get('status')}): {_kurz(m['text'], 250)}"
                         + (f" {_kurz(m['hinweis'], 160)}" if m.get("hinweis") else ""))
    return z


def _nutzerangaben(eingabe: dict | None) -> list[str]:
    if not isinstance(eingabe, dict):
        return []
    z: list[str] = []
    for k, v in eingabe.items():
        if k in _NUTZER_KEYS_SKIP or v in (None, "", [], {}):
            continue
        if _skalar(v):
            zusatz = f" ({_NUTZER_PREIS_KEYS[k]})" if k in _NUTZER_PREIS_KEYS else ""
            z.append(f"{k}: {_kurz(v, 300 if k in _NUTZER_KEYS_LANG else 120)}{zusatz}")
        elif isinstance(v, list) and all(_skalar(x) for x in v):
            z.append(f"{k}: {_kurz(', '.join(map(str, v)), 200)}")
    return z


# Echte Wartungskategorien der Insights (evidence.py): "wartung" (kritischer Wartungspunkt der Datenbank) und
# "web_wartung" (quellengebundener Web-Fakt). Eine kurzbegruendung allein macht ein Insight NICHT zur Wartung.
_WARTUNG_KATEGORIEN = ("wartung", "web_wartung")
_TAETIGKEIT = {"pruefen": "Prüfung", "ersetzen": "Wechsel"}
_HERKUNFT = {"verified": "geprüfter Datenbankeintrag",
             "unverified_db": "gemeldeter Hinweis der Datenbank, nicht geprüft", "web": "Webquelle"}


def _kurzform_aus_hinweis(h: dict) -> str | None:
    """Strukturierte Kurzform eines Wartungshinweises (Taetigkeit, Erst-/Folgeintervall, Vorbehalte). Dieselbe
    Funktion wie in der Kundenausgabe (kaufaktionen.wartung_kurzbegruendung); ohne Kurzform None."""
    try:
        from app.kaufaktionen import wartung_kurzbegruendung
        from app.models import Wartungshinweis
        return wartung_kurzbegruendung(Wartungshinweis.model_validate(h))
    except Exception:  # noqa: BLE001  (aelterer/unvollstaendiger Datensatz: dann fehlt die Kurzform, nichts wird erraten)
        return None


def _norm(x: Any) -> str:
    return " ".join(str(x or "").split()).casefold()


def _wartung_eintrag(i: dict | None, h: dict | None) -> tuple[str, str, tuple[str, str]]:
    """EIN Eintrag je Wartungspunkt: Bauteil, Taetigkeit und Intervalle (Kurzform), Bedingungen und Vorbehalte
    stehen in EINEM Text. Fehlende Angaben bleiben unbekannt; eine Taetigkeit wird nie ergaenzt oder aus einem
    Quellenintervall geraten. Dritter Rueckgabewert: Inhaltsschluessel (Bauteil, Text) fuer die Zusammenfuehrung."""
    bauteil = (i or {}).get("bauteil") or (h or {}).get("bauteil") or (i or {}).get("titel") or "Wartungspunkt"
    kurz = (i or {}).get("kurzbegruendung") or (_kurzform_aus_hinweis(h) if h else None)
    if kurz:
        text = " ".join(str(kurz).split())
    elif (h or {}).get("intervall_kurz"):
        text = " ".join(str(h["intervall_kurz"]).split())          # enthaelt die Taetigkeit bereits
    else:
        taet = _TAETIGKEIT.get((i or {}).get("taetigkeit") or (h or {}).get("taetigkeit") or "")
        quelle_text = (i or {}).get("beschreibung") or (h or {}).get("intervall_text") or ""
        text = (f"{taet}: " if taet else "Tätigkeit im Check nicht angegeben (unbekannt). ") + " ".join(str(quelle_text).split())
    meta = []
    if i:
        if i.get("trust"):
            meta.append("Herkunft: " + _HERKUNFT.get(i["trust"], str(i["trust"])))
        if i.get("confidence"):
            meta.append(f"Datenqualität {i['confidence']}")
    elif h and h.get("herkunft"):
        meta.append("Herkunft: " + {"web_wartung": "Webquelle", "db_wartung": "Fahrzeugdatenbank"}.get(h["herkunft"], str(h["herkunft"])))
    return bauteil, f"{bauteil}: {text}" + (f" ({'; '.join(meta)})" if meta else ""), (_norm(bauteil), _norm(text))


def _wartung_eintraege(e: dict) -> list[tuple[str, str]]:
    """Wartungspunkte aus den Insights (echte Wartungskategorien) und den strukturierten Wartungshinweisen.

    Eine evidence_id bezeichnet einen BELEG, nicht zwingend eine einzelne Arbeit: unter einer ID koennen mehrere
    Bauteile, Taetigkeiten (Pruefung/Wechsel) oder abweichende Intervalle/Bedingungen haengen. Deshalb entscheidet
    der INHALT (Bauteil und Text der Kurzform), nicht die ID, ob zwei Eintraege dasselbe sind. Nur inhaltsgleiche
    Eintraege (z. B. Insight und ergaenzender Hinweis desselben Punkts) werden zusammengefuehrt; alles andere,
    auch Widersprueche, bleibt als eigener Eintrag erhalten. Die ID dient nur dazu, einem Insight OHNE eigene
    Kurzform den Hinweis DESSELBEN Bauteils zuzuordnen."""
    insights = [i for i in (e.get("insights") or []) if isinstance(i, dict) and i.get("kategorie") in _WARTUNG_KATEGORIEN]
    lk = e.get("laufleistungskontext")
    hinweise = [h for h in ((lk or {}).get("wartungshinweise") or []) if isinstance(h, dict)] if isinstance(lk, dict) else []
    je_id: dict[Any, list[dict]] = {}
    for h in hinweise:
        if h.get("evidence_id"):
            je_id.setdefault(h["evidence_id"], []).append(h)
    out: list[tuple[str, str]] = []
    gesehen: set[tuple[str, str]] = set()

    def _aufnehmen(eintrag: tuple[str, str, tuple[str, str]]) -> None:
        if eintrag[2] not in gesehen:
            gesehen.add(eintrag[2])
            out.append((eintrag[0], eintrag[1]))

    for i in insights:
        h = None
        if not i.get("kurzbegruendung"):
            bt = _norm(i.get("bauteil") or i.get("titel"))
            h = next((x for x in je_id.get(i.get("id"), []) if _norm(x.get("bauteil")) == bt), None)
        _aufnehmen(_wartung_eintrag(i, h))
    for h in hinweise:
        _aufnehmen(_wartung_eintrag(None, h))
    return out


def _block_eintraege(eintraege: list[tuple[str, str]], cap: int, name: str, nicht: list[str]) -> list[str]:
    """Ganze Eintraege bis `cap`; was nicht mehr ganz hineinpasst, wird NAMENTLICH als ausgelassen benannt und
    nie teilweise uebernommen (keine Taetigkeit ohne ihren Vorbehalt, keine Erstregel ohne Folgeregel)."""
    out: list[str] = []
    used = 0
    for titel, text in eintraege:
        if used + len(text) + 1 <= cap:
            out.append(text)
            used += len(text) + 1
        else:
            nicht.append(f"{name} „{titel}“ (vollständiger Eintrag passt nicht mehr, nicht teilweise übernommen)")
    return out


def _hinweise_kauf(e: dict) -> list[str]:
    """Rückruf- und Risikohinweise MIT ihrer Beleglage (trust/applicability/confidence). Wartung: `_wartung_eintraege`."""
    z: list[str] = []
    rang = {"rueckruf": 1, "motorproblem": 2, "schwachstelle": 3}
    insights = [i for i in (e.get("insights") or []) if isinstance(i, dict) and i.get("kategorie") in rang]
    insights.sort(key=lambda i: rang[i["kategorie"]])
    for i in insights:
        meta = [f"Datenqualität {i.get('confidence')}"]
        if i.get("trust"):
            meta.append("Herkunft: " + {"verified": "geprüfter Datenbankeintrag",
                                         "unverified_db": "gemeldeter Hinweis der Datenbank, nicht geprüft",
                                         "web": "Webquelle"}.get(i["trust"], str(i["trust"])))
        if i.get("applicability"):
            meta.append(f"Anwendbarkeit {i['applicability']} (kein Nachweis für dieses einzelne Fahrzeug)")
        z.append(f"[{i['kategorie']}] {i.get('titel')}: {_kurz_markiert(i.get('beschreibung', ''), 700 if i['kategorie'] == 'wartung' else 300)} ({'; '.join(meta)})"
                 + (f" Einfluss: {_kurz(i['einfluss'], 140)}" if i.get("einfluss") else ""))
    return z


def _eur(v: Any) -> str:
    try:
        return f"{int(v):,}".replace(",", ".") + " €"
    except (TypeError, ValueError):
        return str(v)


def _plan_verkauf(e: dict) -> list[tuple[str, str]]:
    """Der in der Ergebnisansicht SICHTBARE Verkaufsplan als ganze Eintraege (Titel, Text), in Prioritaetsreihenfolge.
    Marktaussage und Fahrzeugvorbehalte stehen in `_vorbehalte`. Eingabewerte (Preisvorstellung, Untergrenze) bleiben
    Angaben des Nutzers. Ein Eintrag, der nicht mehr passt, wird benannt ausgelassen (`_block_eintraege`)."""
    plan = e.get("verkaufsplan") if isinstance(e.get("verkaufsplan"), dict) else {}
    z: list[tuple[str, str]] = []

    def add(titel: str, text: str) -> None:
        z.append((titel, text))

    fz = plan.get("fahrzeug") if isinstance(plan.get("fahrzeug"), dict) else {}
    for zeile in (fz.get("zeilen") or []):
        if isinstance(zeile, dict) and zeile.get("label"):
            add(f"Fahrzeug – {zeile['label']}", f"Fahrzeug – {zeile.get('label')}: {zeile.get('wert')} (Herkunft: {zeile.get('quelle')})")
    st = plan.get("strategie")
    if isinstance(st, dict) and (st.get("label") or st.get("schritte")):
        schritte = " ".join(str(x) for x in (st.get("schritte") or []) if isinstance(x, str))
        angabe = "" if st.get("angegeben") else " (kein Verkaufsziel angegeben, Standardstrategie)"
        add("Strategie", f"Strategie – {st.get('label')}{angabe}: {_kurz(schritte, 320)}")
    vh = plan.get("verhandlung") if isinstance(plan.get("verhandlung"), dict) else {}
    pr = vh.get("preise") if isinstance(vh.get("preise"), dict) else {}
    if pr.get("preisvorstellung_eur") or pr.get("untergrenze_eur"):
        teile = []
        if pr.get("preisvorstellung_eur"):
            teile.append(f"Preisvorstellung des Nutzers {_eur(pr['preisvorstellung_eur'])}")
        if pr.get("untergrenze_eur"):
            teile.append(f"Untergrenze des Nutzers {_eur(pr['untergrenze_eur'])}")
        if pr.get("spielraum_eur") is not None:
            teile.append(f"Spielraum {_eur(pr['spielraum_eur'])}")
        add("Verhandlung – Preise", "Verhandlung – Preise (Angaben des Nutzers, kein Marktpreis): " + "; ".join(teile)
            + ("." if not pr.get("hinweise") else ". " + " ".join(_kurz(h, 160) for h in pr["hinweise"][:2])))
    for item in plan.get("vorbereitung") or []:
        if isinstance(item, dict) and item.get("massnahme"):
            add(f"Vorbereitung – {item['massnahme']}",
                f"Vorbereitung ({item.get('kategorie')}) – {item['massnahme']}: {_kurz(item.get('begruendung', ''), 200)}")
    for k in ("wertminderer", "werttreiber"):
        for item in plan.get(k) or []:
            if isinstance(item, dict) and item.get("titel"):
                add(f"{k} – {item['titel']}", f"{k} – {item['titel']}: {_kurz(item.get('text', ''), 200)}")
    ph = plan.get("pruefhinweise")
    if isinstance(ph, dict):
        for k in ("schwachstellen", "rueckrufe"):
            for item in ph.get(k) or []:
                if isinstance(item, dict) and item.get("titel"):
                    add(f"Prüfhinweis – {item['titel']}", f"Prüfhinweis ({k}) – {item['titel']}: {_kurz(item.get('text', ''), 200)}")
        if ph.get("hinweis"):
            add("Prüfhinweis", "Prüfhinweis: " + _kurz(ph["hinweis"], 200))
    for d in plan.get("dokumente") or []:
        if isinstance(d, dict) and d.get("dokument"):
            add(f"Dokument – {d['dokument']}", f"Dokument: {d['dokument']}")
    for item in vh.get("argumente") or []:
        if isinstance(item, dict) and item.get("einwand"):
            add(f"Verhandlung – {item['einwand']}", f"Verhandlung – {item['einwand']}: {_kurz(item.get('antwort', ''), 420)}")
    ins = plan.get("inserat")
    if isinstance(ins, dict) and ins.get("kurzbeschreibung"):
        add("Inseratsentwurf", "Inseratsentwurf des Plans (Kurzbeschreibung): " + _kurz(ins["kurzbeschreibung"], 420))
    opt = e.get("inserat_optimierung")
    if isinstance(opt, dict) and (opt.get("titel") or opt.get("beschreibung")):
        add("Optimierte Inseratsversion",
            f"Optimierte Inseratsversion (sichtbar, vom Nutzer erzeugt): {_kurz(opt.get('titel', ''), 120)} – {_kurz(opt.get('beschreibung', ''), 500)}")
    if isinstance(fairness := vh.get("fairness"), str) and fairness:
        add("Verhandlung – Fairness", "Verhandlung – Fairness: " + _kurz(fairness, 200))
    pl = plan.get("plattformen")
    if isinstance(pl, dict) and pl.get("hinweis"):
        kan = ", ".join(str(k.get("kanal")) for k in (pl.get("kanaele") or []) if isinstance(k, dict) and k.get("kanal"))
        add("Plattformen", f"Plattformen ({kan}): " + _kurz(pl["hinweis"], 200))
    ub = plan.get("uebergabe")
    if isinstance(ub, dict) and ub.get("hinweis"):
        add("Übergabe", "Übergabe: " + _kurz(ub["hinweis"], 160))
    for item in plan.get("naechste_schritte") or []:
        if isinstance(item, str):
            add("Nächster Schritt – " + item[:40], "Nächster Schritt: " + _kurz(item, 200))
        elif isinstance(item, dict) and (item.get("titel") or item.get("text")):
            add("Nächster Schritt – " + str(item.get("titel", ""))[:40],
                "Nächster Schritt: " + _kurz(f"{item.get('titel', '')} {item.get('text', '')}", 220))
    return z


def _keyfindings(e: dict) -> list[str]:
    z = []
    for k in e.get("key_findings") or []:
        if isinstance(k, dict) and k.get("titel"):
            z.append(f"{k['titel']}: {_kurz(k.get('beschreibung', ''), 220)}")
    return z


# ── Bericht, abschnittsweise ──────────────────────────────────────────────────

_PRIO = ("kaufempfehlung|verkauf|empfehlung", "risik|hinweis|wartung|rückruf", "preis|markt", "inserat", "")


def _bericht_abschnitte(bericht: str) -> tuple[str, list[tuple[str, str]]]:
    teile = re.split(r"(?m)^(?=## )", bericht)
    vorspann = ""
    abschnitte: list[tuple[str, str]] = []
    for t in teile:
        if t.startswith("## "):
            titel = t.splitlines()[0][3:].strip()
            abschnitte.append((titel, t.rstrip()))
        else:
            vorspann += t
    return vorspann.strip(), abschnitte


def _prio(titel: str) -> int:
    for i, muster in enumerate(_PRIO[:-1]):
        if re.search(muster, titel, re.IGNORECASE):
            return i
    return len(_PRIO) - 1


# Relevanz eines Eintrags fuer die Auswahl bei Platzmangel: Vorbehalte, Herkunftsangaben, Intervalle.
# ACHTUNG: Das entscheidet nur, WELCHE Eintraege bei Platzmangel Vorrang haben. Dass ein Eintrag vollstaendig
# bleibt (Taetigkeit, Erst-/Folgeregel, Bedingungen, Vorbehalte), garantiert die BLOCKSTRUKTUR, nicht die Liste.
_VORBEHALT_RE = re.compile(
    r"vorbehalt|nicht bestätigt|ungeklärt|unbekannt|voraussetzung|geltung|laut quelle|einsatzbedingung|"
    r"deine angabe|laut inserat|laut verkäufer|kein beleg|nicht belegt|ungeprüft|nicht geprüft|"
    r"intervall|prüfung|wechsel|bedingung|nur teilweise|teilweise vorhanden|unklar|danach|erstprüfung|folge|"
    r"\d[\d.]*\s*(?:km|jahr|monat)",
    re.IGNORECASE,
)
# Ein Eintrag (Gruppe) beginnt mit einem Listenpunkt mit fettem Titel ("- **Antriebsriemen** ...") oder einem
# fetten Absatzanfang. Alles danach bis zur Leerzeile (Folgezeilen, eingerueckte Zeilen, schlichte Unterpunkte)
# gehoert zum selben Eintrag: Erst-/Folgeregel und Vorbehalt duerfen nicht auf Zeilen verteilt werden.
_EINTRAG_START = re.compile(r"^\s*(?:[-*•]\s+|\d+\.\s+)?\*\*")


_UEBERSCHRIFT = re.compile(r"^\s*#{3,6}\s+\S")


def _eintraege(zeilen: list[str]) -> list[list[str]]:
    """Eintraege eines Abschnitts. Eine Markdown-Ueberschrift ("### Titel") und ihr Inhalt bis zur naechsten
    Ueberschrift oder zum naechsten fetten Listenpunkt sind EIN Eintrag (auch ueber Leerzeilen hinweg); eigenstaendige
    Listenpunkte ("- **Titel** ...") bleiben getrennte Eintraege."""
    bloecke: list[list[str]] = []
    cur: list[str] = []
    in_ueberschrift = False
    for z in zeilen:
        if not z.strip():
            if cur and not in_ueberschrift:
                bloecke.append(cur)
                cur = []
            elif cur:
                cur.append(z)
            continue
        if _UEBERSCHRIFT.match(z):
            if cur:
                bloecke.append(cur)
            cur = [z]
            in_ueberschrift = True
        elif cur and _EINTRAG_START.match(z):
            bloecke.append(cur)
            cur = [z]
            in_ueberschrift = False
        else:
            cur.append(z)
    if cur:
        bloecke.append(cur)
    # Leerzeilen am Ende eines Eintrags gehoeren nicht dazu.
    return [[x for x in blk[: len(blk) - next((k for k, x in enumerate(reversed(blk)) if x.strip()), 0)]] for blk in bloecke]


def _eintrag_titel(block: list[str]) -> str:
    m = re.search(r"\*\*(.+?)\*\*", block[0])
    return (m.group(1) if m else block[0].strip())[:50]


def _vorbehalts_auszug(text: str, platz: int, titel_abschnitt: str, nicht: list[str]) -> str | None:
    """Bei Platzmangel: Ueberschrift plus GANZE Eintraege mit Relevanz. Passt ein relevanter Eintrag nicht
    mehr vollstaendig hinein, wird er NICHT teilweise uebernommen, sondern als ausgelassen benannt — eine
    scheinbar vollstaendige Teilregel gibt es nicht."""
    zeilen = text.splitlines()
    kopf = zeilen[0]
    marke = "[… Abschnitt hier auf ganze Einträge mit Vorbehalten, Intervallen oder Herkunftsangaben gekürzt]"
    rest = platz - len(kopf) - len(marke) - 4
    gew: list[str] = []
    uebrig = 0
    for blk in _eintraege(zeilen[1:]):
        txt = "\n".join(blk)
        if not _VORBEHALT_RE.search(txt):
            uebrig += 1
            continue
        if len(txt) + 1 <= rest:
            gew.append(txt)
            rest -= len(txt) + 1
        else:
            nicht.append(f"Eintrag „{_eintrag_titel(blk)}“ in „{titel_abschnitt}“ (zu lang für den Rest, nicht teilweise übernommen)")
    if uebrig:
        nicht.append(f"{uebrig} Einträge ohne Vorbehalt/Intervall in „{titel_abschnitt}“")
    if not gew:
        return None
    return "\n".join([kopf, *gew, marke])


def _bericht_auswahl(bericht: str, platz: int, nicht: list[str]) -> list[str]:
    vorspann, abschnitte = _bericht_abschnitte(bericht)
    out: list[str] = []
    rest = platz
    if vorspann:
        # Absatzweise, nie mitten in einem Eintrag.
        absaetze = [a for a in re.split(r"\n\s*\n", vorspann) if a.strip()]
        gew: list[str] = []
        used = 0
        for ab in absaetze:
            if used + len(ab) + 2 > 900:
                nicht.append("Rest des Berichtskopfes (Titel, Datenbasis, Identitätszeilen)")
                break
            gew.append(ab)
            used += len(ab) + 2
        v = "\n\n".join(gew)
        if v:
            out.append(v)
            rest -= len(v) + 2
    gewaehlt: dict[int, str] = {}
    teilweise: set[int] = set()
    # Abschnitte mit Relevanz zuerst, dann nach Titelrang, dann in Berichtsreihenfolge.
    reihenfolge = sorted(range(len(abschnitte)),
                         key=lambda i: (0 if _VORBEHALT_RE.search(abschnitte[i][1]) else 1,
                                        _prio(abschnitte[i][0]), i))
    for idx in reihenfolge:
        titel, text = abschnitte[idx]
        if len(text) + 2 <= rest:
            gewaehlt[idx] = text
            rest -= len(text) + 2
        elif rest > 300:
            auszug = _vorbehalts_auszug(text, rest, titel, nicht)
            if auszug:
                gewaehlt[idx] = auszug
                teilweise.add(idx)
                rest -= len(auszug) + 2
    for idx in range(len(abschnitte)):
        if idx in gewaehlt:
            out.append(gewaehlt[idx])
        titel = abschnitte[idx][0]
        if idx not in gewaehlt:
            nicht.append(f"Berichtsabschnitt „{titel}“")
        elif idx in teilweise:
            nicht.append(f"übrige Einträge des Berichtsabschnitts „{titel}“")
    return out


# ── Zusammenbau ───────────────────────────────────────────────────────────────

def baue_analyse_kontext(typ: str, ergebnis_json: str | dict, eingabe_json: str | dict | None,
                         max_zeichen: int) -> str:
    """Baut den Kontext; leerer String, wenn nichts Verwertbares gespeichert ist."""
    def _laden(x: Any) -> dict:
        if isinstance(x, dict):
            return x
        try:
            d = json.loads(x) if x else {}
        except (json.JSONDecodeError, TypeError):
            return {}
        return d if isinstance(d, dict) else {}

    e = _laden(ergebnis_json)
    eingabe = _laden(eingabe_json)
    nicht: list[str] = []
    im_plan = plan_layout(typ, e)
    kopf = _kopf(typ, e, im_plan)
    bericht = e.get("bericht") if isinstance(e.get("bericht"), str) else ""
    if im_plan:
        # Plan-Layout: der Freitext-Bericht wird in der Ergebnisansicht nicht angezeigt und ist NICHT Grundlage.
        bericht = ""
    plan_inhalt = im_plan and isinstance(e.get("verkaufsplan"), dict) and bool(e.get("verkaufsplan"))
    if not bericht.strip() and len(kopf) <= 1 and not eingabe and not plan_inhalt:
        return ""
    if typ == "verkauf":
        if im_plan:
            kopf.append("Grundlage dieser Rückfragen: der sichtbare VERKAUFSPLAN dieses Checks (Ergebnisansicht). Ein "
                        "Freitext-Bericht des Checks wird dem Nutzer nicht angezeigt und liegt hier nicht vor; nichts "
                        "daraus ist Grundlage.")
            if not plan_inhalt:
                kopf.append("Der Verkaufsplan dieses Checks ist leer oder nicht lesbar: dazu ist keine Aussage möglich.")
        else:
            kopf.append("Grundlage dieser Rückfragen: der Freitext-BERICHT dieses Checks (Ergebnisansicht, ohne Verkaufsplan).")

    # Bloecke in Prioritaetsreihenfolge. essential = wird nie fuer den Bericht geopfert.
    bloecke: list[tuple[str, str, list[str], bool]] = [("kopf", "KURZFASSUNG DER ANALYSE", kopf, True)]
    v = _block(_vorbehalte(typ, e), _CAP_VORBEHALTE, "Vorbehalte und Grenzen", nicht)
    if v:
        bloecke.append(("vorbehalte", "VORBEHALTE UND GRENZEN DER ANALYSE (bleiben bei jeder Wiedergabe erhalten)", v, True))
    n = _block(_nutzerangaben(eingabe), _CAP_NUTZER, "Angaben des Nutzers", nicht)
    if n:
        bloecke.append(("nutzer", "ANGABEN DES NUTZERS (vom Nutzer eingegeben oder aus seinem Inserat; KEIN Beleg)", n, True))
    if typ == "kauf":
        w = _block_eintraege(_wartung_eintraege(e), _CAP_WARTUNG, "Wartung", nicht)
        if w:
            bloecke.append(("wartung", "WARTUNG JE BAUTEIL (Tätigkeit, Intervalle, Bedingungen und Vorbehalte gehören zusammen)", w, True))
        h = _block(_hinweise_kauf(e), _CAP_HINWEISE, "Rückruf- und Risikohinweise", nicht)
        if h:
            bloecke.append(("hinweise", "RÜCKRUF- UND RISIKOHINWEISE MIT BELEGLAGE", h, False))
    else:
        # Plan-Layout: der Plan bekommt den Platz, den die uebrigen Bloecke freilassen (Gesamtgrenze unveraendert),
        # abzueglich Ueberschrift und Auslassungsliste. Kein Platz fuer einen Bericht noetig (er wird nicht uebergeben).
        frei = max_zeichen - len("\n\n".join(f"### {t}\n" + "\n".join(zl) for _k, t, zl, _e in bloecke)) - 120 - 760
        p = (_block_eintraege(_plan_verkauf(e), max(0, min(_CAP_PLAN, frei)), "Verkaufsplan", nicht) if im_plan else [])
        if p:
            bloecke.append(("plan", "SICHTBARER VERKAUFSPLAN (Herkunft je Angabe)", p, True))
    # Kernerkenntnisse sind im Plan-Layout nicht sichtbar (nur im Alt-Layout und im KaufCheck).
    k = [] if im_plan else _block(_keyfindings(e), _CAP_KEYFINDINGS, "Kernerkenntnisse", nicht)
    if k:
        bloecke.append(("kernerkenntnisse", "KERNERKENNTNISSE", k, False))

    def _rendern(blk) -> str:
        return "\n\n".join(f"### {t}\n" + "\n".join(zl) for _k, t, zl, _e in blk)

    # Reicht der Platz fuer einen Mindestbericht nicht, werden die nicht wesentlichen Bloecke (von hinten) benannt
    # und weggelassen, statt den Bericht oder einen wesentlichen Block zu kappen.
    while (len(_rendern(bloecke)) > max_zeichen - _MIN_BERICHT
           and any(not ess for _k, _t, _z, ess in bloecke)):
        idx = max(i for i, b in enumerate(bloecke) if not b[3])
        nicht.append(f"Block „{bloecke[idx][1].split(' (')[0]}“ (Platz)")
        bloecke.pop(idx)
    fix = _rendern(bloecke)

    BERICHT_KOPF = "\n\n### BERICHT (Auswahl der Abschnitte)\n"
    NICHT_KOPF = ("\n\n### NICHT IM KONTEXT (hier nicht sichtbar, aber im vollständigen Bericht des Nutzers "
                  "möglicherweise vorhanden)\n")

    def _zusammenbau(bericht_teile: list[str], nicht_liste: list[str]) -> str:
        o = fix
        if bericht_teile:
            o += BERICHT_KOPF + "\n\n".join(bericht_teile)
        if nicht_liste:
            o += NICHT_KOPF + _kurz("; ".join(nicht_liste), 600)
        return o

    out = _zusammenbau([], nicht)
    if bericht.strip():
        # Exakte Rechnung: alle tatsaechlich ausgegebenen Ueberschriften, Trenner und die Auslassungsliste zaehlen mit.
        # Die Auswahl wird so lange mit kleinerem Platz wiederholt, bis das Ergebnis die Grenze einhaelt.
        platz = max_zeichen - len(fix) - len(BERICHT_KOPF) - len(NICHT_KOPF) - 600
        ergebnis_out = None
        for _versuch in range(8):
            if platz < _MIN_BERICHT:
                break
            n2 = list(nicht)
            teile_b = _bericht_auswahl(bericht, platz, n2)
            kandidat = _zusammenbau(teile_b, n2)
            if len(kandidat) <= max_zeichen:
                ergebnis_out = kandidat
                break
            platz -= (len(kandidat) - max_zeichen)
        if ergebnis_out is None:
            n2 = nicht + ["der gesamte Bericht (Platz durch Vorbehalte, Wartung und Angaben belegt)"]
            ergebnis_out = _zusammenbau([], n2)
        out = ergebnis_out
    elif nicht:
        out = _zusammenbau([], nicht)
    if len(out) > max_zeichen:       # darf nach der exakten Rechnung nicht mehr vorkommen; Marke statt stillem Schnitt
        out = out[: max_zeichen - 90].rstrip() + "\n[NICHT IM KONTEXT: Rest wegen Längenbegrenzung abgeschnitten.]"
    return out
