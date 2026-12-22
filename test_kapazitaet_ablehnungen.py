"""
Getrennte Zaehler fuer abgewiesene Startversuche an der 24er- und 32er-Grenze (Soft Launch).

Vereinbart (Handoff 06.12.): Ablehnungen durch das 32er-Gesamtlimit und die 24er-Grenze
getrennt zaehlen; gezaehlt werden abgewiesene Startversuche, keine Personen.
Echter provider_scope mit Produktionswerten (32 gesamt, Reserve 8, 2 je Konto), Temp-DB,
kein Provider. Ausfuehren:  python scripts/test_isolated.py test_kapazitaet_ablehnungen.py

  Z1  24 andere Aktionen belegt: weiterer anderer Start -> Zaehler reservegrenze +1, sonst nichts
  Z2  bevorzugte Checks fuellen die restlichen 8: 33. Start (bevorzugt) -> gesamtgrenze +1
  Z3  33. Start (nicht bevorzugt) bei vollem Pool zaehlt als gesamtgrenze (alle Plaetze belegt)
  Z4  Kontogrenze (3. Aktion desselben Schluessels) -> kontogrenze +1
  Z5  erfolgreiche Starts zaehlen nie; Meldungen an Nutzer unveraendert
  Z6  Logzeile ohne Konto-/IP-Schluessel, mit Grund und Belegung
  Z7  Zaehlfehler (Datenbank weg) aendert die Ablehnung nicht und belegt keinen Platz
  Z8  Ablage je UTC-Tag unter Systemschluessel in usage_taeglich, anderer Tag getrennt
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="vira_ablehnung_")
os.environ.setdefault("AUTO_KI_DB_PATH", os.path.join(_TMP, "test.db"))
os.environ["AUTO_KI_PROVIDER_GLOBAL_MAX_CONCURRENT"] = "32"
os.environ["AUTO_KI_PROVIDER_USER_MAX_CONCURRENT"] = "2"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FEHLER: list[str] = []


def check(name, cond, info=""):
    print(f"[{'OK' if cond else 'FEHLER'}] {name}" + (f" ({info})" if info and not cond else ""))
    if not cond:
        FEHLER.append(name)


from app.database import ensure_tables  # noqa: E402
ensure_tables()
import app.provider_control as pc  # noqa: E402
from app.usage_limit import stand_tag  # noqa: E402

check("Produktionswerte aktiv (32 gesamt, Reserve 8, 2 je Konto)",
      pc.PROVIDER_GLOBAL_MAX_CONCURRENT == 32 and pc._check_reserve() == 8 and pc.PROVIDER_USER_MAX_CONCURRENT == 2)


class _Sammler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.zeilen: list[str] = []

    def emit(self, record):
        self.zeilen.append(record.getMessage())


LOG = _Sammler()
pc.log.addHandler(LOG)
pc.log.setLevel(logging.INFO)


async def _belege(stopp: asyncio.Event, feature: str, key: str, bevorzugt: bool, bereit: list):
    async with pc.provider_scope(feature, key=key, bevorzugt=bevorzugt):
        bereit.append(key)
        await stopp.wait()


async def _versuch(feature: str, key: str, bevorzugt: bool) -> str | None:
    try:
        async with pc.provider_scope(feature, key=key, bevorzugt=bevorzugt):
            return None
    except pc.ProviderCapacityExceeded as exc:
        return str(exc)


async def main():
    stopp = asyncio.Event()
    bereit: list[str] = []
    aufgaben = [asyncio.create_task(_belege(stopp, "chat", f"user:{i}", False, bereit)) for i in range(24)]
    await asyncio.sleep(0.05)
    vorher = pc.ablehnungen_tag()
    check("Z5 24 erfolgreiche Starts zaehlen nicht", len(bereit) == 24 and vorher == {"gesamtgrenze": 0, "reservegrenze": 0, "kontogrenze": 0}, str(vorher))

    LOG.zeilen.clear()
    m = await _versuch("autofinder", "user:schluessel-geheim-x", False)
    n = pc.ablehnungen_tag()
    check("Z1 25. andere Aktion abgewiesen -> reservegrenze +1, Meldung unveraendert",
          m == "Der Dienst ist momentan ausgelastet." and n == {"gesamtgrenze": 0, "reservegrenze": 1, "kontogrenze": 0}, str(n))
    zeile = next((z for z in LOG.zeilen if z.startswith("provider_ablehnung")), "")
    check("Z6 Logzeile mit Grund/Belegung, ohne Schluessel",
          "grund=reservegrenze" in zeile and "feature=autofinder" in zeile and "belegt=24/32" in zeile
          and "andere=24/24" in zeile and "geheim" not in zeile and "user:" not in zeile, zeile)

    aufgaben += [asyncio.create_task(_belege(stopp, "kaufcheck", f"pref:{i}", True, bereit)) for i in range(8)]
    await asyncio.sleep(0.05)
    m = await _versuch("kaufcheck", "pref:neu", True)
    n = pc.ablehnungen_tag()
    check("Z2 33. Start (bevorzugt) bei 32 belegten -> gesamtgrenze +1",
          len(bereit) == 32 and m == "Der Dienst ist momentan ausgelastet."
          and n == {"gesamtgrenze": 1, "reservegrenze": 1, "kontogrenze": 0}, str(n))
    m = await _versuch("chat", "user:neu", False)
    n = pc.ablehnungen_tag()
    check("Z3 nicht bevorzugter Start bei vollem Pool zaehlt als gesamtgrenze",
          n == {"gesamtgrenze": 2, "reservegrenze": 1, "kontogrenze": 0}, str(n))
    stopp.set()
    await asyncio.gather(*aufgaben)

    stopp2 = asyncio.Event()
    bereit2: list[str] = []
    zwei = [asyncio.create_task(_belege(stopp2, "chat", "user:konto", False, bereit2)) for _ in range(2)]
    await asyncio.sleep(0.05)
    m = await _versuch("chat", "user:konto", False)
    n = pc.ablehnungen_tag()
    check("Z4 dritte Aktion desselben Kontos -> kontogrenze +1, eigene Meldung",
          m == "Für dieses Konto laufen bereits Analysen." and n == {"gesamtgrenze": 2, "reservegrenze": 1, "kontogrenze": 1}, str(n))
    stopp2.set()
    await asyncio.gather(*zwei)
    check("Z5 nach Freigabe sind alle Plaetze frei", pc._global_active == 0 and pc._other_active == 0 and not pc._active_by_key)

    # Z7: Zaehlfehler simulieren
    import app.usage_limit as ul
    original = ul.verbrauche_tag
    ul.verbrauche_tag = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db weg"))
    try:
        stopp3 = asyncio.Event()
        drei = [asyncio.create_task(_belege(stopp3, "chat", "user:k2", False, [])) for _ in range(2)]
        await asyncio.sleep(0.05)
        LOG.zeilen.clear()
        m = await _versuch("chat", "user:k2", False)
        check("Z7 Zaehlfehler: Ablehnung unveraendert, Fehler nur als Klasse geloggt, kein Platz belegt",
              m == "Für dieses Konto laufen bereits Analysen." and any("zaehlfehler=RuntimeError" in z for z in LOG.zeilen)
              and pc._active_by_key.get("user:k2") == 2)
        stopp3.set()
        await asyncio.gather(*drei)
    finally:
        ul.verbrauche_tag = original

    check("Z8 Ablage unter Systemschluessel je Tag; anderer Tag leer",
          stand_tag(pc.ABLEHNUNG_SCHLUESSEL, pc.ABLEHNUNG_RESERVE) == 1
          and pc.ablehnungen_tag("2000-01-01") == {"gesamtgrenze": 0, "reservegrenze": 0, "kontogrenze": 0})


asyncio.run(main())
print()
print(f"{len(FEHLER)} FEHLER" if FEHLER else "ALLE TESTS OK")
sys.exit(1 if FEHLER else 0)
