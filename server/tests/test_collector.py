import asyncio
import sqlite3

import pytest

from app import collector, db

T0 = 1_790_000_000
TV = "AA:BB:CC:DD:EE:FF"
LAPTOP_WLAN = "11:22:33:44:55:66"
LAPTOP_LAN = "11:22:33:44:55:77"


class FakeFritz:
    """Mocked FritzBox: `active` is the set of active MACs, `down` simulates an outage."""

    def __init__(self):
        self.active: set[str] = set()
        self.down = False
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if self.down:
            raise ConnectionError("fritzbox unreachable")
        hosts = [
            {"MACAddress": m, "Active": m in self.active, "HostName": "x", "IPAddress": "1.1.1.1"}
            for m in (TV, LAPTOP_WLAN, LAPTOP_LAN)
        ]
        # an unknown, active host which must be ignored
        hosts.append({"MACAddress": "DE:AD:BE:EF:00:01", "Active": True})
        return hosts


def rows(settings, device=None, kind=None):
    conn = sqlite3.connect(settings.db_path)
    q = "SELECT device, kind, start, end FROM intervals WHERE 1=1"
    args = []
    if device:
        q += " AND device = ?"
        args.append(device)
    if kind:
        q += " AND kind = ?"
        args.append(kind)
    out = conn.execute(q + " ORDER BY device, start", args).fetchall()
    conn.close()
    return [(s, e) for _, _, s, e in out] if device else out


def poll(settings, fritz, t):
    return collector.poll_once(settings, fritz, now_fn=lambda: t)


def test_session_extends_and_ends(settings):
    f = FakeFritz()
    f.active = {TV}
    for i in range(5):  # online 4 minutes
        assert poll(settings, f, T0 + 60 * i)
    f.active = set()
    for i in range(5, 10):  # offline: interval must not grow
        assert poll(settings, f, T0 + 60 * i)
    assert rows(settings, "tv", "net") == [(T0, T0 + 240)]
    assert rows(settings, "laptop", "net") == []
    # poll coverage is continuous over all successful polls
    assert rows(settings, db.FRITZ_DEVICE, "poll") == [(T0, T0 + 540)]


def test_new_session_after_more_than_180s(settings):
    f = FakeFritz()
    f.active = {TV}
    poll(settings, f, T0)
    poll(settings, f, T0 + 60)
    f.active = set()
    poll(settings, f, T0 + 120)
    poll(settings, f, T0 + 180)
    poll(settings, f, T0 + 240)
    f.active = {TV}
    poll(settings, f, T0 + 300)  # 240 s since last online -> new interval
    assert rows(settings, "tv", "net") == [(T0, T0 + 60), (T0 + 300, T0 + 300)]


def test_short_offline_blip_is_bridged(settings):
    f = FakeFritz()
    f.active = {TV}
    poll(settings, f, T0)
    f.active = set()
    poll(settings, f, T0 + 60)
    poll(settings, f, T0 + 120)
    f.active = {TV}
    poll(settings, f, T0 + 180)  # exactly 180 s -> still the same interval
    assert rows(settings, "tv", "net") == [(T0, T0 + 180)]


def test_mac_case_insensitive_and_multiple_macs(settings):
    f = FakeFritz()
    f.active = {LAPTOP_WLAN}
    poll(settings, f, T0)
    f.active = {LAPTOP_LAN}  # switched to LAN cable: same device stays online
    poll(settings, f, T0 + 60)
    hosts = [{"MACAddress": "aa:bb:cc:dd:ee:ff", "Active": True}]
    conn = db.connect(settings.db_path)
    assert collector.online_devices(hosts, db.list_devices(conn)) == {"tv"}
    conn.close()
    # a laptop without MACs is never derived from the FritzBox
    assert rows(settings, "laptop-2") == []
    assert rows(settings, "laptop", "net") == [(T0, T0 + 60)]


def test_unknown_hosts_are_not_stored(settings):
    f = FakeFritz()
    poll(settings, f, T0)
    devices = {r[0] for r in rows(settings)}
    assert devices == {db.FRITZ_DEVICE}


def test_fritzbox_outage_creates_data_gap(settings):
    f = FakeFritz()
    f.active = {TV}
    poll(settings, f, T0)
    poll(settings, f, T0 + 60)
    f.down = True
    for i in range(2, 7):  # 5 failed polls: nothing is written, nothing raises
        assert poll(settings, f, T0 + 60 * i) is False
    assert rows(settings, db.FRITZ_DEVICE, "poll") == [(T0, T0 + 60)]
    f.down = False
    poll(settings, f, T0 + 420)
    assert rows(settings, db.FRITZ_DEVICE, "poll") == [(T0, T0 + 60), (T0 + 420, T0 + 420)]
    assert rows(settings, "tv", "net") == [(T0, T0 + 60), (T0 + 420, T0 + 420)]


def test_short_outage_within_180s_is_bridged(settings):
    f = FakeFritz()
    f.active = {TV}
    poll(settings, f, T0)
    f.down = True
    poll(settings, f, T0 + 60)
    poll(settings, f, T0 + 120)
    f.down = False
    poll(settings, f, T0 + 180)
    assert rows(settings, db.FRITZ_DEVICE, "poll") == [(T0, T0 + 180)]
    assert rows(settings, "tv", "net") == [(T0, T0 + 180)]


def test_db_error_does_not_raise(settings, tmp_path):
    from dataclasses import replace

    broken = replace(settings, db_path=tmp_path / "no" / "such" / "dir.db")
    assert poll(broken, FakeFritz(), T0) is False


def test_retention_purge_runs_once_a_day(settings):
    old_start = T0 - 100 * 86400
    with db.transaction(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO intervals (device, kind, start, end) VALUES ('tv','net',?,?)",
            (old_start, old_start + 60),
        )
    f = FakeFritz()
    poll(settings, f, T0)
    assert rows(settings, "tv", "net") == []
    with db.transaction(settings.db_path) as conn:
        conn.execute(
            "INSERT INTO intervals (device, kind, start, end) VALUES ('tv','net',?,?)",
            (old_start, old_start + 60),
        )
    poll(settings, f, T0 + 3600)  # not due yet
    assert rows(settings, "tv", "net") == [(old_start, old_start + 60)]
    poll(settings, f, T0 + 86400)
    assert rows(settings, "tv", "net") == []


def test_run_loop_survives_errors_and_cancels(settings):
    f = FakeFritz()
    f.down = True

    async def main():
        task = asyncio.create_task(collector.run(settings, f, interval=0.01))
        await asyncio.sleep(0.1)
        f.down = False
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert f.calls >= 3
    assert rows(settings, db.FRITZ_DEVICE, "poll")  # recovered and recorded


def test_cli_list_without_config(monkeypatch, capsys):
    for k in ("FRITZ_ADDRESS", "FRITZ_USER", "FRITZ_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    assert collector.main(["list"]) == 2
    assert "FRITZ_ADDRESS" in capsys.readouterr().err


def test_cli_list_output(monkeypatch, capsys):
    monkeypatch.setenv("FRITZ_ADDRESS", "1.2.3.4")
    monkeypatch.setenv("FRITZ_USER", "u")
    monkeypatch.setenv("FRITZ_PASSWORD", "p")
    hosts = [
        {"HostName": "fernseher", "IPAddress": "192.168.178.20", "MACAddress": TV, "Active": True},
        {"HostName": "Laptop", "IPAddress": "", "MACAddress": LAPTOP_WLAN, "Active": False},
    ]
    monkeypatch.setattr(collector.FritzSource, "__call__", lambda self: hosts)
    assert collector.main(["list"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["Name", "IP", "MAC", "aktiv"]
    assert out[1].split() == ["fernseher", "192.168.178.20", TV, "ja"]
    assert out[2].split() == ["Laptop", LAPTOP_WLAN, "nein"]


def test_devices_are_read_from_db_each_cycle(settings):
    f = FakeFritz()  # DE:AD:BE:EF:00:01 is always active but not yet configured
    poll(settings, f, T0)
    assert rows(settings, "new", "net") == []
    with db.transaction(settings.db_path) as conn:
        conn.execute("INSERT INTO devices (id, name, type, macs, created) "
                     "VALUES ('new', 'Konsole', 'tv', 'DE:AD:BE:EF:00:01', 9)")
    poll(settings, f, T0 + 60)
    assert rows(settings, "new", "net") == [(T0 + 60, T0 + 60)]


def test_last_hosts_cached_for_admin(settings):
    f = FakeFritz()
    poll(settings, f, T0)
    ts, hosts = collector.last_hosts
    assert ts == T0 and len(hosts) == 4
    f.down = True
    poll(settings, f, T0 + 60)
    assert collector.last_hosts[0] == T0  # failed poll keeps the last good list
