"""
KCR-02: welche Motorcodes einer Variante als Kandidaten erscheinen.

Eine Variantenzeile trägt EINE Leistung und eine flache Codeliste. Diese Leistung
galt ungeprüft für jeden Code: beim Passat B6 2.0 TDI (140 PS) auch für BMA/BVE/BWV,
beim Tiguan I 2.0 TDI (140 PS) für CBAA (136 PS). Die Regel in
app/motorcode_belege.py bewertet jetzt jeden Code: belegt / widerlegt / offen.

Geprüft wird:
  A  Seed (Passat-Liste: BKP, BMP, CBAB, CFFB; BMA/BVE/BWV entfernt).
  B  Migration: Ausgangsstände inkl. der lokalen v1-Zwischenstände, idempotent,
     Abbruch bei unerwartetem Wert, echter Neustart mit gesetztem v1-Marker.
  C  Regulärer run_kaufcheck, Passat (Eingaben vom 06.12.2026): CFFB offen.
  D  Gegenfälle 170 PS, fehlende Leistung, 136 PS.
  E  Rückruf-Motorcodeprüfung.
  F  Passat mit der URSPRÜNGLICHEN Liste: die Regel selbst sortiert BMA/BVE/BWV aus.
  G  Zweite Variante Tiguan I mit unverändertem Datensatz: CBAA aussortiert.
  H  Die Regel selbst: Reichweite im Bestand, Nutzercode, Baureihe ohne Beleg.
  I  Alle Weitergaben: KaufCheck-/VerkaufsCheck-Prompt, Chat (SQL-Kontext und
     Vektorindex), Route /fahrzeug, Marktrelevanz, Konflikt-/Rückruftexte.
  J  Ein einzelner Seed-Code: Passat B7 (CFFB, unbelegt) und belegter Einzelcode.

Externe Grenzen sind gestubbt (Gemini, Tavily/Markt, technischer Webprovider).

    python scripts/test_isolated.py test_kcr02_passat_motorcodes.py
"""
import asyncio
import datetime as dt
import json
import os
import socket
import sqlite3
import sys
from pathlib import Path

_FEHLER: list[str] = []


def check(name: str, bedingung: bool, info: str = "") -> None:
    print(f"[{'OK  ' if bedingung else 'FAIL'}] {name}" + (f"   {info}" if info and not bedingung else ""))
    if not bedingung:
        _FEHLER.append(name)


# Isolation belegen, bevor die App importiert wird.
try:
    socket.create_connection(("93.184.216.34", 443), timeout=2)
    _netz_gesperrt = False
except Exception:
    _netz_gesperrt = True
check("I1 Netzsperre aktiv", _netz_gesperrt)
check("I2 temporäre DB", "enfal_offline_" in os.environ.get("AUTO_KI_DB_PATH", ""))
if _FEHLER:
    sys.exit(1)

ENTFERNT = ("BMA", "BVE", "BWV")
VID_TIGUAN = "volkswagen-tiguan-i-2.0-tdi-140-ps"
LISTE_PASSAT = "mögliche Motorcodes: BKP, BMP, CBAB; offen, Zuordnung nicht belegt: CFFB"
VID_140 = "volkswagen-passat-b6-2.0-tdi-140ps"
VID_170 = "volkswagen-passat-b6-2.0-tdi-170ps"

# Inserattext des KaufChecks vom 06.12.2026, 12:01:24 UTC — aus dem Protokoll
# rekonstruiert (Telefonzeile entfernt), nicht byte-genau.
PASSAT_TEXT = (
    "Rost siehe Fotos\nZahnriemen und Wasserpumpe wurden bei 178.000 km gewechselt\n\n"
    "Sonderausstattung:\nAudiosystem RCD 310 (Radio/CD-Player), Klimaautomatik, LM-Felgen 7,5x17 (Le Mans), "
    "Metallic-Lackierung, Multifunktionsanzeige Plus, Schutztuch Stoßfänger hinten\n\n"
    "Weitere Ausstattung:\nMotor 2,0 Ltr. - 103 kW TDI, Nichtraucher-Paket, Regensensor\n\n"
    "Fahrzeughistorie laut Inserat: Erstzulassung 04/2009, Fahrzeughalter 2, Scheckheftgepflegt: Ja, "
    "Nichtraucherfahrzeug: Ja, HU 07/2026, Länderversion Deutsche Ausführung.")


def req(**kw):
    from app.models import KaufCheckRequest
    base = dict(marke="Volkswagen", modell="Passat", baujahr=2009, kilometerstand=235000,
                motor="2.0 TDI 140 PS", kraftstoff="diesel", leistung_ps=140, getriebe="manuell",
                ausstattung=["Klimaautomatik", "LM-Felgen 7,5x17", "Anhängerkupplung", "Tempomat",
                             "Audiosystem RCD 310 (Radio/CD)", "Nebelscheinwerfer", "Regensensor",
                             "Lichtsensor", "Armlehne", "Nichtraucher-Paket"],
                preis_eur=2500, beschreibung=PASSAT_TEXT, unfallfrei="unbekannt",
                tuev_bis="07/2026", verkaeuferart="haendler", servicehistorie="vollstaendig_angegeben")
    base.update(kw)
    return KaufCheckRequest(**base)


async def lauf(r):
    from app import kaufcheck as kc
    from app.models import KaufCheckResponse
    from app.technical_research import FixtureTechnicalResearchProvider, recherchiere_technisch

    orig = (kc.call_gemini_json, kc.recherchiere_technisch, kc.tavily_search_with_fallback,
            kc.marktpreis_recherche_moeglich, kc.vertiefe_marktrecherche, kc._heute)
    prov = FixtureTechnicalResearchProvider({})

    async def gemini(system, user):
        return {"risiko_evidence_ids": []}

    async def verboten(*a, **k):
        raise AssertionError("Marktprovider darf nicht laufen")

    async def technik(rq, br, info, brg, mm, provider=None):
        return await recherchiere_technisch(rq, br, info, brg, mm, provider=prov)

    kc.call_gemini_json, kc.recherchiere_technisch = gemini, technik
    kc.tavily_search_with_fallback, kc.vertiefe_marktrecherche = verboten, verboten
    kc.marktpreis_recherche_moeglich = lambda *a: False
    kc._heute = lambda: dt.date(2026, 12, 6)
    try:
        return KaufCheckResponse(**await kc.run_kaufcheck(r))
    finally:
        (kc.call_gemini_json, kc.recherchiere_technisch, kc.tavily_search_with_fallback,
         kc.marktpreis_recherche_moeglich, kc.vertiefe_marktrecherche, kc._heute) = orig


def code_fe(res) -> dict:
    return ((res.vehicle_identity or {}).get("field_evidence") or {}).get("engine_code") or {}


def gesamt(res) -> str:
    return json.dumps(res.model_dump(), ensure_ascii=False, default=str)


def codes_im_text(text: str) -> list[str]:
    import re
    return [c for c in ENTFERNT if re.search(rf"(?<![A-Za-z0-9]){c}(?![A-Za-z0-9])", text)]


def aktionen(res, bereich: str) -> list[dict]:
    ka = res.kaufaktionen
    d = ka if isinstance(ka, dict) else ka.model_dump()
    b = d.get(bereich) or {}
    return [*(b.get("fahrzeugspezifisch") or []), *(b.get("basis") or [])]


def wartungshinweise(res) -> list:
    lk = res.laufleistungskontext
    if isinstance(lk, dict):
        return lk.get("wartungshinweise") or []
    return list(getattr(lk, "wartungshinweise", None) or [])


def feld(obj, name):
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


# ══════════════════════════════════════════════════════════════════════════════
print("\n=== A  Seed / Datenbestand ===")
from app import database  # noqa: E402

with database.get_conn() as conn:
    zeilen = {vid: (code, ps, kw) for vid, code, ps, kw in conn.execute(
        "select variante_id, motorcode, leistung_ps, leistung_kw from motorvariante "
        "where baureihe_id='volkswagen-passat-b6'")}
    tdi_20 = [ps for (ps,) in conn.execute(
        "select leistung_ps from motorvariante where baureihe_id='volkswagen-passat-b6' "
        "and hubraum_ccm=1968 and lower(kraftstoff)='diesel'")]
check("A1 140-PS-Variante führt BKP, BMP, CBAB, CFFB", zeilen.get(VID_140, (None,))[0] == "BKP, BMP, CBAB, CFFB",
      str(zeilen.get(VID_140)))
check("A2 BMA/BVE/BWV bei keiner Passat-B6-Variante",
      not any(codes_im_text(c or "") for c, _p, _k in zeilen.values()))
check("A3 Leistung der 140-PS-Variante unverändert 140 PS / 103 kW",
      zeilen.get(VID_140, (None, None, None))[1:] == (140, 103))
check("A4 170-PS-Variante unverändert BMR, CBBB", zeilen.get(VID_170, (None,))[0] == "BMR, CBBB")
check("A5 keine 2.0-TDI-Variante für 120/122/136 PS angelegt (nur 140 und 170 PS)",
      sorted(tdi_20) == [140, 170], str(tdi_20))


# ══════════════════════════════════════════════════════════════════════════════
print("\n=== B  Migration für bestehende Datenbanken ===")
from app import data_migrations as dm  # noqa: E402

ALTE, NEU = dm.MOTORCODE_KCR02[VID_140]
ORIGINAL = "BKP, BMA, BVE, BWV, CBAB, CFFB"


def mini_db(code):
    c = sqlite3.connect(":memory:")
    c.execute("create table motorvariante (variante_id text primary key, motorcode text)")
    if code is not None:
        c.execute("insert into motorvariante values (?,?)", (VID_140, code))
    return c


def wert_in(c):
    return c.execute("select motorcode from motorvariante").fetchone()[0]


for n, alt in enumerate(ALTE, 1):
    c = mini_db(alt)
    dm.schritt_motorcode_kcr02(c, True)
    erst = wert_in(c)
    dm.schritt_motorcode_kcr02(c, True)
    check(f"B1.{n} Stand {alt!r} wird korrigiert, zweiter Lauf ändert nichts", erst == NEU == wert_in(c))
c = mini_db(ORIGINAL)
dm.schritt_motorcode_kcr02(c, False)
check("B3 Trockenlauf schreibt nicht", wert_in(c) == ORIGINAL)
c = mini_db("BKP, CBAB")
try:
    dm.schritt_motorcode_kcr02(c, True)
    abbruch = False
except RuntimeError:
    abbruch = True
check("B4 unerwarteter Ausgangswert bricht ab und schreibt nicht", abbruch and wert_in(c) == "BKP, CBAB")
c = mini_db(None)
dm.schritt_motorcode_kcr02(c, True)
check("B5 fehlende Variante wird übersprungen", c.execute("select count(*) from motorvariante").fetchone()[0] == 0)
marker = [m for m, _s in dm.MIGRATIONEN]
check("B6 Migration registriert, Marker v2, nach AF-13",
      dm.MARKER_MOTORCODE_KCR02 == "motorcode_kcr02_passat_b6_v2" and dm.MARKER_MOTORCODE_KCR02 in marker
      and marker.index(dm.MARKER_MOTORCODE_KCR02) > marker.index(dm.MARKER_MOTOR_GELTUNG_AF13))
check("B7 gegenüber dem Original: nur BMA/BVE/BWV entfernt, nur BMP ergänzt",
      set(ORIGINAL.split(", ")) - set(NEU.split(", ")) == set(ENTFERNT)
      and set(NEU.split(", ")) - set(ORIGINAL.split(", ")) == {"BMP"})

Q = "select motorcode from motorvariante where variante_id=?"
V1 = "motorcode_kcr02_passat_b6_v1"
for n, alt in enumerate(ALTE[1:], 1):
    # lokale DB, auf der eine frühere Fassung gelaufen und als erledigt markiert ist
    with database.get_conn() as conn:
        conn.execute("update motorvariante set motorcode=? where variante_id=?", (alt, VID_140))
        conn.execute("delete from schema_migrations where name in (?,?)", (V1, dm.MARKER_MOTORCODE_KCR02))
        conn.execute("insert into schema_migrations (name) values (?)", (V1,))
        conn.commit()
    database.ensure_tables()
    database.ensure_tables()
    with database.get_conn() as conn:
        nachher = conn.execute(Q, (VID_140,)).fetchone()[0]
        m2 = conn.execute("select count(*) from schema_migrations where name=?", (dm.MARKER_MOTORCODE_KCR02,)).fetchone()[0]
    check(f"B8.{n} v1-markierte DB mit {alt!r}: zwei Starts ergeben die neue Liste, Marker v2 einmal",
          nachher == NEU and m2 == 1, f"{nachher} / {m2}")


# ══════════════════════════════════════════════════════════════════════════════
async def faelle():
    return {
        "p140": await lauf(req()),
        "p170": await lauf(req(motor="2.0 TDI 170 PS", leistung_ps=170,
                               beschreibung=PASSAT_TEXT.replace("103 kW", "125 kW"))),
        "ohne_ps": await lauf(req(motor="2.0 TDI", leistung_ps=None, beschreibung=None)),
        "p136": await lauf(req(motor="2.0 TDI 136 PS", leistung_ps=136, beschreibung=None)),
    }

R = asyncio.run(faelle())

print("\n=== C  KaufCheck 06.12.2026 (2.0 TDI 140 PS) ===")
r = R["p140"]
fe = code_fe(r)
text = gesamt(r)
check("C1 Variante 2.0 TDI (140 PS) erkannt", r.motor_erkannt == VID_140, str(r.motor_erkannt))
check("C2 Motorcode bleibt mehrdeutig, kein Code gewählt",
      fe.get("verification_state") == "ambiguous" and (r.vehicle_identity or {}).get("engine_code") is None)
check("C3 nicht widerlegt = BKP, BMP, CBAB, CFFB; offen = CFFB",
      fe.get("possible_values") == ["BKP", "BMP", "CBAB", "CFFB"] and fe.get("offen_values") == ["CFFB"], str(fe))
check("C4 BMA/BVE/BWV erscheinen nirgends in der Antwort", not codes_im_text(text), str(codes_im_text(text)))


def drei_stellen(res, liste: str) -> tuple[bool, bool, bool]:
    z = (res.bericht or "").splitlines()
    return (any(liste in g for g in res.empfehlung_gruende),
            any(x.startswith("- Motorcode") and liste in x for x in z),
            any(x.startswith("| Motor/Leistung") and liste in x for x in z))


w, k, t = drei_stellen(r, LISTE_PASSAT)
check("C5 WARUM: BKP/BMP/CBAB als Kandidaten, CFFB offen", w)
check("C6 Fahrzeugkontext: dieselbe Liste", k)
check("C6b Vergleichstabelle: dieselbe Liste", t)
zr = [h for h in wartungshinweise(r) if feld(h, "bauteil") == "Zahnriemen"]
check("C7 Zahnriemen: alternative Intervalle bleiben unbewertet (kein Punkt, keine Fälligkeit)",
      len(zr) == 1 and feld(zr[0], "status") == "unbewertet" and feld(zr[0], "punkt_km") is None,
      str(zr))
fr = [a for a in aktionen(r, "verkaeuferfragen") if "Zahnriemen" in (a.get("titel") or "")]
check("C8 Verkäuferfrage Zahnriemen: beide Alternativen, ausdrücklich nicht bewertet",
      len(fr) == 1 and "120.000 km (PD) / 180.000 km (CR)" in (fr[0].get("aktion") or "")
      and "nicht bewertet" in (fr[0].get("aktion") or ""))
# KCR-02/KCR-08-Nacharbeit: das Inserat nennt "Zahnriemen und Wasserpumpe wurden bei 178.000 km
# gewechselt". Die Unterlage bleibt EINE, trägt jetzt aber die Inseratangabe (statt des allgemeinen
# Titels "Wartungsnachweis Zahnriemen") und behält den unbewerteten DB-Bezug.
dk = [a for a in aktionen(r, "dokumente") if "Zahnriemen" in (a.get("titel") or "")]
check("C9 genau eine Zahnriemen-Unterlage: Beleg zur Inseratangabe, DB-Bezug unbewertet erhalten",
      len(dk) == 1 and "Beleg zum angegebenen Wechsel von Zahnriemen und Wasserpumpe bei rund 178.000 km"
      in (dk[0].get("titel") or "") and "120.000 km (PD) / 180.000 km (CR)" in (dk[0].get("aktion") or "")
      and "nicht bewertet" in (dk[0].get("aktion") or ""), str(dk)[:400])
pd_titel = ("Ölpumpenantrieb", "Injektoren", "Zylinderkopf")
check("C10 PD-Motor-Schwachstellen (2005-2008) erscheinen bei Baujahr 2009 nicht",
      not any(any(t in (i.titel or "") for t in pd_titel) for i in r.insights))
# Der Getriebe-Widerspruch ("Klimaautomatik") ist ein eigener offener Punkt und
# hängt nicht an der Codeliste; geprüft wird nur Leistung/Kraftstoff/Motor.
check("C11 kein Leistungs-, Kraftstoff- oder Motorwiderspruch",
      not any(f.kategorie == "widerspruch" and any(w in (f.titel or "") for w in ("Leistung", "Kraftstoff", "Motor"))
              for f in r.key_findings))

print("\n=== D  Gegenfälle ===")
r170 = R["p170"]
check("D1 170 PS: Variante 170 PS, mögliche Codes BMR, CBBB",
      r170.motor_erkannt == VID_170 and code_fe(r170).get("possible_values") == ["BMR", "CBBB"])
check("D2 170 PS: keine Codes der 140-PS-Variante",
      not codes_im_text(gesamt(r170)) and "BKP" not in gesamt(r170))
ro = R["ohne_ps"]
check("D3 ohne Leistung: keine Variante, Motorcode unbekannt",
      ro.motor_erkannt is None and code_fe(ro).get("verification_state") == "unknown")
check("D4 ohne Leistung: keine Codeliste in der Antwort",
      not codes_im_text(gesamt(ro)) and "mögliche Motorcodes" not in gesamt(ro))
r136 = R["p136"]
check("D5 136 PS: nicht der 140-PS-Variante zugeordnet, kein Motorcode",
      r136.motor_erkannt is None and code_fe(r136).get("verification_state") == "unknown")
check("D6 136 PS: BMA wird nicht aus Modell/Baujahr/Leistung bestätigt",
      "BMA" not in gesamt(r136) and "BKP" not in gesamt(r136))

print("\n=== E  Rückruf-Motorcodeprüfung ===")
from app.recall_filter import RECALL_NOT_APPLICABLE, rueckruf_scope  # noqa: E402
from app.vehicle_identity import VehicleIdentity  # noqa: E402

br = database.get_baureihe("Volkswagen", "Passat", "B6")
mm = next(m for m in br["motoren"] if m.get("variante_id") == VID_140)
ident = VehicleIdentity.from_check_context(br, mm, req())
basis = {"mangel": "Testmangel", "abhilfe": "Test", "betroffene_baujahre": "2009"}
# Strukturierter Motorcode-Scope (synthetische Testzeilen, keine Fahrzeugdaten).
s_bma = rueckruf_scope({**basis, "scope_motorcodes": ["BMA"]}, ident)[0]
s_cbab = rueckruf_scope({**basis, "scope_motorcodes": ["CBAB"]}, ident)[0]
check("E1 ein nur BMA nennender Scope gilt nicht mehr als möglich", s_bma == RECALL_NOT_APPLICABLE, s_bma)
check("E2 ein CBAB nennender Scope bleibt möglich (offen)", s_cbab != RECALL_NOT_APPLICABLE, s_cbab)
s_text = rueckruf_scope({**basis, "eingrenzung_amtlich": "Motorkennbuchstabe BMA"}, ident)[0]
check("E3 reine Buchstabencodes im Rückruftext werden nicht als Motorcode-Scope gelesen "
      "(Codeliste wirkte dort nie)", s_text == rueckruf_scope(basis, ident)[0], s_text)

print("\n=== F  Passat mit der ursprünglichen Liste: die Regel sortiert selbst aus ===")
with database.get_conn() as conn:
    conn.execute("update motorvariante set motorcode=? where variante_id=?", (ORIGINAL, VID_140))
    conn.commit()
rf = asyncio.run(lauf(req()))
fef = code_fe(rf)
with database.get_conn() as conn:
    conn.execute("update motorvariante set motorcode=? where variante_id=?", (NEU, VID_140))
    conn.commit()
check("F1 BMA/BVE/BWV als widerlegt geführt, CFFB offen",
      fef.get("widerlegt_values") == ["BMA", "BVE", "BWV"] and fef.get("offen_values") == ["CFFB"], str(fef))
check("F2 WARUM/Kontext/Tabelle: BKP, CBAB; offen CFFB",
      all(drei_stellen(rf, "mögliche Motorcodes: BKP, CBAB; offen, Zuordnung nicht belegt: CFFB")))
check("F3 widerlegte Codes in keinem Anzeigetext",
      not codes_im_text(" ".join([rf.bericht or "", *rf.empfehlung_gruende])))

print("\n=== G  Zweite Variante: Tiguan I 2.0 TDI (140 PS), Datensatz unverändert ===")
with database.get_conn() as conn:
    tiguan_roh = conn.execute(Q, (VID_TIGUAN,)).fetchone()[0]
rt = asyncio.run(lauf(req(modell="Tiguan", baujahr=2010, kilometerstand=150000, ausstattung=[],
                          beschreibung=None, preis_eur=8500)))
fet = code_fe(rt)
check("G0 Datensatz führt weiter CBAA, CBAB, CFFB", tiguan_roh == "CBAA, CBAB, CFFB", tiguan_roh)
check("G1 Variante erkannt, CBAA widerlegt, CBAB/CFFB Kandidaten, nichts offen",
      rt.motor_erkannt == VID_TIGUAN and fet.get("widerlegt_values") == ["CBAA"]
      and fet.get("possible_values") == ["CBAB", "CFFB"] and not fet.get("offen_values"), str(fet))
check("G2 WARUM/Kontext/Tabelle: CBAB, CFFB", all(drei_stellen(rt, "mögliche Motorcodes: CBAB, CFFB")))
check("G3 CBAA in keinem Anzeigetext", "CBAA" not in " ".join([rt.bericht or "", *rt.empfehlung_gruende]))
check("G4 kein Code als Motor des Fahrzeugs gewählt",
      fet.get("verification_state") == "ambiguous" and (rt.vehicle_identity or {}).get("engine_code") is None)

print("\n=== H  Die Regel selbst ===")
from app import motorcode_belege as mb  # noqa: E402
from app.vehicle_identity import _motorcode_aufloesen, motorcodes  # noqa: E402

widerlegt, offen_gemischt = [], []
with database.get_conn() as conn:
    bestand = conn.execute("select variante_id, baureihe_id, motorcode, leistung_ps from motorvariante").fetchall()
for vid, br_id, roh, ps in bestand:
    b = mb.bewerte(br_id, motorcodes(roh), ps)
    widerlegt += [(vid, c) for c in b.widerlegt]
    offen_gemischt += [(vid, c) for c in b.offen if b.belegt]
check("H1 im ganzen Bestand wird genau Tiguan CBAA aussortiert",
      widerlegt == [(VID_TIGUAN, "CBAA")], str(widerlegt))
check("H2 genau ein offener Code neben belegten: Passat CFFB", offen_gemischt == [(VID_140, "CFFB")],
      str(offen_gemischt))
check("H3 derselbe Code, andere Baureihe: CFFB beim Tiguan belegt, beim Passat B6 offen",
      mb.bewerte("volkswagen-tiguan-i", ["CFFB"], 140).belegt == ("CFFB",)
      and mb.bewerte("volkswagen-passat-b6", ["CFFB"], 140).offen == ("CFFB",))
check("H4 ohne Variantenleistung wird nichts widerlegt",
      mb.bewerte("volkswagen-passat-b6", ["BMA"], None).offen == ("BMA",))


def aufloesen(user, br_id, codes, ps):
    return _motorcode_aufloesen(user, codes, "v", mb.bewerte(br_id, codes, ps))


pc = ["BKP", "BMP", "CBAB", "CFFB"]
check("H5 Nutzer nennt belegten Code: bestätigt",
      aufloesen("BKP", "volkswagen-passat-b6", pc, 140)[1]["verification_state"] == "user_confirmed")
_o = aufloesen("CFFB", "volkswagen-passat-b6", pc, 140)[1]
check("H6 Nutzer nennt offenen Code: nur Nutzerangabe, keine ENFAL-Bestätigung",
      _o["verification_state"] == "user_only" and not _o["confirmed_by"])
check("H7 Nutzer nennt widerlegten Code: Widerspruch",
      aufloesen("CBAA", "volkswagen-tiguan-i", ["CBAA", "CBAB", "CFFB"], 140)[1]["verification_state"] == "conflict")
_rest = aufloesen(None, "volkswagen-passat-b6", ["BMA", "XXXX"], 140)
check("H8 durch Aussortieren übrig gebliebener offener Code wird nicht zur Identität",
      _rest[0] is None and _rest[1]["verification_state"] == "ambiguous" and _rest[1]["offen_values"] == ["XXXX"])
_leer = aufloesen(None, "volkswagen-passat-b6", ["BMA", "BWV"], 140)
check("H9 alle Codes widerlegt: Motorcode unbekannt",
      _leer[0] is None and _leer[1]["verification_state"] == "unknown")
from app.anzeige import wert as anzeige_wert  # noqa: E402

check("H10 Baureihe ohne Beleg: Codes ausdrücklich als nicht belegt",
      anzeige_wert("engine_code", None, aufloesen(None, "ohne-beleg", ["AA10", "BB20"], 100)[1])
      == "nicht eindeutig (mögliche Motorcodes, Zuordnung je Code nicht belegt: AA10, BB20)")
bt = database.get_baureihe("Volkswagen", "Tiguan", "I")
mt = next(m for m in bt["motoren"] if m.get("variante_id") == VID_TIGUAN)
ident_t = VehicleIdentity.from_check_context(bt, mt, req(modell="Tiguan", baujahr=2010))
check("E4 Aussortieren schließt keinen Rückruf zusätzlich aus (Scope CBAA beim Tiguan bleibt möglich)",
      rueckruf_scope({**basis, "betroffene_baujahre": "2010", "scope_motorcodes": ["CBAA"]},
                     ident_t)[0] != RECALL_NOT_APPLICABLE)

print("\n=== I  Alle Weitergaben ===")
from app import llm, verkaufscheck as vc  # noqa: E402
from app import kaufcheck as kc  # noqa: E402
from app.models import FahrzeugRequest, VerkaufsCheckRequest  # noqa: E402
from app.routers import fahrzeug as route  # noqa: E402

TIGUAN, PASSAT = "volkswagen-tiguan-i", "volkswagen-passat-b6"


def zeilen_mit(text: str, wort: str) -> list[str]:
    return [z for z in text.splitlines() if wort in z]


PROMPT: dict = {}


async def _gemini_capture(system, user):
    PROMPT["text"] = f"{system}\n{user}"
    return {"risiko_evidence_ids": [], "bericht": "Stub.", "empfohlener_preis": None}


async def _verboten(*a, **k):
    raise AssertionError("Provider darf nicht laufen")


# I1 KaufCheck-Prompt (kanonischer Kontext aus der Identität)
_orig_kc = (kc.call_gemini_json, kc.recherchiere_technisch, kc.tavily_search_with_fallback,
            kc.marktpreis_recherche_moeglich, kc.vertiefe_marktrecherche)


async def _kc_prompt():
    from app.technical_research import FixtureTechnicalResearchProvider, recherchiere_technisch
    prov = FixtureTechnicalResearchProvider({})

    async def technik(rq, br, info, brg, mm, provider=None):
        return await recherchiere_technisch(rq, br, info, brg, mm, provider=prov)

    kc.call_gemini_json, kc.recherchiere_technisch = _gemini_capture, technik
    kc.tavily_search_with_fallback, kc.vertiefe_marktrecherche = _verboten, _verboten
    kc.marktpreis_recherche_moeglich = lambda *a: False
    await kc.run_kaufcheck(req(modell="Tiguan", baujahr=2010, beschreibung=None, ausstattung=[]))

PROMPT.clear()
asyncio.run(_kc_prompt())
(kc.call_gemini_json, kc.recherchiere_technisch, kc.tavily_search_with_fallback,
 kc.marktpreis_recherche_moeglich, kc.vertiefe_marktrecherche) = _orig_kc
check("I1 KaufCheck-Modellaufruf ohne CBAA", "CBAA" not in PROMPT.get("text", ""),
      "an der Prompt-Stelle steht CBAA")

# I2 VerkaufsCheck-Prompt (build_db_context)
vc.call_gemini_json = _gemini_capture
vc.tavily_search_with_fallback = _verboten
vc.vertiefe_marktrecherche = _verboten


def vk_prompt(**kw) -> str:
    PROMPT.clear()
    asyncio.run(vc.run_verkaufscheck(VerkaufsCheckRequest(**kw)))
    return PROMPT.get("text", "")


_vkt = vk_prompt(marke="Volkswagen", modell="Tiguan", baujahr=2010, kilometerstand=150000,
                 motor="2.0 TDI 140 PS", kraftstoff="diesel", leistung_ps=140)
check("I2 VerkaufsCheck-Prompt Tiguan: CBAB/CFFB belegt, CBAA nirgends",
      "belegt für diese Variante: CBAB, CFFB" in _vkt and "CBAA" not in _vkt, str(zeilen_mit(_vkt, "Motorcode")))
_vkp = vk_prompt(marke="Volkswagen", modell="Passat", baujahr=2009, kilometerstand=235000,
                 motor="2.0 TDI 140 PS", kraftstoff="diesel", leistung_ps=140)
check("I2b VerkaufsCheck-Prompt Passat: CFFB nur offen",
      "belegt für diese Variante: BKP, BMP, CBAB; offen, Zuordnung nicht belegt: CFFB" in _vkp,
      str(zeilen_mit(_vkp, "Motorcode")))

# I3 Chat: SQL-Kontext
_sqlt, _sqlp = llm._sql_context([TIGUAN], "x"), llm._sql_context([PASSAT], "x")
check("I3 Chat-SQL-Kontext Tiguan: CBAA nirgends, CBAB/CFFB belegt",
      "CBAA" not in _sqlt and "belegt für diese Variante: CBAB, CFFB" in _sqlt, str(zeilen_mit(_sqlt, "CBAA")))
check("I3b Chat-SQL-Kontext Passat: CFFB nur offen",
      "belegt für diese Variante: BKP, BMP, CBAB; offen, Zuordnung nicht belegt: CFFB" in _sqlp)

# I4 Chat: Vektorindex (Texte im Format von app/db_writer.py) über den echten Chat-Einstieg
ROH = "CBAA, CBAB, CFFB"
ALT_INDEX = "BKP, BMA, BVE, BWV, CBAB, CFFB"   # veralteter Indexstand ohne passende Variante


class _Col:
    def count(self): return 2

    def query(self, **kw):
        return {"documents": [[f"Motorproblem ({ROH}): AGR-Ventil. Testtext.",
                               f"Motorproblem ({ALT_INDEX}): Ölpumpe. Testtext."]],
                "metadatas": [[{"baureihe_id": TIGUAN, "motorcode": ROH},
                               {"baureihe_id": PASSAT, "motorcode": ALT_INDEX}]]}


class _Chunk:
    text, candidates = "Antwort.", []


CHAT: dict = {}


class _Models:
    async def generate_content_stream(self, model, contents, config):
        CHAT["text"] = f"{config.system_instruction}\n{contents}"

        async def gen():
            yield _Chunk()
        return gen()


class _Client:
    class aio:
        models = _Models()


async def _kein_web(*a, **k):
    return []


llm._get_col = lambda name: _Col() if name == "technisches_wissen" else (_ for _ in ()).throw(KeyError(name))
llm._get_client = lambda: _Client()
llm.tavily_search = _kein_web
llm.TAVILY_API_KEY = ""


async def _chat():
    async for _ev in llm.chat_stream("Volkswagen Tiguan 2.0 TDI 140 PS Baujahr 2010, welcher Motorcode?", []):
        pass

asyncio.run(_chat())
_ct = CHAT.get("text", "")
check("I4 Chat-Modellaufruf enthält Indextext, aber nirgends CBAA/BMA/BVE/BWV",
      "AGR-Ventil" in _ct and "CBAA" not in _ct and not codes_im_text(_ct),
      str(zeilen_mit(_ct, "CBAA") or zeilen_mit(_ct, "BMA"))[:300])
check("I4b Indextext trägt die bewertete Liste; veralteter Stand ohne Codes",
      "Motorproblem (Motorcode-Kandidaten (nicht der bestätigte Motor eines konkreten Fahrzeugs): "
      "belegt für diese Variante: CBAB, CFFB): AGR-Ventil." in _ct
      and "Motorproblem (Motorcodes nicht zugeordnet): Ölpumpe." in _ct)

# I5 Route /fahrzeug
route.verify_api_key = lambda r: None
_d = route.fahrzeug_endpunkt(FahrzeugRequest(marke="Volkswagen", modell="Tiguan", generation="I"), None)
_m = next(m for m in _d["motoren"] if m["variante_id"] == VID_TIGUAN)
check("I5 Route /fahrzeug: CBAB, CFFB ohne CBAA", _m["motorcode"] == "CBAB, CFFB" and _m["motorcode_offen"] == [],
      str(_m["motorcode"]))

# I6 Marktrelevanz: dort zählen nur Codes mit Ziffer UND Buchstabe; reine
# Buchstabencodes wie CBAA wirkten nie. Die Regel wird mit einem TEST-Beleg geprüft.
from app.marktvergleich import baue_ziel  # noqa: E402

_echt = mb.BELEGE
mb.BELEGE = _echt + (mb.Beleg(TIGUAN, ("ZZ10",), 100, "TEST"), mb.Beleg(TIGUAN, ("ZZ20",), 103, "TEST"))
_tokens_m = baue_ziel(bt, {**mt, "motorcode": "ZZ10, ZZ20, CBAA"}, req(modell="Tiguan", baujahr=2010),
                      database.get_alle_baureihen_kurz(), database.get_alle_motorvarianten_kurz())["motorcode_tokens"]
mb.BELEGE = _echt
check("I6 widerlegter Code bestätigt kein Marktangebot (Test-Beleg)", set(_tokens_m) == {"zz20"}, str(_tokens_m))

# I7 Konflikt- und Rückruftexte (Nutzer nennt widerlegten Code)
from app.anzeige import feldzeile  # noqa: E402

_k = aufloesen("CBAA", TIGUAN, ["CBAA", "CBAB", "CFFB"], 140)
_kz = feldzeile("Motorcode", "engine_code", _k[0], _k[1])
check("I7 Konfliktzeile nennt als Referenz nur CBAB, CFFB", "„CBAB, CFFB“" in _kz and _k[1]["reference_value"] == "CBAB, CFFB", _kz)
_s = rueckruf_scope({**basis, "betroffene_baujahre": "2010", "scope_motorcodes": ["ZZZZ"]}, ident_t)
check("I8 Ausschlusstext eines Rückrufs nennt CBAA nicht", _s[0] == RECALL_NOT_APPLICABLE and "CBAA" not in _s[1], str(_s))
# I9 Web-Merge: widerlegter Code wird auch ohne verbleibende Kandidaten nicht übernommen
import types  # noqa: E402

_leer_ident = VehicleIdentity.from_check_context(bt, {**mt, "motorcode": "CBAA"}, req(modell="Tiguan", baujahr=2010))
_leer_ident.apply_web_evidence(types.SimpleNamespace(identitaet=types.SimpleNamespace(
    belegt=True, quellen=[], confidence="mittel", feldwerte={"engine_code": {"value": "CBAA", "confidence": "mittel"}})))
check("I9 Webwert CBAA bleibt Konflikt, nicht Identität",
      _leer_ident.engine_code is None and _leer_ident.field_evidence["engine_code"].get("web_conflict") == "CBAA",
      str(_leer_ident.field_evidence["engine_code"]))

print("\n=== J  Ein einzelner Seed-Code ===")
rb7 = asyncio.run(lauf(req(baujahr=2012, beschreibung=None, ausstattung=[], kilometerstand=150000)))
feb7 = code_fe(rb7)
check("J1 Passat B7 140 PS: CFFB nur offener Kandidat, kein Motorcode gesetzt",
      rb7.motor_erkannt == "volkswagen-passat-b7-2.0-tdi-140ps" and (rb7.vehicle_identity or {}).get("engine_code") is None
      and feb7.get("possible_values") == ["CFFB"] and feb7.get("offen_values") == ["CFFB"], f"{rb7.motor_erkannt} {feb7}")
check("J2 WARUM/Kontext/Tabelle: möglicher Motorcode, Zuordnung nicht belegt",
      all(drei_stellen(rb7, "möglicher Motorcode, Zuordnung nicht belegt: CFFB")),
      str([g for g in rb7.empfehlung_gruende if "Motorcode" in g]))
check("J3 kein „mehrere Varianten“-Hinweis in der Motorcode-Zeile",
      not any("mehrere Varianten" in z for z in zeilen_mit(rb7.bericht or "", "- Motorcode")))
check("J4 Chat-Kontext Passat B7: CFFB offen",
      "offen, Zuordnung nicht belegt: CFFB" in llm._sql_context(["volkswagen-passat-b7"], "x"))
_e = aufloesen("CFFB", "ohne-beleg", ["CFFB"], 140)[1]
check("J5 Nutzer nennt den unbelegten Einzelcode: keine ENFAL-Bestätigung",
      _e["verification_state"] == "user_only" and not _e["confirmed_by"] and _e["offen_values"] == ["CFFB"])
_b = aufloesen(None, TIGUAN, ["CBAB"], 140)
check("J6 auch ein belegter Einzelcode wird nicht zum Motor des Fahrzeugs",
      _b[0] is None and _b[1]["verification_state"] == "ambiguous" and not _b[1].get("offen_values")
      and anzeige_wert("engine_code", None, _b[1]) == "nicht bestätigt (möglicher Motorcode: CBAB)")
check("J7 widerlegter Einzelcode: kein Kandidat",
      aufloesen(None, TIGUAN, ["CBAA"], 140)[1]["verification_state"] == "unknown")

print()
if _FEHLER:
    print(f"{len(_FEHLER)} FEHLER: {_FEHLER}")
    sys.exit(1)
print("Alle KCR-02-Checks bestanden.")
