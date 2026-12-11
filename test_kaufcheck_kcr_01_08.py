"""
KaufCheck-Masterauftrag KCR-01 bis KCR-08: gezielte Regressionen der lokal
behobenen Punkte. KEIN Netzwerk, KEIN LLM-Call, keine DB-Abhängigkeit.

  KCR-01  Rückruf ohne FIN-Bestätigung: Frage, Aktion und Dokument sagen
          ausdrücklich, dass die Betroffenheit offen ist.
  KCR-03  Abgelaufene / unlesbare HU erreicht Frage und Dokument; eine nur
          ungeprüfte kritische Wartung trägt keine Motor-Entwarnung.
  KCR-04  Kurztitel aus dem amtlichen Mangeltext statt Platzhalter.
  KCR-05  Ein Kostenbetrag ohne belegte Basis ändert den Rang nicht.
  KCR-06  Antriebsart-Phrase fällt aus dem geprüften Motorkern; Hersteller-
          Newsroom wird markengebunden erkannt.
  KCR-08  "Öl- und Filterwechsel bei 81.000 km" ist eine Wartungsangabe.

    python scripts/test_isolated.py test_kaufcheck_kcr_01_08.py
"""
import datetime as dt
import sys

import app.recall_filter as _rf

# Wie test_kaufaktionen.py: die KBA-Kollisionsprüfung darf nicht von der
# Produktions-DB abhängen.
_rf.get_rueckruf_referenzen_kurz = lambda: []

from app import bekannte_fakten as bf  # noqa: E402
from app import technical_research as tr  # noqa: E402
from app.evidence import build_insights  # noqa: E402
from app.hu_termin import bewerte_hu  # noqa: E402
from app.kaufaktionen import build_kaufaktionen  # noqa: E402
from app.key_findings import _motor_abdeckung_geprueft  # noqa: E402
from app.rueckruf_titel import rueckruf_kurztitel  # noqa: E402
from app.wartungsangabe import extrahiere  # noqa: E402
from app.web_search import _marke_eigene_domain  # noqa: E402

_FEHLER: list[str] = []


def check(name: str, bedingung: bool) -> None:
    print(f"[{'OK  ' if bedingung else 'FAIL'}] {name}")
    if not bedingung:
        _FEHLER.append(name)


class Req:
    def __init__(self, **kw):
        for f in ("marke", "modell", "baujahr", "kilometerstand", "motor", "kraftstoff", "preis_eur",
                  "beschreibung", "freitext", "unfallfrei", "vorbesitzer", "tuev_bis",
                  "scheckheftgepflegt", "getriebe", "verkaeuferart", "servicehistorie"):
            setattr(self, f, kw.get(f))
        self.ausstattung = kw.get("ausstattung") or []


def baureihe(rueckrufe=None, verified=True):
    br = {"id": "test-baureihe", "marke": "TestMarke", "modell": "TestModell", "generation": "G1",
          "bauzeitraum_von": 2015, "bauzeitraum_bis": 2023, "karosserie": [], "motoren": [],
          "ausstattungslinien": [], "schwachstellen_baureihe": [], "rueckrufe": rueckrufe or []}
    if verified:
        br["verification"] = {f: {"status": "verified", "source": "https://example.test/nachweis",
                                  "date": "2026-08-24"}
                              for f in ("schwachstellen", "motorprobleme", "rueckrufe", "wartung")}
    return br


def motor(schwachstellen_motor=None, kritische_wartung=None):
    return {"variante_id": "test-motor", "bezeichnung": "TestMotor 2.0", "motorcode": "T20",
            "kraftstoff": "Diesel", "leistung_ps": 150, "leistung_kw": 110, "drehmoment_nm": 320,
            "schwachstellen_motor": schwachstellen_motor or [],
            "kritische_wartung": kritische_wartung or []}


def aktionen(req, br, mo=None, hu=None):
    ins = build_insights(br, mo, [], req, check_typ="kauf")
    return build_kaufaktionen(req, br, mo, ins, hu=hu), ins


def alle(ka):
    return [*ka.besichtigung.fahrzeugspezifisch, *ka.probefahrt.fahrzeugspezifisch,
            *ka.verkaeuferfragen.fahrzeugspezifisch, *ka.dokumente.fahrzeugspezifisch]


# ══════════════════════════════════════════════════════════════════════════════
print("\n=== KCR-01 Rückruf: Betroffenheit ausdrücklich offen ===")
br1 = baureihe(rueckrufe=[{"datum": "2020-03", "betroffene_baujahre": "Alle",
                           "mangel": "Möglicher Ausfall der Bremskraftunterstützung",
                           "abhilfe": "Software-Update", "kba_referenz": "009695"}])
ka1, _ = aktionen(Req(baujahr=2020), br1)
fr1 = [a for a in ka1.verkaeuferfragen.fahrzeugspezifisch if a.kategorie == "rueckruf"]
dk1 = [a for a in ka1.dokumente.fahrzeugspezifisch if a.kategorie == "rueckruf"]
check("01.1 Frage fragt nach der FIN-Prüfung statt nach Wissen",
      len(fr1) == 1 and fr1[0].titel.startswith("Wurde anhand der FIN geprüft, ob dieses Fahrzeug"))
check("01.2 Frage-Aktion sagt: Betroffenheit offen",
      "Ob dieses Fahrzeug betroffen ist, ist offen." in fr1[0].aktion)
check("01.3 Dokument klärt zuerst die Betroffenheit über die FIN",
      len(dk1) == 1 and dk1[0].titel.endswith("Betroffenheit über die FIN klären")
      and "ist offen" in dk1[0].aktion)
check("01.4 keine Betroffenheitsbehauptung",
      not any("betrifft dieses fahrzeug" in f"{a.titel} {a.aktion}".lower() for a in alle(ka1)))


# ══════════════════════════════════════════════════════════════════════════════
print("\n=== KCR-03 HU-Bewertung erreicht Frage und Dokument ===")
heute = dt.date(2026, 12, 6)
hu_ab = bewerte_hu("07/2026", heute=heute, baujahr=2009)
f_ab = bf.aus_request(Req(tuev_bis="07/2026"), hu_ab)
frage_ab, erl_ab = bf.hu_frage(f_ab)
check("03.1 Bewertung 07/2026 am 06.12.2026 ist 'abgelaufen'", hu_ab is not None and hu_ab.status == "abgelaufen")
check("03.2 Frage nennt den Ablauf und keine Gegenwartsaussage",
      "seit 07/2026 abgelaufen" in frage_ab and "läuft die HU bis" not in f"{frage_ab} {erl_ab}")
ka3, _ = aktionen(Req(baujahr=2009, tuev_bis="07/2026"), baureihe(), hu=hu_ab)
hu_dok = [a for a in alle(ka3) if a.id.endswith("hu-bericht")]
check("03.3 Dokument meldet die abgelaufene HU",
      len(hu_dok) == 1 and hu_dok[0].titel.startswith("HU abgelaufen (07/2026)"))
hu_ok = bewerte_hu("07/2028", heute=heute, baujahr=2009)
frage_ok, erl_ok = bf.hu_frage(bf.aus_request(Req(tuev_bis="07/2028"), hu_ok))
check("03.4 gültige HU behält den bisherigen Text",
      frage_ok == "Was stand im Prüfbericht der letzten Hauptuntersuchung?"
      and "Laut Inserat läuft die HU bis 07/2028" in erl_ok)
hu_un = bewerte_hu("neu", heute=heute, baujahr=2009)
_, erl_un = bf.hu_frage(bf.aus_request(Req(tuev_bis="neu"), hu_un))
check("03.5 unlesbare Angabe trägt den Bewertungshinweis",
      hu_un is not None and hu_un.status == "unlesbar" and hu_un.hinweis in erl_un)
zr = [{"bauteil": "Zahnriemen", "intervall": "120.000 km"}]
check("03.6 nur ungeprüfte kritische Wartung -> keine Motor-Entwarnung",
      _motor_abdeckung_geprueft(motor(kritische_wartung=zr), baureihe(verified=False)) is False)
check("03.7 geprüfte kritische Wartung -> Abdeckung belegt",
      _motor_abdeckung_geprueft(motor(kritische_wartung=zr), baureihe(verified=True)) is True)


# ══════════════════════════════════════════════════════════════════════════════
print("\n=== KCR-04 Kurztitel statt Platzhalter ===")
kba_6238 = ("Bauteilfehler in mechanischer Kindersicherung kann dazu führen, dass sich die "
            "Kindersicherung durch Erschütterungen selbstständig deaktiviert.")
check("04.1 KBA-Mangeltext ergibt Bauteil und Folge",
      rueckruf_kurztitel(kba_6238) == "Kindersicherung: kann sich selbsttätig deaktivieren")
check("04.2 'lässt sich nicht deaktivieren' ist keine selbsttätige Deaktivierung",
      "selbsttätig" not in rueckruf_kurztitel(
          "Fernlicht lässt sich unter Umständen nicht wieder deaktivieren, wodurch andere "
          "Verkehrsteilnehmer geblendet werden können."))
check("04.3 'selbstständig wieder aktivieren' ist keine Deaktivierung",
      "deaktiv" not in rueckruf_kurztitel(
          "Manuell deaktivierter Beifahrerairbag kann sich selbstständig wieder aktivieren, "
          "sodass das Kind verletzt werden kann."))


# ══════════════════════════════════════════════════════════════════════════════
print("\n=== KCR-05 Kostenbetrag ohne Basis ändert den Rang nicht ===")
mit = motor([{"bauteil": "Turbolader", "beschreibung": "Kann verschleißen.", "baujahre": None,
              "kosten_ca": "1500"}])
ohne = motor([{"bauteil": "Turbolader", "beschreibung": "Kann verschleißen.", "baujahre": None,
               "kosten_ca": None}])
ka_mit, _ = aktionen(Req(baujahr=2020), baureihe(), mit)
ka_ohne, _ = aktionen(Req(baujahr=2020), baureihe(), ohne)
r_mit = {a.id: a.rang for a in alle(ka_mit) if a.kategorie == "motorproblem"}
r_ohne = {a.id: a.rang for a in alle(ka_ohne) if a.kategorie == "motorproblem"}
check("05.1 gleiche Aktionen mit gleichem Rang, ob mit oder ohne Betrag", r_mit and r_mit == r_ohne)
check("05.2 Kostenhinweis bleibt als Anzeige erhalten",
      any(a.kostenhinweis == "ca. 1.500 €" for a in alle(ka_mit)))


# ══════════════════════════════════════════════════════════════════════════════
print("\n=== KCR-06 Motorkern und Herstellerdomain ===")
check("06.1 '1.4 TSI, Frontantrieb' -> geprüfter Kern '1.4 TSI'",
      tr._motor_kern_bestaetigt("1.4 TSI, Frontantrieb") == "1.4 TSI")
check("06.2 '1.5 dCi 115 PS, Frontantrieb' -> Kern ohne Antriebsart",
      "frontantrieb" not in tr._motor_kern_bestaetigt("1.5 dCi 115 PS, Frontantrieb").lower())
vw = "https://www.volkswagen-newsroom.com/de/pressemitteilungen/update-des-bestsellers-1338"
check("06.3 volkswagen-newsroom.com gehört Volkswagen", _marke_eigene_domain(vw, "Volkswagen"))
check("06.4 ... aber nicht Audi", not _marke_eigene_domain(vw, "Audi"))
check("06.5 fremde Newsroom-Domain bleibt fremd",
      not _marke_eigene_domain("https://www.auto-newsroom.com/golf", "Volkswagen"))


# ══════════════════════════════════════════════════════════════════════════════
print("\n=== KCR-08 gekoppelte Ölwechsel-Schreibweise ===")
w = extrahiere("Öl- und Filterwechsel bei 81.000 km sind per Rechnung belegt.")
check("08.1 'Öl- und Filterwechsel bei 81.000 km' -> 81000", w is not None and w.km == 81000)
w2 = extrahiere("Ölfilterwechsel 03/2025 gemacht.")
check("08.2 'Ölfilterwechsel 03/2025' -> 03/2025", w2 is not None and w2.datum == "03/2025")
for neg in ("Ölverlust bei 81.000 km festgestellt.", "Reifenwechsel bei 81.000 km.",
            "Bremsenwechsel bei 81.000 km.", "Öl gewechselt, 81.000 km gelaufen."):
    check(f"08.3 keine Wartungsangabe: {neg!r}", extrahiere(neg) is None)


print()
if _FEHLER:
    print(f"FEHLGESCHLAGEN: {len(_FEHLER)}")
    sys.exit(1)
print("ALLE CHECKS GRUEN")
