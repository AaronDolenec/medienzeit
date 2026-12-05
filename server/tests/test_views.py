from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import db
from app.views import build_day, build_week

TZ = ZoneInfo("Europe/Berlin")
TODAY = date(2026, 12, 5)
YESTERDAY = TODAY - timedelta(days=1)


def ts(d, hour, minute=0):
    return int(datetime(d.year, d.month, d.day, hour, minute, tzinfo=TZ).timestamp())


NOW = ts(TODAY, 12)


def insert(settings, *rows, labels=()):
    with db.transaction(settings.db_path) as conn:
        conn.executemany(
            "INSERT INTO intervals (device, kind, app, start, end) VALUES (?, ?, ?, ?, ?)", rows
        )
        conn.executemany("INSERT INTO apps (exe, label) VALUES (?, ?)", labels)


def card(model, dev_id):
    return next(c for c in model["cards"] if c.device.id == dev_id)


def day(settings, d=TODAY, now=NOW):
    conn = db.connect(settings.db_path)
    try:
        return build_day(settings, conn, now, d)
    finally:
        conn.close()


@pytest.fixture
def fritz_ok(settings):
    insert(settings, (db.FRITZ_DEVICE, "poll", "", NOW - 7 * 86400, NOW))


def test_session_across_midnight_shown_whole(settings, fritz_ok):
    insert(
        settings,
        ("laptop", "app", "minecraft.exe", ts(YESTERDAY, 21), ts(TODAY, 0)),
        ("laptop", "app", "chrome.exe", ts(TODAY, 0), ts(TODAY, 2)),
        ("laptop", "poll", "", ts(YESTERDAY, 21), ts(TODAY, 2)),
        ("laptop", "net", "", ts(YESTERDAY, 21), ts(TODAY, 2)),
        labels=[("minecraft.exe", "Minecraft"), ("chrome.exe", "Google Chrome")],
    )
    c = card(day(settings), "laptop")
    assert c.total == "2 h 00 min"  # only today's part counts for the day total
    assert [(s.range, s.duration, s.apps, s.live) for s in c.sessions] == [
        ("gestern 21:00 – 02:00", "5 h 00 min", "Minecraft, Google Chrome", False)
    ]
    # 30-hour bar from 18:00 yesterday: one continuous segment from 10 % to 26.667 %
    assert [(s.left, s.width, s.cls) for s in c.bar.segs] == [(10.0, 16.667, "use")]
    assert c.bar.midnight == 20.0
    assert c.bar.prev_label == "gestern" and c.bar.day_label == "heute"
    assert c.status == "zuletzt aktiv 02:00"
    assert c.warnings == []

    # the same session seen from the previous day
    c_prev = card(day(settings, YESTERDAY), "laptop")
    assert c_prev.total == "3 h 00 min"
    assert c_prev.sessions[0].range == "21:00 – heute 02:00"


def test_live_session_and_status(settings, fritz_ok):
    insert(settings, ("laptop", "app", "chrome.exe", ts(TODAY, 9), NOW - 30))
    c = card(day(settings), "laptop")
    assert c.status == "aktiv seit 09:00" and c.status_kind == "on"
    assert c.sessions[0].range == "09:00 – jetzt" and c.sessions[0].live
    assert c.apps[0].label == "chrome.exe"  # no label known -> exe name
    assert c.bar.now == pytest.approx(60.0)


def test_future_client_end_is_capped(settings, fritz_ok):
    insert(settings, ("laptop", "app", "chrome.exe", NOW - 600, NOW + 200))
    assert card(day(settings), "laptop").total == "10 min"


def test_tv_status_online_offline_and_spans(settings, fritz_ok):
    insert(settings, ("tv", "net", "", ts(TODAY, 9, 14), ts(TODAY, 10, 34)))
    c = card(day(settings), "tv")
    assert c.status == "offline seit 10:34" and c.status_kind == "off"
    assert c.total == "1 h 20 min" and c.total_label == "im WLAN"
    assert c.sessions[0].range == "09:14 – 10:34"

    insert(settings, ("tv", "net", "", ts(TODAY, 11, 30), NOW))
    c = card(day(settings), "tv")
    assert c.status == "im WLAN seit 11:30" and c.status_kind == "on"
    assert c.sessions[-1].range == "11:30 – jetzt"


def test_fritz_outage_shows_gap_and_banner(settings):
    insert(
        settings,
        (db.FRITZ_DEVICE, "poll", "", ts(TODAY, 0), ts(TODAY, 10)),
        (db.FRITZ_DEVICE, "poll", "", ts(TODAY, 11), ts(TODAY, 11, 50)),
    )
    m = day(settings)
    assert m["fritz_stale"] and m["fritz_last"] == "11:50"
    c = card(m, "tv")
    assert c.status == "Status unbekannt" and c.status_kind == "unknown"
    gaps = [s for s in c.bar.segs if s.cls == "gap"]
    # before the first poll (18:00-00:00), 10:02-11:00, and since the last poll (11:52-now)
    assert [(g.left, g.width) for g in gaps] == [(0.0, 20.0), (53.444, 3.222 + 0.001), (59.556, 0.444)]


def test_laptop_online_but_client_silent(settings, fritz_ok):
    insert(settings, ("laptop", "net", "", ts(TODAY, 8), ts(TODAY, 8, 30)))
    c = card(day(settings), "laptop")
    assert [s.cls for s in c.bar.segs] == ["warn"]
    assert c.warnings

    # with client heartbeats covering the time there is no warning
    insert(settings, ("laptop", "poll", "", ts(TODAY, 8), ts(TODAY, 8, 30)))
    c = card(day(settings), "laptop")
    assert c.warnings == [] and c.bar.segs == []


def test_short_silence_is_not_flagged(settings, fritz_ok):
    insert(settings, ("laptop", "net", "", ts(TODAY, 8), ts(TODAY, 8, 9)))
    assert card(day(settings), "laptop").warnings == []


def test_laptop_without_macs_never_warns(settings, fritz_ok):
    insert(settings, ("laptop-2", "net", "", ts(TODAY, 8), ts(TODAY, 9)))
    assert card(day(settings), "laptop-2").warnings == []


def test_client_last_seen_note(settings, fritz_ok):
    with db.transaction(settings.db_path) as conn:
        db.set_state(conn, "agent_last_seen:laptop", str(ts(TODAY, 11, 59)))
    assert card(day(settings), "laptop").notes == ["Client zuletzt gemeldet: 11:59"]
    assert card(day(settings), "laptop-2").notes == ["Client hat sich noch nie gemeldet"]


def test_week_rows_and_totals(settings, fritz_ok):
    insert(
        settings,
        ("laptop", "app", "minecraft.exe", ts(date(2026, 12, 1), 22), ts(date(2026, 12, 2), 1)),
        labels=[("minecraft.exe", "Minecraft")],
    )
    conn = db.connect(settings.db_path)
    m = build_week(settings, conn, NOW, TODAY)
    conn.close()
    c = card(m, "laptop")
    assert m["title"] == "KW 49 · 30.11. – 06.12.2026"
    sums = {r.label: r.total for r in c.rows}
    assert sums["Di 01.12."] == "2 h 00 min" and sums["Mi 02.12."] == "1 h 00 min"
    assert sums["So 06.12."] == "–" and sums["heute"] == "0 min"
    assert c.total == "3 h 00 min" and c.apps[0].label == "Minecraft"
    # evening ends at the right edge of Tuesday, continues at the left edge of Wednesday
    tue = next(r for r in c.rows if r.label == "Di 01.12.").bar.segs[0]
    wed = next(r for r in c.rows if r.label == "Mi 02.12.").bar.segs[0]
    assert tue.left + tue.width == 100.0 and wed.left == 0.0
    assert m["next"] is None


@pytest.mark.parametrize("d", ["2026-03-29", "2026-10-25"])
def test_dst_days_render(settings, fritz_ok, d):
    dd = date.fromisoformat(d)
    insert(settings, ("laptop", "app", "chrome.exe", ts(dd, 1), ts(dd, 4)))
    c = card(day(settings, dd), "laptop")
    assert c.total == ("2 h 00 min" if dd.month == 3 else "4 h 00 min")


def test_routes(client, fritz_ok):
    r = client.get("/")
    assert r.status_code == 200 and "Medienzeit" in r.text
    assert 'http-equiv="refresh"' in r.text
    assert "status-" in r.text  # current status only on today's view
    r = client.get("/?d=2026-03-29")
    assert r.status_code == 200 and 'http-equiv="refresh"' not in r.text
    assert "status-" not in r.text
    assert client.get("/week?d=2026-10-25").status_code == 200
    assert client.get("/?d=kaputt").status_code == 400
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/static/style.css").status_code == 200
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
