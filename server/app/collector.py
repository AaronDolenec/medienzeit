"""FritzBox collector: polls TR-064 host list and records online intervals.

CLI: `python -m app.collector list` prints all hosts known to the FritzBox.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from typing import Callable, Iterable

from . import db
from .config import ConfigError, FritzSettings, Settings, load_fritz_settings, normalize_mac
from .db import Device

log = logging.getLogger(__name__)
logging.getLogger("fritzconnection").setLevel(logging.CRITICAL)  # we log failures ourselves

POLL_INTERVAL = 60
FRITZ_TIMEOUT = 15

HostsFetcher = Callable[[], list[dict]]

# Last successful host list (timestamp, hosts); used by the admin pages as a picker.
last_hosts: tuple[int, list[dict]] | None = None
_failing = False  # log outages once, not every minute


class FritzSource:
    """Lazily connects to the FritzBox; drops the connection after an error."""

    def __init__(self, settings: FritzSettings):
        self._settings = settings
        self._hosts = None

    def __call__(self) -> list[dict]:
        if self._hosts is None:
            from fritzconnection.lib.fritzhosts import FritzHosts

            self._hosts = FritzHosts(
                address=self._settings.address,
                user=self._settings.user,
                password=self._settings.password,
                timeout=FRITZ_TIMEOUT,
            )
        try:
            return self._hosts.get_hosts_attributes()
        except Exception:
            self._hosts = None
            raise


def online_devices(hosts: Iterable[dict], devices: Iterable[Device]) -> set[str]:
    """IDs of configured devices with at least one active MAC."""
    active = {
        normalize_mac(h.get("MACAddress") or "")
        for h in hosts
        if h.get("Active") is True
    }
    return {d.id for d in devices if active.intersection(d.macs)}


def record_poll(db_path, hosts: list[dict], now: int, retention_days: int) -> set[str]:
    with db.transaction(db_path) as conn:
        online = online_devices(hosts, db.list_devices(conn))
        for dev_id in sorted(online):
            db.extend_interval(conn, dev_id, "net", now)
        db.extend_interval(conn, db.FRITZ_DEVICE, "poll", now)
        deleted = db.purge_if_due(conn, now, retention_days)
    if deleted:
        log.info("retention: deleted %d old intervals", deleted)
    return online


def poll_once(
    settings: Settings,
    fetch_hosts: HostsFetcher,
    now_fn: Callable[[], float] = time.time,
) -> bool:
    """One poll cycle. Never raises (except BaseException like KeyboardInterrupt)."""
    global last_hosts, _failing
    try:
        hosts = fetch_hosts()
    except Exception as e:
        if not _failing:
            log.warning("FritzBox poll failed (logged once until it works again): %s: %s",
                        type(e).__name__, e)
        _failing = True
        return False
    if _failing:
        log.info("FritzBox reachable again")
        _failing = False
    now = int(now_fn())
    last_hosts = (now, hosts)
    try:
        record_poll(settings.db_path, hosts, now, settings.retention_days)
    except Exception:
        log.exception("storing poll result failed")
        return False
    return True


async def run(
    settings: Settings,
    fetch_hosts: HostsFetcher | None = None,
    interval: float = POLL_INTERVAL,
) -> None:
    """Background loop for the FastAPI lifespan. Runs until cancelled."""
    fetch_hosts = fetch_hosts or FritzSource(settings.fritz)
    loop = asyncio.get_running_loop()
    while True:
        started = loop.time()
        try:
            await asyncio.to_thread(poll_once, settings, fetch_hosts)
        except asyncio.CancelledError:
            raise
        except Exception:  # defensive; poll_once already catches
            log.exception("collector cycle failed")
        await asyncio.sleep(max(0.0, interval - (loop.time() - started)))


def _cli_list() -> int:
    try:
        fritz = load_fritz_settings()
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    try:
        hosts = FritzSource(fritz)()
    except Exception as e:
        print(f"FritzBox nicht erreichbar: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    rows = sorted(
        (
            (h.get("HostName") or "", h.get("IPAddress") or "", h.get("MACAddress") or "",
             "ja" if h.get("Active") else "nein")
            for h in hosts
        ),
        key=lambda r: r[0].lower(),
    )
    header = ("Name", "IP", "MAC", "aktiv")
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) if rows else len(header[i]) for i in range(4)]
    for r in (header, *rows):
        print("  ".join(v.ljust(w) for v, w in zip(r, widths)).rstrip())
    return 0


def main(argv: list[str]) -> int:
    if argv == ["list"]:
        return _cli_list()
    print("Verwendung: python -m app.collector list", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
