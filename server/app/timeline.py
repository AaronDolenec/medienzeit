"""Pure time calculations for the views. All timestamps are unix seconds (UTC)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Iterable, Sequence
from zoneinfo import ZoneInfo

Interval = tuple[int, int]
AppInterval = tuple[int, int, str]  # start, end, exe

SESSION_PAUSE = 600  # pauses up to 10 min do not split a laptop session
LIVE_SLACK = 180  # data this fresh counts as "now" (client sends every 60 s)
WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")


# --- day boundaries -------------------------------------------------------

def day_start(d: date, tz: ZoneInfo) -> int:
    return int(datetime.combine(d, time(0), tzinfo=tz).timestamp())


def day_range(d: date, tz: ZoneInfo) -> Interval:
    """Local day as [start, end); 23 or 25 hours long on DST change days."""
    return day_start(d, tz), day_start(d + timedelta(days=1), tz)


def local_ts(d: date, hour: int, tz: ZoneInfo) -> int:
    """Timestamp of a local wall-clock hour on day d (hour may be 24 or negative)."""
    d2 = d + timedelta(days=hour // 24)
    return int(datetime.combine(d2, time(hour % 24), tzinfo=tz).timestamp())


def local_date(ts: int, tz: ZoneInfo) -> date:
    return datetime.fromtimestamp(ts, tz).date()


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


# --- interval algebra -----------------------------------------------------

def merge(intervals: Iterable[Interval], gap: int = 0) -> list[Interval]:
    """Sort and merge intervals that overlap or are at most `gap` seconds apart."""
    out: list[list[int]] = []
    for s, e in sorted(intervals):
        if e < s:
            continue
        if out and s <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def clip(intervals: Iterable[Interval], lo: int, hi: int) -> list[Interval]:
    """Intersect with [lo, hi); drops empty results."""
    out = []
    for s, e in intervals:
        s2, e2 = max(s, lo), min(e, hi)
        if e2 > s2:
            out.append((s2, e2))
    return out


def subtract(a: Iterable[Interval], b: Iterable[Interval]) -> list[Interval]:
    """Parts of `a` not covered by `b`."""
    b = merge(b)
    out = []
    for s, e in merge(a):
        cur = s
        for bs, be in b:
            if be <= cur or bs >= e:
                continue
            if bs > cur:
                out.append((cur, bs))
            cur = max(cur, be)
            if cur >= e:
                break
        if cur < e:
            out.append((cur, e))
    return out


def total(intervals: Iterable[Interval], lo: int, hi: int) -> int:
    return sum(e - s for s, e in clip(merge(intervals), lo, hi))


def cap(intervals: Iterable[Interval], now: int) -> list[Interval]:
    """Cut intervals at `now` (the client may report slightly into the future)."""
    return [(s, min(e, now)) for s, e in intervals if s <= now]


def extend(intervals: Iterable[Interval], by: int, now: int) -> list[Interval]:
    """Coverage of a periodic signal: each interval is valid `by` seconds past its end."""
    return [(s, min(e + by, now)) for s, e in intervals]


def gaps(coverage: Iterable[Interval], lo: int, hi: int, now: int, min_len: int = 60) -> list[Interval]:
    """Time in [lo, min(hi, now)) not covered, ignoring gaps shorter than min_len."""
    end = min(hi, now)
    if end <= lo:
        return []
    return [(s, e) for s, e in subtract([(lo, end)], coverage) if e - s >= min_len]


# --- laptop sessions ------------------------------------------------------

@dataclass
class Session:
    start: int
    end: int
    active: int = 0  # seconds of real activity (pauses excluded)
    apps: list[tuple[str, int]] = field(default_factory=list)  # exe, seconds; desc


def app_totals(rows: Iterable[AppInterval], lo: int, hi: int) -> list[tuple[str, int]]:
    """Active seconds per program within [lo, hi), descending."""
    per_app: dict[str, list[Interval]] = defaultdict(list)
    for s, e, exe in rows:
        per_app[exe].append((s, e))
    totals = [(exe, total(iv, lo, hi)) for exe, iv in per_app.items()]
    return sorted((t for t in totals if t[1] > 0), key=lambda t: (-t[1], t[0]))


def build_sessions(rows: Sequence[AppInterval], pause: int = SESSION_PAUSE) -> list[Session]:
    """Group app segments into sessions; pauses up to `pause` seconds are bridged."""
    spans = merge(((s, e) for s, e, _ in rows), gap=pause)
    sessions = []
    for s, e in spans:
        inside = [r for r in rows if r[0] >= s and r[1] <= e]
        sessions.append(
            Session(
                start=s,
                end=e,
                active=total(((a, b) for a, b, _ in inside), s, e),
                apps=app_totals(inside, s, e),
            )
        )
    return sessions


def overlapping(items: Iterable, lo: int, hi: int) -> list:
    """Items with .start/.end (or tuples) touching [lo, hi). Zero-length items count if inside."""
    out = []
    for it in items:
        s, e = (it.start, it.end) if hasattr(it, "start") else (it[0], it[1])
        if s < hi and (e > lo or (e == s and s >= lo)):
            out.append(it)
    return out


# --- positions for bars ---------------------------------------------------

def pct(ts: int, lo: int, hi: int) -> float:
    return round(min(max((ts - lo) / (hi - lo), 0.0), 1.0) * 100, 3)


def positions(intervals: Iterable[Interval], lo: int, hi: int) -> list[tuple[float, float]]:
    """(left %, width %) of each interval clipped to [lo, hi)."""
    out = []
    for s, e in clip(intervals, lo, hi):
        left = pct(s, lo, hi)
        out.append((left, round(pct(e, lo, hi) - left, 3)))
    return out


def ticks(d: date, hours: Iterable[int], lo: int, hi: int, tz: ZoneInfo) -> list[tuple[float, str]]:
    """Axis marks at local wall-clock hours relative to day d (e.g. -6 = 18:00 the day before)."""
    return [(pct(local_ts(d, h, tz), lo, hi), f"{h % 24 if h % 24 or h == 0 else 24}") for h in hours]


# --- formatting (German UI) -----------------------------------------------

def fmt_duration(seconds: int) -> str:
    if seconds <= 0:
        return "0 min"
    if seconds < 60:
        return "< 1 min"
    minutes = seconds // 60
    h, m = divmod(minutes, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def fmt_date(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]} {d:%d.%m.%Y}"


def fmt_day_short(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]} {d:%d.%m.}"


def day_word(d: date, ref: date, today: date) -> str:
    """'' for the reference day, 'gestern'/'heute' near today, weekday otherwise."""
    if d == ref:
        return ""
    if ref == today and d == today - timedelta(days=1):
        return "gestern"
    if d == today:
        return "heute"
    return WEEKDAYS[d.weekday()]


def fmt_clock(ts: int, tz: ZoneInfo, ref: date, today: date) -> str:
    dt = datetime.fromtimestamp(ts, tz)
    word = day_word(dt.date(), ref, today)
    return f"{word} {dt:%H:%M}" if word else f"{dt:%H:%M}"


def fmt_range(s: int, e: int, tz: ZoneInfo, ref: date, today: date, live: bool) -> str:
    end = "jetzt" if live else fmt_clock(e, tz, ref, today)
    return f"{fmt_clock(s, tz, ref, today)} – {end}"
