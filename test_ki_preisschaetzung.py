"""
Grobe KI-Preisschaetzung (optionale Von-bis-Spanne) in KaufCheck und VerkaufsCheck.

Echte Check-Pfade (run_kaufcheck / run_verkaufscheck), Gemini gestubbt, Tavily und
technische Recherche gestubbt. Temp-DB und Netzsperre VOR jedem App-Import. Kein
echter Provider. Die Stubs belegen nur den ABLAUF, nicht die Qualitaet echter
Gemini-Schaetzungen.

    python test_ki_preisschaetzung.py

  A  gueltige Spanne erscheint (beide Checks), mit Label und Quelle, Marktstatus bleibt
  B  genau EIN Modellaufruf je Check, keine Tavily-Aufrufe
  C  fehlende/widerspruechliche Fahrzeugdaten -> kein Block im Prompt, keine Spanne
  D  ungueltige Spannen (fehlend, <=0, vertauscht, gleich, Text, zu breit) -> None, Check laeuft
  E  Altbericht ohne Feld bleibt lesbar (Response-Modelle)
  F  der eingegebene Preis steht nicht im Schaetzpfad des Prompts und bestimmt die Spanne nicht
  G  Kaufurteil/Strategie/Marktfelder mit und ohne Spanne identisch
  H  mehrdeutige Identitaet -> keine Spanne
"""
from __future__ import annotations

import asyncio
import os
import socket
import sys
import tempfile

_HIER = os.path.dirname(os.path.abspath(__file__))
_TMP = tempfile.mkdtemp(prefix="vira_kipreis_")
os.environ["AUTO_KI_DB_PATH"] = os.path.join(_TMP, "test.db")
os.environ["AUTO_KI_CHROMA_PATH"] = os.path.join(_TMP, "chroma")
os.environ["AUTO_KI_DB_BACKUP_DIR"] = os.path.join(_TMP, "bk")
os.environ["AUTO_KI_ENV"] = "development"
os.environ["AUTO_KI_RATE_LIMIT"] = "100000/minute"
sys.path.insert(0, _HIER)

_ORIG = socket.socket.connect


def _nur_lokal(self, addr):
    host = addr[0] if isinstance(addr, tuple) else addr
    if host in ("127.0.0.1", "localhost", "::1"):
        return _ORIG(self, addr)
    raise OSError(f"NETZSPERRE: {host}")


socket.socket.connect = _nur_lokal

FEHLER: list[str] = []


def check(name, cond, detail=""):
    print(f"[{'OK' if cond else 'FEHLER'}] {name}" + (f" -- {detail}" if detail and not cond else ""))
    if not cond:
        FEHLER.append(name)


try:
    socket.create_connection(("93.184.216.34", 443), timeout=2)
    check("Netzsperre aktiv", False)
except OSError:
    check("Netzsperre aktiv", True)

import app.kaufcheck as kc                                   # noqa: E402
import app.verkaufscheck as vc                               # noqa: E402
from app import ki_preisschaetzung as kp                     # noqa: E402
from app.models import KaufCheckRequest, KaufCheckResponse, VerkaufsCheckRequest, VerkaufsCheckResponse  # noqa: E402
from app.technical_research import FixtureTechnicalResearchProvider, recherchiere_technisch  # noqa: E402

from app.database import ensure_tables                       # noqa: E402

ensure_tables()          # leeres Schema in der Temp-DB: keine Fahrzeugdaten, deterministisch

_STAT = {"gemini": 0, "tavily": 0, "prompt": "", "system": "", "calls": []}


def _gemini(antwort):
    async def gem(system, user_msg):
        _STAT["gemini"] += 1
        _STAT["calls"].append((system, user_msg))      # finaler (einziger) Modellaufruf
        _STAT["prompt"], _STAT["system"] = user_msg, system
        return dict(antwort)
    return gem


async def _tavily(*a, **k):
    _STAT["tavily"] += 1
    return []


def _gueltig(von=11_000, bis=14_500):
    return {"von_eur": von, "bis_eur": bis}


KC_BASIS = dict(marke="Testmarke", modell="Alpha", baujahr=2018, kilometerstand=95_000,
                motor="2.0 Q", kraftstoff="Benzin", leistung_ps=180, getriebe="manuell",
                preis_eur=17_900)
VK_BASIS = dict(marke="Testmarke", modell="Alpha", baujahr=2018, kilometerstand=95_000,
                motor="2.0 Q", kraftstoff="Benzin", getriebe="manuell",
                maengel=["Kratzer an der Stoßstange"])


async def lauf_kauf(llm, **kw):
    orig = (kc.recherchiere_technisch, kc.tavily_search_with_fallback, kc.call_gemini_json)
    prov = FixtureTechnicalResearchProvider({})

    async def rech(r, br, info, brg, mm, provider=None):
        return await recherchiere_technisch(r, br, info, brg, mm, provider=prov)

    kc.recherchiere_technisch, kc.tavily_search_with_fallback, kc.call_gemini_json = rech, _tavily, _gemini(llm)
    _STAT.update(gemini=0, tavily=0, calls=[])
    try:
        return await kc.run_kaufcheck(KaufCheckRequest(**{**KC_BASIS, **kw}))
    finally:
        kc.recherchiere_technisch, kc.tavily_search_with_fallback, kc.call_gemini_json = orig


async def lauf_verkauf(llm, **kw):
    orig = (vc.tavily_search_with_fallback, vc.call_gemini_json)
    vc.tavily_search_with_fallback, vc.call_gemini_json = _tavily, _gemini(llm)
    _STAT.update(gemini=0, tavily=0, calls=[])
    try:
        return await vc.run_verkaufscheck(VerkaufsCheckRequest(**{**VK_BASIS, **kw}))
    finally:
        vc.tavily_search_with_fallback, vc.call_gemini_json = orig


def kauf(llm, **kw):
    return asyncio.run(lauf_kauf(llm, **kw))


def verkauf(llm, **kw):
    return asyncio.run(lauf_verkauf(llm, **kw))


KC_LLM = {"risiko_evidence_ids": []}
VK_LLM = {"bericht": "## Bericht\nSolides Fahrzeug.", "preis_evidence_ids": [],
          "strategie_evidence_ids": [], "argument_evidence_ids": []}

# ── A/B ────────────────────────────────────────────────────────────────────────
print("\n=== A/B) gueltige Spanne, ein Modellaufruf, kein Tavily ===")
k = kauf({**KC_LLM, "ki_preisschaetzung": _gueltig()})
check("A1 KaufCheck: Spanne vorhanden", bool(k["ki_preisschaetzung"])
      and (k["ki_preisschaetzung"]["von_eur"], k["ki_preisschaetzung"]["bis_eur"]) == (11_000, 14_500), str(k["ki_preisschaetzung"]))
check("A2 KaufCheck: Label exakt", k["ki_preisschaetzung"]["label"]
      == "Grobe KI-Preisschätzung · keine externen Vergleichsinserate")
check("A3 KaufCheck: Marktstatus bleibt completed_no_market, Marktfelder leer",
      k["research_status"] == "completed_no_market" and k["marktpreis_min"] is None
      and k["marktpreis_max"] is None)
check("B1 KaufCheck: genau ein Modellaufruf, kein Tavily", _STAT["gemini"] == 1 and _STAT["tavily"] == 0,
      str(_STAT))
check("A4 KaufCheck: Block im Prompt", "KI-PREISSCHÄTZUNG" in _STAT["prompt"])
k_ersterlauf = k

v = verkauf({**VK_LLM, "ki_preisschaetzung": _gueltig(12_000, 15_000)})
check("A5 VerkaufsCheck: Spanne vorhanden", bool(v["ki_preisschaetzung"])
      and (v["ki_preisschaetzung"]["von_eur"], v["ki_preisschaetzung"]["bis_eur"]) == (12_000, 15_000))
check("A6 VerkaufsCheck: Label exakt", v["ki_preisschaetzung"]["label"] == kp.LABEL)
check("A7 VerkaufsCheck: Marktstatus bleibt completed_no_market, Marktfelder/Strategie leer",
      v["research_status"] == "completed_no_market" and v["marktpreis_min"] is None
      and v["marktpreis_max"] is None and v["empfohlener_preis"] is None
      and v["schnellverkaufs_preis"] is None and v["maximal_preis"] is None)
check("B2 VerkaufsCheck: genau ein Modellaufruf, kein Tavily", _STAT["gemini"] == 1 and _STAT["tavily"] == 0,
      str(_STAT))
check("A8 VerkaufsCheck: Block im Prompt", "KI-PREISSCHÄTZUNG" in _STAT["prompt"])
v_ersterlauf = v

# ── C ──────────────────────────────────────────────────────────────────────────
print("\n=== C) fehlende Fahrzeugdaten -> keine Spanne, Check laeuft ===")
for feld in ("kilometerstand", "baujahr", "modell"):
    k = kauf({**KC_LLM, "ki_preisschaetzung": _gueltig()}, **{feld: None})
    check(f"C1 KaufCheck ohne {feld}: keine Spanne, kein Block, Bericht vorhanden",
          k["ki_preisschaetzung"] is None and "KI-PREISSCHÄTZUNG" not in _STAT["prompt"]
          and k["research_status"] == "completed_no_market" and bool(k["bericht"]))
    v = verkauf({**VK_LLM, "ki_preisschaetzung": _gueltig()}, **{feld: None})
    check(f"C2 VerkaufsCheck ohne {feld}: keine Spanne, kein Block, Bericht vorhanden",
          v["ki_preisschaetzung"] is None and "KI-PREISSCHÄTZUNG" not in _STAT["prompt"]
          and v["research_status"] == "completed_no_market" and bool(v["bericht"]))
v = verkauf({**VK_LLM, "ki_preisschaetzung": _gueltig()}, erstzulassung="03/2015")
check("C3 Widerspruch Erstzulassung 2015 vs. Baujahr 2018: keine Spanne",
      v["ki_preisschaetzung"] is None and "KI-PREISSCHÄTZUNG" not in _STAT["prompt"])
v = verkauf({**VK_LLM, "ki_preisschaetzung": _gueltig()}, erstzulassung="03/2018")
check("C4 Erstzulassung passt zum Baujahr: Spanne moeglich", v["ki_preisschaetzung"] is not None)
k = kauf({**KC_LLM, "ki_preisschaetzung": None})
check("C5 Modell liefert null: keine Spanne, Check laeuft", k["ki_preisschaetzung"] is None and bool(k["bericht"]))
k = kauf(dict(KC_LLM))
check("C6 Modell liefert Feld gar nicht: keine Spanne", k["ki_preisschaetzung"] is None)

# ── D ──────────────────────────────────────────────────────────────────────────
print("\n=== D) ungueltige Spannen ===")
UNGUELTIG = {
    "von fehlt": {"bis_eur": 14_000},
    "bis fehlt": {"von_eur": 11_000},
    "beide null": {"von_eur": None, "bis_eur": None},
    "von null/0": {"von_eur": 0, "bis_eur": 14_000},
    "bis negativ": {"von_eur": 11_000, "bis_eur": -5},
    "vertauscht": {"von_eur": 15_000, "bis_eur": 11_000},
    "gleich": {"von_eur": 12_000, "bis_eur": 12_000},
    "Text": {"von_eur": "viel", "bis_eur": "mehr"},
    "bool": {"von_eur": True, "bis_eur": 14_000},
    "NaN": {"von_eur": float("nan"), "bis_eur": 14_000},
    "zu breit": {"von_eur": 1_000, "bis_eur": 90_000},
    "kein Objekt": [11_000, 14_000],
    "String": "11000-14000",
}
for name, roh in UNGUELTIG.items():
    check(f"D1 validiere_spanne: {name} -> None", kp.validiere_spanne(roh) is None)
for name in ("vertauscht", "von fehlt", "Text", "kein Objekt"):
    k = kauf({**KC_LLM, "ki_preisschaetzung": UNGUELTIG[name]})
    check(f"D2 KaufCheck mit '{name}': Check laeuft, keine Spanne, Status ok",
          k["ki_preisschaetzung"] is None and bool(k["bericht"]) and k["research_status"] == "completed_no_market")
    v = verkauf({**VK_LLM, "ki_preisschaetzung": UNGUELTIG[name]})
    check(f"D3 VerkaufsCheck mit '{name}': Check laeuft, keine Spanne, Status ok",
          v["ki_preisschaetzung"] is None and bool(v["bericht"]) and v["research_status"] == "completed_no_market")
for name, roh in (("beide runden auf 12000", {"von_eur": 12_010, "bis_eur": 12_040}),
                  ("49 und 50 treffen sich", {"von_eur": 11_950, "bis_eur": 12_049})):
    check(f"D5 nach dem Runden keine echte Spanne ({name}) -> None und Check laeuft",
          kp.validiere_spanne(roh) is None
          and kauf({**KC_LLM, "ki_preisschaetzung": roh})["ki_preisschaetzung"] is None)
_r = kp.validiere_spanne({"von_eur": 12_040, "bis_eur": 12_060})
check("D6 Rundung ergibt weiterhin echte Von-bis-Spanne (12.000 bis 12.100)",
      _r is not None and (_r["von_eur"], _r["bis_eur"]) == (12_000, 12_100) and _r["von_eur"] < _r["bis_eur"])
_s = [kp.validiere_spanne({"von_eur": v_, "bis_eur": v_ + d_}) for v_ in range(1_000, 30_000, 777) for d_ in (1, 49, 50, 99, 151, 400)]
check("D7 jede gelieferte Spanne hat nach dem Runden von < bis (Reihenpruefung)",
      all(x is None or x["von_eur"] < x["bis_eur"] for x in _s))
check("D4 Rundung auf 100 und ganzzahlige Floats",
      kp.validiere_spanne({"von_eur": 10_949.0, "bis_eur": 14_460}) == {
          "von_eur": 10_900, "bis_eur": 14_500, "label": kp.LABEL, "quelle": kp.QUELLE})

# ── E ──────────────────────────────────────────────────────────────────────────
print("\n=== E) Altbericht ohne Feld ===")
_k_alt = {a: b for a, b in k_ersterlauf.items() if a != "ki_preisschaetzung"}   # Altbericht: Feld fehlt
_v_alt = {a: b for a, b in v_ersterlauf.items() if a != "ki_preisschaetzung"}
try:
    alt_k = KaufCheckResponse.model_validate(_k_alt)
    check("E1 KaufCheckResponse ohne Feld gueltig, Default None", alt_k.ki_preisschaetzung is None)
except Exception as e:                                     # pragma: no cover
    check("E1 KaufCheckResponse ohne Feld gueltig", False, repr(e)[:300])
try:
    alt_v = VerkaufsCheckResponse.model_validate(_v_alt)
    check("E2 VerkaufsCheckResponse ohne Feld gueltig, Default None", alt_v.ki_preisschaetzung is None)
except Exception as e:                                     # pragma: no cover
    check("E2 VerkaufsCheckResponse ohne Feld gueltig", False, repr(e)[:300])
neu_k = KaufCheckResponse.model_validate(k_ersterlauf)
neu_v = VerkaufsCheckResponse.model_validate(v_ersterlauf)
check("E3 Antwortmodelle tragen die Spanne",
      neu_k.ki_preisschaetzung["von_eur"] == 11_000 and neu_v.ki_preisschaetzung["bis_eur"] == 15_000)

# ── F ──────────────────────────────────────────────────────────────────────────
print("\n=== F) Preise im Modellkontext: bisherige Berichtsnutzung bleibt, dann keine Spanne ===")
LEGACY_FRAGE = {**KC_LLM, "ki_preisschaetzung": _gueltig()}

# F1 KaufCheck, strukturierter Preis: Zeile entfaellt (Modell nutzt nur Evidence-IDs), Rest bleibt
base_kauf = KaufCheckRequest(**{**KC_BASIS, "preis_eur": 23_456})
alle_zeilen = [z for z in kc._format_inserat(base_kauf).split("\n") if z.strip()]
k = kauf(LEGACY_FRAGE, preis_eur=23_456)
p = _STAT["prompt"]
check("F1 KaufCheck strukturierter Preis: Spanne ja, Preiszeile nicht im finalen Prompt",
      k["ki_preisschaetzung"] is not None and "23.456" not in p and "23456" not in p
      and len(_STAT["calls"]) == 1)
check("F1b ... alle uebrigen Inseratszeilen (Fahrzeug, Zustand, Getriebe, Service ...) bleiben im Prompt",
      all(z in p for z in alle_zeilen if not z.lower().startswith("preis:")))

# F2 KaufCheck, Preis im Inseratstext (beschreibung / freitext): Preis bleibt, KEINE Spanne
for feld, text in (("beschreibung", "Top gepflegt, VB 17.900 EUR, Nichtraucher"),
                   ("beschreibung", "Preis: 18500, sofort verfuegbar"),
                   ("freitext", "Testmarke Alpha 2018, 95.000 km, 2.0 Q, 180 PS, nur 17.900,- Euro")):
    k = kauf(LEGACY_FRAGE, **{feld: text})
    p = _STAT["prompt"]
    check(f"F2 KaufCheck {feld} mit Preisforderung: Text bleibt im Prompt, kein Schaetzblock, Modellspanne wird NICHT angezeigt",
          text in p and "KI-PREISSCHÄTZUNG" not in p and k["ki_preisschaetzung"] is None
          and len(_STAT["calls"]) == 1 and bool(k["bericht"]))
# ohne Schaetzpfad ist der Prompt exakt der bisherige (Preiszeile da)
k = kauf(dict(KC_LLM), preis_eur=23_456, beschreibung="VB 17.900 EUR")
check("F2b KaufCheck mit Preis im Text: Preiszeile weiter im Prompt (unveraenderter Altprompt)",
      "23.456" in _STAT["prompt"] and "VB 17.900 EUR" in _STAT["prompt"])

# F3 VerkaufsCheck mit Preisvorstellung / Untergrenze / Preis im Text: Prompt-Preise bleiben, Spanne SICHTBAR
PREIS_FAELLE = (
    ("Preisvorstellung", {"preis_vorstellung": 21_234}),
    ("Untergrenze", {"preis_untergrenze": 19_876}),
    ("Vorstellung+Untergrenze", {"preis_vorstellung": 21_234, "preis_untergrenze": 19_876}),
    ("Preis im Inseratstext", {"beschreibung": "Sehr gepflegt, Preis 16.800 Euro VB"}),
    ("alles zusammen", {"preis_vorstellung": 21_234, "preis_untergrenze": 19_876,
                        "beschreibung": "Verhandlungsbasis 15.000 €"}),
)
v_ohne_preis = verkauf({**VK_LLM, "ki_preisschaetzung": _gueltig(12_000, 15_000)})
for name, kw in PREIS_FAELLE:
    v = verkauf({**VK_LLM, "ki_preisschaetzung": _gueltig(12_000, 15_000)}, **kw)
    p = _STAT["prompt"]
    check(f"F3 VerkaufsCheck {name}: gueltige Modellspanne ist SICHTBAR (Label, Werte)",
          v["ki_preisschaetzung"] is not None and v["ki_preisschaetzung"]["label"] == kp.LABEL
          and (v["ki_preisschaetzung"]["von_eur"], v["ki_preisschaetzung"]["bis_eur"]) == (12_000, 15_000))
    erwartet = vc._format_fahrzeug(VerkaufsCheckRequest(**{**VK_BASIS, **kw}))
    check(f"F3b {name}: Fahrzeugblock mit allen Preisangaben unveraendert im finalen Prompt",
          erwartet in p and ("Preisvorstellung:" in p) == ("preis_vorstellung" in kw)
          and ("Preisuntergrenze:" in p) == ("preis_untergrenze" in kw)
          and ("21.234" in p) == ("preis_vorstellung" in kw)
          and ("19.876" in p) == ("preis_untergrenze" in kw))
    check(f"F3c {name}: Schaetzblock sagt, Wunschpreis/Untergrenze/Textpreis sind keine Zielwerte; ein Aufruf",
          "KI-PREISSCHÄTZUNG" in p and "KEINE Zielwerte" in p and len(_STAT["calls"]) == 1
          and _STAT["tavily"] == 0)
    check(f"F3d {name}: Marktstatus, Strategie und Bericht unveraendert",
          v["research_status"] == "completed_no_market" and v["marktpreis_min"] is None
          and v["empfohlener_preis"] is None and v["bericht"] == v_ohne_preis["bericht"])
# Die Schaetzung haengt nicht an den Preisen: gleiche Modellspanne bei sehr verschiedenen Wunschpreisen
va = verkauf({**VK_LLM, "ki_preisschaetzung": _gueltig(12_000, 15_000)}, preis_vorstellung=5_000, preis_untergrenze=4_000)
vb = verkauf({**VK_LLM, "ki_preisschaetzung": _gueltig(12_000, 15_000)}, preis_vorstellung=90_000, preis_untergrenze=80_000)
check("F3e Wunschpreis/Untergrenze (5.000 vs 90.000) veraendern die angezeigte Spanne nicht",
      va["ki_preisschaetzung"] == vb["ki_preisschaetzung"] is not None)

# F4 ungueltige Spannen werden auch MIT Preisangaben verworfen, der Check laeuft vollstaendig
for name in ("vertauscht", "von fehlt", "Text", "kein Objekt", "zu breit", "gleich"):
    v = verkauf({**VK_LLM, "ki_preisschaetzung": UNGUELTIG[name]}, preis_vorstellung=21_234,
                preis_untergrenze=19_876, beschreibung="VB 16.800 Euro")
    check(f"F4 VerkaufsCheck mit Preisen + ungueltiger Spanne '{name}': verworfen, Bericht und Status ok",
          v["ki_preisschaetzung"] is None and bool(v["bericht"]) and v["research_status"] == "completed_no_market"
          and "Preisvorstellung:" in _STAT["prompt"])
# KaufCheck bleibt ausserhalb: Preisforderung im Text sperrt dort weiterhin
kk = kauf({**KC_LLM, "ki_preisschaetzung": _gueltig()}, beschreibung="VB 17.900 EUR")
check("F4b KaufCheck unveraendert: Preisforderung im Text -> keine Spanne", kk["ki_preisschaetzung"] is None)

# F5 ohne jeden Preis im Kontext: Spanne erscheint, alle Fahrzeug-/Zustands-/Maengelangaben bleiben
v = verkauf({**VK_LLM, "ki_preisschaetzung": _gueltig(12_000, 15_000)}, beschreibung="Scheckheft, Nichtraucher",
            zustand_aussen="gut", technische_maengel=["Klimaanlage kuehlt schwach"])
p = _STAT["prompt"]
check("F5 VerkaufsCheck ohne Preise: Spanne ja, Schaetzblock da",
      v["ki_preisschaetzung"] is not None and "KI-PREISSCHÄTZUNG" in p)
check("F5b ... Fahrzeug, Zustand und Maengel unveraendert im Prompt (Fahrzeugblock identisch)",
      vc._format_fahrzeug(VerkaufsCheckRequest(**{**VK_BASIS, "beschreibung": "Scheckheft, Nichtraucher",
                                                    "zustand_aussen": "gut",
                                                    "technische_maengel": ["Klimaanlage kuehlt schwach"]})) in p
      and "Kratzer an der Stoßstange" in p and "Klimaanlage kuehlt schwach" in p)

# F6 Erkennung: Fahrzeugdaten sind kein Preis
for text in ("180 PS, 95.000 km, Baujahr 2018", "Scheckheft, 2. Hand, TÜV neu", "ab 150.000 km Zahnriemen"):
    check(f"F6 kein Preis erkannt: '{text}'", not kp.preisforderung_im_text(KaufCheckRequest(**{**KC_BASIS, "beschreibung": text})))
for text in ("VB", "17.900 €", "Preis: 17900", "für 17.900", "17900,-", "EUR 5000"):
    check(f"F6 Preis erkannt: '{text}'", kp.preisforderung_im_text(KaufCheckRequest(**{**KC_BASIS, "beschreibung": text})))

# F7 Angaben-Block und Prompt-Block tragen nie ein Preislabel; Spanne haengt nicht am Angebotspreis
check("F7 Angaben-Block enthaelt keine Preislabels",
      all("preis" not in k_.lower() for k_, _ in kp.angaben(KaufCheckRequest(**{**KC_BASIS, "preis_eur": 9_999}))))
k1 = kauf(LEGACY_FRAGE, preis_eur=5_000)
k2 = kauf(LEGACY_FRAGE, preis_eur=95_000)
check("F7b KaufCheck: Spanne und finaler Prompt bei 5.000 und 95.000 Angebotspreis identisch",
      k1["ki_preisschaetzung"] == k2["ki_preisschaetzung"])

# ── G ──────────────────────────────────────────────────────────────────────────
print("\n=== G) Urteil und Strategie unveraendert ===")
kauf_ohne = kauf({**KC_LLM, "ki_preisschaetzung": None})
kauf_mit = kauf({**KC_LLM, "ki_preisschaetzung": _gueltig()})
for feld in ("empfehlung", "empfehlung_anzeige", "recommendation_state", "preis_bewertung",
             "research_status", "marktpreis_min", "marktpreis_max", "empfehlung_gruende",
             "key_findings", "kaufaktionen"):
    check(f"G1 KaufCheck {feld} identisch mit/ohne Spanne", kauf_ohne[feld] == kauf_mit[feld])
check("G2 KaufCheck price_assessment unbekannt/kein guenstig-teuer",
      str(kauf_mit["price_assessment"].verdict) == str(kauf_ohne["price_assessment"].verdict)
      and kauf_mit["preis_bewertung"] in (None, "unbekannt", "nicht_bewertbar"), str(kauf_mit["preis_bewertung"]))
# Extrem niedrige/hohe Spanne darf nichts verschieben
kauf_extrem = kauf({**KC_LLM, "ki_preisschaetzung": {"von_eur": 100_000, "bis_eur": 200_000}})
check("G3 KaufCheck: auch eine Spanne weit ueber dem Angebotspreis aendert Urteil/Bewertung nicht",
      kauf_extrem["empfehlung"] == kauf_ohne["empfehlung"]
      and kauf_extrem["preis_bewertung"] == kauf_ohne["preis_bewertung"]
      and kauf_extrem["bericht"] == kauf_ohne["bericht"])
check("G4 KaufCheck: Bericht mit/ohne Spanne identisch (Spanne steht nicht im Berichtstext)",
      kauf_mit["bericht"] == kauf_ohne["bericht"] and "11.000" not in kauf_mit["bericht"])
v_ohne = verkauf({**VK_LLM, "ki_preisschaetzung": None})
v_mit = verkauf({**VK_LLM, "ki_preisschaetzung": _gueltig(12_000, 15_000)})
v_extrem = verkauf({**VK_LLM, "ki_preisschaetzung": {"von_eur": 40_000, "bis_eur": 60_000}})
for feld in ("research_status", "marktpreis_min", "marktpreis_max", "empfohlener_preis",
             "schnellverkaufs_preis", "maximal_preis", "verkaufsdauer_schnell",
             "verkaufsdauer_empfohlen", "verkaufsdauer_maximal", "key_findings", "verkaufsplan"):
    check(f"G5 VerkaufsCheck {feld} identisch mit/ohne Spanne",
          v_ohne[feld] == v_mit[feld] == v_extrem[feld])
check("G6 VerkaufsCheck: price_assessment identisch",
      str(v_ohne["price_assessment"]) == str(v_mit["price_assessment"]))

# ── H ──────────────────────────────────────────────────────────────────────────
print("\n=== H) mehrdeutige Identitaet ===")
req_ok = KaufCheckRequest(**KC_BASIS)
for art in ("ambiguous", "substring_only", "token_inner", "marke_only"):
    check(f"H1 match_art={art}: keine Spanne",
          kp.schaetzung(_gueltig(), req_ok, {"match_art": art}) is None)
check("H2 eindeutige/unbekannte Art laesst die Spanne zu",
      kp.schaetzung(_gueltig(), req_ok, {"match_art": "exact"}) is not None
      and kp.schaetzung(_gueltig(), req_ok, {"match_art": "none"}) is not None)
check("H3 Prueffehler (kaputtes Objekt) -> None statt Abbruch",
      kp.schaetzung(_gueltig(), object(), None) is None)

print()
if FEHLER:
    print(f"{len(FEHLER)} FEHLER:")
    for f in FEHLER:
        print("  -", f)
    sys.exit(1)
print("ALLE PRUEFUNGEN BESTANDEN")
