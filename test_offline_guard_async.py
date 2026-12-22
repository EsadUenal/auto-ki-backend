"""
Test: Die Netzsperre von scripts/test_isolated.py gilt auch für asynchrone Verbindungen.

Befund 22.12.2026: Unter Windows baut asyncio (ProactorEventLoop) Verbindungen über
ConnectEx auf, nicht über socket.socket.connect. httpx.AsyncClient (google-genai, Tavily)
lief deshalb an der Sperre vorbei. Geprüft wird ohne echten Außenkontakt:
  G1 Hostname (.invalid) über httpx.AsyncClient → OFFLINE_GUARD, kein DNS-/Verbindungsfehler
  G2 IP-Literal aus TEST-NET-1 (192.0.2.1) über httpx.AsyncClient → OFFLINE_GUARD
  G3 synchron über httpx.Client → OFFLINE_GUARD
  G4 asyncio.open_connection auf IP-Literal → OFFLINE_GUARD
  G5 socket.getaddrinfo für externen Namen → OFFLINE_GUARD; localhost bleibt auflösbar
  G6 asyncio-Ereignisschleife funktioniert weiter (interne Wecker-Sockets)
  G7 keine Zugangsdaten im Testprozess (Provider-Schlüssel leer, .env-Laden abgeschaltet)
  G8 Datenbank, Chroma und Backups liegen im Temp-Verzeichnis
  G9 Zugriff auf die lokale Live-Datenbank wird abgewiesen
Nur unter scripts/test_isolated.py sinnvoll (ohne Sperre wird die Datei übersprungen).

Ausführen:  python scripts/test_isolated.py test_offline_guard_async.py
"""
import asyncio
import os
import socket
import sys

import httpx

FEHLER = []


def check(name, cond):
    print(f"[{'OK' if cond else 'FEHLER'}] {name}")
    if not cond:
        FEHLER.append(name)


def _gesperrt(exc: BaseException | None) -> bool:
    """Sucht OFFLINE_GUARD in der Fehlerkette, auch in ExceptionGroups (anyio)."""
    offen, gesehen = [exc], set()
    while offen:
        e = offen.pop()
        if e is None or id(e) in gesehen:
            continue
        gesehen.add(id(e))
        if "OFFLINE_GUARD" in str(e) and not isinstance(e, BaseExceptionGroup):
            return True
        offen += [e.__cause__, e.__context__, *getattr(e, "exceptions", ())]
    return False


async def _async_get(url):
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            await c.get(url)
    except BaseException as exc:   # noqa: BLE001 - Art des Fehlers ist die Prüfaussage
        return exc
    return None


if os.environ.get("PYTHON_DOTENV_DISABLED") != "1":
    print("Übersprungen: nur unter scripts/test_isolated.py ausführen.")
    sys.exit(0)

check("G1 AsyncClient auf Hostnamen wird von der Netzsperre abgewiesen",
      _gesperrt(asyncio.run(_async_get("https://offline-guard-test.invalid/"))))
check("G2 AsyncClient auf IP-Literal wird von der Netzsperre abgewiesen",
      _gesperrt(asyncio.run(_async_get("http://192.0.2.1/"))))
try:
    with httpx.Client(timeout=3) as c:
        c.get("http://192.0.2.1/")
    fehler = None
except BaseException as exc:   # noqa: BLE001
    fehler = exc
check("G3 synchroner Client wird abgewiesen", _gesperrt(fehler))


async def _offen():
    try:
        await asyncio.wait_for(asyncio.open_connection("192.0.2.1", 80), 3)
    except BaseException as exc:   # noqa: BLE001
        return exc
    return None
check("G4 asyncio.open_connection wird abgewiesen", _gesperrt(asyncio.run(_offen())))
try:
    socket.getaddrinfo("offline-guard-test.invalid", 443)
    fehler = None
except BaseException as exc:   # noqa: BLE001
    fehler = exc
check("G5 Namensauflösung externer Namen gesperrt, localhost erlaubt",
      _gesperrt(fehler) and len(socket.getaddrinfo("localhost", 80)) > 0)


async def _schleife():
    await asyncio.sleep(0.01)
    return await asyncio.get_running_loop().run_in_executor(None, lambda: 42)
check("G6 Ereignisschleife und Executor laufen weiter", asyncio.run(_schleife()) == 42)

import sqlite3  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402
import dotenv  # noqa: E402

SCHLUESSEL = ("GEMINI_API_KEY", "TAVILY_API_KEY", "STRIPE_SECRET_KEY", "AUTO_KI_BREVO_API_KEY",
              "MOBILE_DE_USERNAME", "MOBILE_DE_PASSWORD")
check("G7 Provider-Schlüssel leer und .env-Laden abgeschaltet",
      all(os.environ.get(k, "") == "" for k in SCHLUESSEL) and dotenv.load_dotenv() is False)
tmp = Path(tempfile.gettempdir()).resolve()
pfade = [Path(os.environ[k]).resolve() for k in ("AUTO_KI_DB_PATH", "AUTO_KI_CHROMA_PATH", "AUTO_KI_DB_BACKUP_DIR")]
check("G8 Datenbank, Chroma und Backups im Temp-Verzeichnis", all(tmp in p.parents for p in pfade))
live = Path(os.environ.get("LOCALAPPDATA", "")) / "auto-ki-backend" / "auto_ki.db"
try:
    sqlite3.connect(str(live))
    fehler = None
except BaseException as exc:   # noqa: BLE001
    fehler = exc
check("G9 Zugriff auf die lokale Live-Datenbank wird abgewiesen", _gesperrt(fehler) or "live database" in str(fehler))

print()
print(f"{len(FEHLER)} FEHLER" if FEHLER else "ALLE TESTS OK")
sys.exit(1 if FEHLER else 0)
