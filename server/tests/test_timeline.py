from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from app import timeline as tl

TZ = ZoneInfo("Europe/Berlin")
H = 3600


def ts(d, hour, minute=0):
    return int(datetime(d.year, d.month, d.day, hour, minute, tzinfo=TZ).timestamp())


@pytest.mark.parametrize(
    "d, hours",
    [(date(2026, 12, 5), 24), (date(2026, 3, 29), 23), (date(2026, 10, 25), 25)],
)
def test_day_length_from_timestamps(d, hours):
    lo, hi = tl.day_range(d, TZ)
    assert hi - lo == hours * H


def test_interval_split_at_midnight():
    d1, d2 = date(2026, 12, 4), date(2026, 12, 5)
    iv = [(ts(d1, 23), ts(d2, 1))]
    assert tl.total(iv, *tl.day_range(d1, TZ)) == H
    assert tl.total(iv, *tl.day_range(d2, TZ)) == H


def test_dst_spring_forward_2026_03_29():
    d = date(2026, 3, 29)
    lo, hi = tl.day_range(d, TZ)
    # 01:00 to 04:00 local is only 2 real hours on this day
    assert tl.total([(ts(d, 1), ts(d, 4))], lo, hi) == 2 * H
    # whole day online = 23 h
    assert tl.total([(lo - H, hi + H)], lo, hi) == 23 * H
    # 12:00 lies at 11/23 of the day
    assert tl.ticks(d, (0, 12, 24), lo, hi, TZ) == [(0.0, "0"), (round(11 / 23 * 100, 3), "12"), (100.0, "24")]


def test_dst_fall_back_2026_10_25():
    d = date(2026, 10, 25)
    lo, hi = tl.day_range(d, TZ)
    assert tl.total([(ts(d, 1), ts(d, 4))], lo, hi) == 4 * H
    assert tl.total([(lo - H, hi + H)], lo, hi) == 25 * H
    assert tl.ticks(d, (12,), lo, hi, TZ) == [(round(13 / 25 * 100, 3), "12")]


def test_overlaps_are_merged_before_summing():
    assert tl.merge([(5, 20), (0, 10), (30, 40), (40, 45)]) == [(0, 20), (30, 45)]
    assert tl.total([(0, 100), (50, 150), (50, 60)], 0, 1000) == 150
    rows = [(0, 100, "a.exe"), (50, 150, "a.exe"), (0, 30, "b.exe")]
    assert tl.app_totals(rows, 0, 1000) == [("a.exe", 150), ("b.exe", 30)]


def test_merge_with_gap():
    assert tl.merge([(0, 10), (610, 700)], gap=600) == [(0, 700)]
    assert tl.merge([(0, 10), (611, 700)], gap=600) == [(0, 10), (611, 700)]


def test_sessions_bridge_pauses_up_to_10_minutes():
    rows = [
        (0, 1000, "minecraft.exe"),
        (1600, 2000, "chrome.exe"),     # 600 s pause -> same session
        (2601, 3000, "chrome.exe"),     # 601 s pause -> new session
    ]
    s = tl.build_sessions(rows)
    assert [(x.start, x.end) for x in s] == [(0, 2000), (2601, 3000)]
    assert s[0].active == 1400  # pause excluded
    assert s[0].apps == [("minecraft.exe", 1000), ("chrome.exe", 400)]


def test_subtract_and_gaps():
    assert tl.subtract([(0, 100)], [(10, 20), (50, 60)]) == [(0, 10), (20, 50), (60, 100)]
    assert tl.subtract([(0, 100)], [(0, 100)]) == []
    assert tl.gaps([(0, 100), (130, 300)], 0, 1000, now=500) == [(300, 500)]  # 30 s gap ignored
    assert tl.gaps([], 0, 1000, now=-5) == []


def test_cap_and_extend():
    assert tl.cap([(0, 100), (200, 300)], now=50) == [(0, 50)]
    assert tl.extend([(0, 100)], 120, now=150) == [(0, 150)]


def test_overlapping_includes_zero_length_inside():
    assert tl.overlapping([(5, 5), (10, 10), (0, 3)], 4, 10) == [(5, 5)]


def test_formatting():
    assert tl.fmt_duration(0) == "0 min"
    assert tl.fmt_duration(30) == "< 1 min"
    assert tl.fmt_duration(45 * 60) == "45 min"
    assert tl.fmt_duration(5 * H + 9 * 60 + 59) == "5 h 09 min"
    today = date(2026, 12, 5)
    assert tl.fmt_clock(ts(date(2026, 12, 4), 21, 4), TZ, today, today) == "gestern 21:04"
    assert tl.fmt_clock(ts(today, 9, 2), TZ, today, today) == "09:02"
    # viewing an older day: neighbours by weekday, today as "heute"
    past = date(2026, 12, 1)
    assert tl.fmt_clock(ts(date(2026, 11, 30), 22), TZ, past, today) == "Mo 22:00"
    assert tl.fmt_clock(ts(today, 1), TZ, date(2026, 12, 4), today) == "heute 01:00"
    assert tl.fmt_date(today) == "Sa 05.12.2026"
