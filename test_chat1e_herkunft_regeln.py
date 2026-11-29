"""CHAT-1e: Herkunft/Berichtstreue, HU und Zusicherungen, Jargonfilter, Chat-Wortlaut.

Isoliert (Netzsperre + Temp-DB VOR den App-Imports). Provider sind Stubs: Sie belegen den ANFRAGE-Inhalt (welcher
Kontext, welche Regeln, welcher Verlauf) und die Filter-Verarbeitung, KEINE Modelltreue und nicht, dass ein
konkretes frueheres Live-Satzende behoben ist. Die urspruengliche Nutzerfrage nannte "hoechstens 150 Euro";
die rekonstruierte Frage "80 bis 150 Euro" ist NICHT wortgleich.

Ausfuehren:  python test_chat1e_herkunft_regeln.py
"""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import logging
import os
import re
import socket
import sys
import tempfile

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
_TMP = tempfile.mkdtemp(prefix="chat1e_")
os.environ["AUTO_KI_DB_PATH"] = os.path.join(_TMP, "t.db")
os.environ["AUTO_KI_CHROMA_PATH"] = os.path.join(_TMP, "chroma")
os.environ["AUTO_KI_ENV"] = "development"
BLOCKED: list[str] = []
_orig = socket.socket.connect


def _guard(self, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if host not in ("127.0.0.1", "::1", "localhost"):
        BLOCKED.append(str(host))
        raise OSError(f"NETZSPERRE {host}")
    return _orig(self, addr)


socket.socket.connect = _guard
sys.path.insert(0, ".")
logging.disable(logging.CRITICAL)
import app.database as db  # noqa: E402
db.ensure_tables()
import app.llm as llm  # noqa: E402
from app.analyse_kontext import baue_analyse_kontext  # noqa: E402

FEHLER: list[str] = []
PASS = 0
MAX = llm.ANALYSE_KONTEXT_MAX


def check(name, ok, detail=""):
    global PASS
    if ok:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FEHLER.append(name)
        print(f"  FAIL  {name}{(' — ' + detail) if detail else ''}")


print("\n[ISO]")
check("DB im Temp-Verzeichnis", os.environ["AUTO_KI_DB_PATH"].startswith(tempfile.gettempdir()))
try:
    socket.create_connection(("example.com", 80), timeout=1)
    sperre = False
except OSError as exc:
    sperre = "NETZSPERRE" in str(exc)
check("externe Verbindung wird blockiert", sperre)
BLOCKED.clear()


class _C:
    finish_reason = None


class _K:
    def __init__(self, t): self.text = t; self.candidates = [_C()]


CAP: dict = {}


class _M:
    async def generate_content_stream(self, model, contents, config):
        CAP["system"] = config.system_instruction
        CAP["contents"] = contents

        async def g():
            yield _K("ok")
        return g()


class _A: models = _M()
class _Cl: aio = _A()


llm._get_client = lambda: _Cl()
llm._vector_search = lambda q, ids, n=3: []
llm._heute = lambda: dt.date(2026, 11, 28)


async def _tav(q, count=3, exclude_domains=None, **k): return []


llm.tavily_search = _tav


async def analyse(ctx, frage, verlauf=()):
    [e async for e in llm.analyse_frage_stream(ctx, frage, list(verlauf), "verkauf")]
    return CAP["system"], CAP["contents"]


async def chat(msg, verlauf=()):
    [e async for e in llm.chat_stream(msg, list(verlauf))]
    return CAP["system"], CAP["contents"]


def ctx_von(erg, eingabe):
    return baue_analyse_kontext("verkauf", json.dumps(erg), json.dumps(eingabe), MAX)


BER = "## Verkaufsanalyse\n\nKeine ausreichend belastbare Marktpreisorientierung verfügbar."
EIN = {"marke": "Volkswagen", "modell": "Passat", "preis_vorstellung": 6900, "tuev_bis": "08/2027"}
ctx = ctx_von({"bericht": BER, "research_status": "completed_no_market"}, EIN)
ALT = [{"rolle": "user", "text": "Was kostet ein Klimaservice höchstens? Höchstens 150 Euro?"},
       {"rolle": "ki", "text": "Schätzungen im Bericht: Klimaservice 80–150 €, Lackierung 400–800 €."}]
FRAGE = "Woher stammen die 150 Euro, stehen die im Bericht?"
sp_a, ct_a = asyncio.run(analyse(ctx, FRAGE, ALT))
sp_c, ct_c = asyncio.run(chat("Woher stammen die 150 Euro?", ALT))

# ═══ 1. Herkunft und Berichtstreue ═════════════════════════════════════════════════════════════════
print("\n[1] Herkunftsfragen anhand des gekennzeichneten Kontexts")
for name, sp in (("Rückfrage", sp_a), ("Chat", sp_c)):
    check(f"{name}: Fragen und frühere Antworten sind kein Beleg dafür, dass etwas im Bericht steht",
          "sind kein Beleg dafür, dass etwas im Bericht oder in den Daten steht" in sp)
    check(f"{name}: Herkunftsfragen nur anhand des gekennzeichneten Kontexts",
          "antwortest du ausschließlich anhand des gekennzeichneten Kontexts" in sp)
    check(f"{name}: vorgegebene Formulierung 'Im vorliegenden Analysekontext ist das nicht belegt.'",
          "Im vorliegenden Analysekontext ist das nicht belegt." in sp)
    check(f"{name}: weder dem Bericht zuschreiben noch automatisch zur allgemeinen Schätzung erklären",
          "weder dem Bericht zu noch erklärst du sie von dir aus zur allgemeinen Schätzung" in sp)
    check(f"{name}: bei gekürztem Kontext bleibt offen, ob Ausgelassenes die Information enthält",
          'NICHT IM KONTEXT' in sp and "bleibt offen, ob ausgelassene Teile sie enthalten" in sp)
    check(f"{name}: frühere eigene unbelegte Zuschreibung ausdrücklich korrigieren", "korrigiere das ausdrücklich" in sp)
    check(f"{name}: echte Berichtsangaben, Nutzerpreise und gekennzeichnete Schätzungen bleiben unterscheidbar",
          "Preise des Nutzers" in sp and "als solche gekennzeichnete allgemeine Schätzungen unterscheidest du weiterhin" in sp)
check("Szenario Betrag nur in alter Antwort/Nutzerfrage: der Analysekontext enthält keinen Betrag",
      not re.search(r"\d+\s*(?:bis|[–-])?\s*\d*\s*(€|Euro)", ctx.replace("6900", "")) and "Klimaservice" not in sp_a)
check("... der Betrag steht nur im Gesprächsverlauf (gekennzeichnet) und in der Frage",
      "150 Euro" in ct_a[0]["parts"][0]["text"] and ct_a[1]["parts"][0]["text"].startswith(llm.VERLAUF_KI_PRAEFIX)
      and "80–150 €" in ct_a[1]["parts"][0]["text"] and "150 Euro" in ct_a[-1]["parts"][0]["text"])
# Echter Betrag im Bericht, Nutzerpreis, gekennzeichnete Schätzung
ctx_b = ctx_von({"bericht": BER + "\n\nKlimaservice laut Bericht: 80 bis 150 €.", "research_status": "completed_no_market"}, EIN)
check("echter Berichtsbetrag steht im Block BERICHT", "Klimaservice laut Bericht: 80 bis 150 €." in ctx_b.split("### BERICHT")[1])
check("Nutzerpreis steht getrennt als Wunsch des Nutzers, kein Marktpreis",
      "preis_vorstellung: 6900 (Preisvorstellung des Nutzers, kein Marktpreis)" in ctx_b.split("### BERICHT")[0])
check("gekennzeichnete allgemeine Schätzung bleibt über die Regel verständlich", "allgemeine Schätzung (als solche kennzeichnen, nicht im Bericht)" in sp_a)
# Gekürzter Kontext
FILL = "Füllzeile ohne weitere Aussage zum Fahrzeug. " * 6
lang = BER + "\n\n" + "\n\n".join(f"## Abschnitt {i}\n\n" + "\n".join([FILL] * 12) for i in range(8))
ctx_k = ctx_von({"bericht": lang, "research_status": "completed_no_market"}, EIN)
sp_k, _ = asyncio.run(analyse(ctx_k, "Steht ein Klimaservice im Bericht?", []))
check("gekürzter Kontext: die Auslassung ist im Kontext benannt (NICHT IM KONTEXT)", "NICHT IM KONTEXT" in ctx_k and "Abschnitt" in ctx_k.split("NICHT IM KONTEXT")[-1])
check("gekürzter Kontext: Fehlen heißt nicht 'im Gesamtbericht ausgeschlossen' (Regel im selben Request)",
      "bleibt offen, ob ausgelassene Teile sie enthalten" in sp_k and "NICHT IM KONTEXT" in sp_k)

# ═══ 2. HU und Zusicherungen ═══════════════════════════════════════════════════════════════════════
print("\n[2] Prüftermine und Zusicherungen")
for name, sp in (("Rückfrage", sp_a), ("Chat", sp_c)):
    check(f"{name}: Ablaufdatum belegt keinen kürzlich erfolgten Prüftermin",
          "belegt keinen kürzlich erfolgten Prüftermin" in sp and 'nicht "frische" oder "neue" HU' in sp)
    check(f"{name}: Ausnahme: ausdrücklich angegebener Prüftermin", "solange kein Prüftermin ausdrücklich angegeben ist" in sp)
    check(f"{name}: keine rechtliche Sicherheit/Prüfung eigener Entwürfe behaupten", 'keine rechtliche Sicherheit und keine rechtliche Prüfung (z. B. "rechtssicher")' in sp
          and "Entwürfe, keine Rechtsberatung" in sp)
    check(f"{name}: keine unbelegten Fahrzeugzusicherungen auf Wunsch", "Erfinde auf Wunsch keine Fahrzeugzusicherungen, die nicht belegt sind" in sp)
    check(f"{name}: belegte Tatsachen und Verkäuferbehauptungen mit Herkunft erlaubt", "Behauptungen des Verkäufers gibst du mit ihrer Herkunft wieder" in sp)
    check(f"{name}: kein Disclaimer in jeder Antwort", "Wiederhole diesen Hinweis nicht in jeder Antwort" in sp)
    check(f"{name}: kein pauschales Wortverbot (das Wort wird nur als Beispiel genannt, nicht gefiltert)",
          not any(p.search("Das ist rechtssicher.") for p, _ in llm._JARGON_PATTERNS))
ctx_hu = ctx_von({"bericht": BER, "research_status": "completed_no_market"}, dict(EIN, beschreibung="HU im März 2026 neu gemacht."))
check("HU-Ablaufdatum ohne Prüftermin: der Kontext enthält nur 'tuev_bis: 08/2027' (Nutzerangabe), keinen Prüftermin",
      "tuev_bis: 08/2027" in ctx and "frisch" not in ctx.lower() and "beschreibung" not in ctx)
check("ausdrücklich angegebener Prüftermin: steht als Nutzerangabe im Kontext und bleibt damit zitierbar",
      "beschreibung: HU im März 2026 neu gemacht." in ctx_hu and "tuev_bis: 08/2027" in ctx_hu)

# ═══ 3. Jargonfilter ═══════════════════════════════════════════════════════════════════════════════
print("\n[3] Jargonfilter: bedeutungserhaltend")
f = llm._scrub_jargon
check("'ist technisch ungeprüft.' wird 'ist technisch nicht geprüft.' (Satz bleibt vollständig)",
      f("Ob das ausreicht, ist technisch ungeprüft.") == "Ob das ausreicht, ist technisch nicht geprüft.")
check("Großschreibung am Satzanfang bleibt: 'Ungeprüft vorab' -> 'Nicht geprüft vorab'", f("Ungeprüft vorab.") == "Nicht geprüft vorab.")
check("Versalien: 'UNGEPRÜFT' -> 'Nicht geprüft'", f("UNGEPRÜFT") == "Nicht geprüft")
check("Endungen bleiben: 'ungeprüfte Angaben' -> 'nicht geprüfte Angaben'", f("ungeprüfte Angaben") == "nicht geprüfte Angaben")
check("Endung -en/-er/-es: 'ungeprüften' 'ungeprüfter' 'ungeprüftes'",
      f("ungeprüften") == "nicht geprüften" and f("ungeprüfter") == "nicht geprüfter" and f("ungeprüftes") == "nicht geprüftes")
check("Klammer-Kennzeichnung bleibt als Klammer erhalten: '(ungeprüft)' -> '(nicht geprüft)'", f("Turbo (ungeprüft): Ölverlust") == "Turbo (nicht geprüft): Ölverlust")
check("verneinte Aussage 'nicht ungeprüft' bleibt unverändert (keine Bedeutungsumkehr)", f("Das ist nicht ungeprüft.") == "Das ist nicht ungeprüft.")
check("verneinte Aussage 'keine ungeprüften Daten' bleibt unverändert", f("Es gibt keine ungeprüften Daten.") == "Es gibt keine ungeprüften Daten.")
check("verneinte Aussage 'ohne ungeprüfte Fakten' bleibt unverändert", f("ohne ungeprüfte Fakten") == "ohne ungeprüfte Fakten")
check("bestehende Verneinung 'nicht geprüft' bleibt unverändert", f("Das ist nicht geprüft.") == "Das ist nicht geprüft.")
check("andere Jargonmuster unverändert: 'niedriges Vertrauen' wird weiterhin entfernt, 'ganz klar' weiterhin gekürzt",
      "Vertrauen" not in f("Das hat niedriges Vertrauen.") and "ganz klar" not in f("Der Corolla ist ganz klar solide."))
check("Pseudo-Beleg '(Quelle: Allgemeines Kfz-Wissen)' wird weiterhin entfernt", "Quelle" not in f("Das gilt (Quelle: Allgemeines Kfz-Wissen)."))

# ═══ 4. Chat-Prompt: neutrale Datenbankformulierungen ═════════════════════════════════════════════════
print("\n[4] Chat-Prompt")
check("Chat-Prompt: 'geprüfte Modelldaten' ist ersetzt", "geprüfte Modelldaten" not in llm.SYSTEM_PROMPT
      and "Daten aus der Fahrzeugdatenbank nennst du direkt (mit ihrer Beleglage)" in llm.SYSTEM_PROMPT)
check("Chat-Prompt: 'kein geprüftes Profil' ist ersetzt", "geprüftes Profil" not in llm.SYSTEM_PROMPT
      and "kein Datenbankprofil" in llm.SYSTEM_PROMPT and "kein Datenbankprofil vor" in llm.SYSTEM_PROMPT)
check("tatsächlicher Prüfstatus einzelner Fakten bleibt erhalten ('geprüft' vs. 'gemeldeter Hinweis, nicht geprüft')",
      llm._beleglage({"_trust": "verified"}) == " [Beleglage: geprüft]" and "nicht geprüft" in llm._beleglage({"_trust": "unverified_db"}))
check("Regel 'Datenbank heißt nicht geprüft' bleibt", '"Aus der Datenbank" heißt NICHT "geprüft"' in sp_c)

check("keine externe Verbindung", not BLOCKED, str(BLOCKED[:3]))
print(f"\n{PASS} PASS / {len(FEHLER)} FAIL")
for f_ in FEHLER:
    print("  -", f_)
sys.exit(1 if FEHLER else 0)
