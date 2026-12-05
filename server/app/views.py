"""Day and week views: build plain view models from the database and render templates."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from . import db
from . import timeline as tl
from .config import Settings
from .db import Device

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

FRITZ_STALE = 300  # banner if the last successful FritzBox poll is older
POLL_VALID = 120  # a poll (FritzBox or client heartbeat) vouches for this long after it
WARN_MIN = 600  # "online but client silent" only from 10 min on
TOP_APPS = 8
PREV_EVENING_HOURS = 6  # day view starts at 18:00 the day before
CONTEXT_BEFORE = 86400  # look back this far to find sessions running into the day
CONTEXT_AFTER = 12 * 3600

router = APIRouter()


@dataclass
class Seg:
    left: float
    width: float
    cls: str  # use | gap | warn
    title: str


@dataclass
class Bar:
    segs: list[Seg]
    ticks: list[tuple[float, str]]
    midnight: float | None = None  # % position of the day start (day view)
    now: float | None = None  # % position of "now" if inside
    prev_label: str = ""
    day_label: str = ""


@dataclass
class SessionRow:
    range: str
    duration: str
    apps: str
    live: bool


@dataclass
class AppRow:
    label: str
    duration: str
    pct: float


@dataclass
class Card:
    device: Device
    status: str
    status_kind: str  # on | off | unknown
    total: str
    total_label: str
    bar: Bar
    sessions: list[SessionRow] = field(default_factory=list)
    apps: list[AppRow] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class WeekRow:
    day: date
    label: str
    bar: Bar
    total: str
    future: bool


@dataclass
class WeekCard:
    device: Device
    rows: list[WeekRow]
    total: str
    total_label: str
    apps: list[AppRow] = field(default_factory=list)


def parse_day(value: str | None, today: date) -> date:
    if not value:
        return today
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(400, "Ungültiges Datum") from None


def _app_rows(totals: list[tuple[str, int]], labels: dict[str, str]) -> list[AppRow]:
    if not totals:
        return []
    top = totals[0][1]
    return [
        AppRow(labels.get(exe, exe), tl.fmt_duration(secs), round(secs / top * 100, 1))
        for exe, secs in totals
    ]


def _label(exe: str, labels: dict[str, str]) -> str:
    return labels.get(exe, exe)


class Context:
    """Data needed by both views, read once per request."""

    def __init__(self, settings: Settings, conn, now: int):
        self.s = settings
        self.tz = settings.tz
        self.conn = conn
        self.now = now
        self.today = tl.local_date(now, self.tz)
        self.labels = db.app_labels(conn)
        last_poll = db.latest_interval(conn, db.FRITZ_DEVICE, "poll", now)
        self.last_poll_end = last_poll[1] if last_poll else None
        self.devices = db.list_devices(conn)
        self.uses_fritz = any(d.macs for d in self.devices)

    def fritz_stale(self) -> bool:
        return self.uses_fritz and (
            self.last_poll_end is None or self.now - self.last_poll_end > FRITZ_STALE
        )

    def fritz_coverage(self, lo: int, hi: int):
        rows = db.fetch_intervals(self.conn, db.FRITZ_DEVICE, "poll", lo - POLL_VALID, hi)
        return tl.extend(rows, POLL_VALID, self.now)

    def segs_tv(self, d: Device, lo: int, hi: int) -> list[Seg]:
        net = tl.cap(db.fetch_intervals(self.conn, d.id, "net", lo, hi), self.now)
        segs = [self._seg(s, e, "use", lo, hi, "im WLAN") for s, e in tl.clip(net, lo, hi)]
        for s, e in tl.gaps(self.fritz_coverage(lo, hi), lo, hi, self.now):
            segs.append(self._seg(s, e, "gap", lo, hi, "keine Daten"))
        return segs

    def laptop_warn(self, d: Device, lo: int, hi: int) -> list[tl.Interval]:
        """FritzBox sees the laptop online while the client is silent (only if MACs set)."""
        if not d.macs:
            return []
        net = tl.cap(db.fetch_intervals(self.conn, d.id, "net", lo, hi), self.now)
        beats = db.fetch_intervals(self.conn, d.id, "poll", lo - POLL_VALID, hi)
        silent = tl.subtract(net, tl.extend(beats, POLL_VALID, self.now))
        return [(s, e) for s, e in tl.clip(silent, lo, hi) if e - s >= WARN_MIN]

    def sessions(self, d: Device, lo: int, hi: int):
        rows = db.fetch_app_intervals(self.conn, d.id, lo - CONTEXT_BEFORE, hi + CONTEXT_AFTER)
        rows = [(s, min(e, self.now), a) for s, e, a in rows if s <= self.now]
        return rows, tl.build_sessions(rows)

    def segs_laptop(self, d: Device, sessions, lo: int, hi: int, ref: date) -> list[Seg]:
        segs = []
        for se in tl.overlapping(sessions, lo, hi):
            title = tl.fmt_range(se.start, se.end, self.tz, ref, self.today, False)
            segs.append(self._seg(se.start, se.end, "use", lo, hi, title))
        for s, e in self.laptop_warn(d, lo, hi):
            segs.append(self._seg(s, e, "warn", lo, hi, "im WLAN, Client meldet sich nicht"))
        return segs

    def _seg(self, s, e, cls, lo, hi, what) -> Seg:
        left, width = tl.positions([(s, max(e, s + 1))], lo, hi)[0]
        return Seg(left, width, cls, what)

    def now_pct(self, lo: int, hi: int) -> float | None:
        return tl.pct(self.now, lo, hi) if lo <= self.now < hi else None


def build_day(settings: Settings, conn, now: int, d: date) -> dict:
    ctx = Context(settings, conn, now)
    tz = ctx.tz
    lo, hi = tl.day_range(d, tz)
    view_lo = tl.local_ts(d, -PREV_EVENING_HOURS, tz)
    prev = d - timedelta(days=1)
    ticks = tl.ticks(d, (-6, 0, 6, 12, 18, 24), view_lo, hi, tz)

    def bar(segs):
        return Bar(
            segs=segs,
            ticks=ticks,
            midnight=tl.pct(lo, view_lo, hi),
            now=ctx.now_pct(view_lo, hi),
            prev_label=tl.day_word(prev, d, ctx.today) or tl.WEEKDAYS[prev.weekday()],
            day_label="heute" if d == ctx.today else tl.fmt_day_short(d),
        )

    cards = []
    for dev in ctx.devices:
        if dev.type == "tv":
            cards.append(_tv_card(ctx, dev, d, lo, hi, view_lo, bar))
        else:
            cards.append(_laptop_card(ctx, dev, d, lo, hi, view_lo, bar))

    return {
        "view": "day",
        "day": d,
        "title": tl.fmt_date(d),
        "is_today": d == ctx.today,
        "prev": d - timedelta(days=1),
        "next": d + timedelta(days=1) if d < ctx.today else None,
        "cards": cards,
        "fritz_stale": ctx.fritz_stale(),
        "fritz_last": tl.fmt_clock(ctx.last_poll_end, tz, ctx.today, ctx.today)
        if ctx.last_poll_end
        else None,
    }


def _tv_card(ctx: Context, dev: Device, d: date, lo, hi, view_lo, bar) -> Card:
    net = tl.cap(db.fetch_intervals(ctx.conn, dev.id, "net", lo - CONTEXT_BEFORE, hi), ctx.now)
    spans = tl.overlapping(net, lo, hi)
    online_now = (
        ctx.last_poll_end is not None
        and not ctx.fritz_stale()
        and bool(net)
        and net[-1][1] >= ctx.last_poll_end
    )
    rows = []
    for s, e in spans:
        live = online_now and (s, e) == net[-1]
        rows.append(
            SessionRow(
                tl.fmt_range(s, e, ctx.tz, d, ctx.today, live), tl.fmt_duration(e - s), "", live
            )
        )
    return Card(
        device=dev,
        status=_tv_status(ctx, dev, online_now),
        status_kind="unknown" if ctx.fritz_stale() else ("on" if online_now else "off"),
        total=tl.fmt_duration(tl.total(net, lo, hi)),
        total_label="im WLAN",
        bar=bar(ctx.segs_tv(dev, view_lo, hi)),
        sessions=rows,
    )


def _tv_status(ctx: Context, dev: Device, online_now: bool) -> str:
    if ctx.fritz_stale():
        return "Status unbekannt"
    last = db.latest_interval(ctx.conn, dev.id, "net", ctx.now)
    if online_now and last:
        return f"im WLAN seit {tl.fmt_clock(last[0], ctx.tz, ctx.today, ctx.today)}"
    if last:
        return f"offline seit {tl.fmt_clock(last[1], ctx.tz, ctx.today, ctx.today)}"
    return "offline"


def _laptop_card(ctx: Context, dev: Device, d: date, lo, hi, view_lo, bar) -> Card:
    rows, sessions = ctx.sessions(dev, view_lo, hi)
    live_end = ctx.now - tl.LIVE_SLACK
    day_sessions = []
    for se in tl.overlapping(sessions, lo, hi):
        live = se.end >= live_end
        apps = ", ".join(_label(exe, ctx.labels) for exe, _ in se.apps[:3])
        day_sessions.append(
            SessionRow(
                tl.fmt_range(se.start, se.end, ctx.tz, d, ctx.today, live),
                tl.fmt_duration(se.active),
                apps,
                live,
            )
        )
    active = tl.total(((s, e) for s, e, _ in rows), lo, hi)

    status, kind = _laptop_status(ctx, dev)
    notes = []
    seen = db.get_state(ctx.conn, f"agent_last_seen:{dev.id}")
    if seen is None:
        notes.append("Client hat sich noch nie gemeldet")
    else:
        notes.append(f"Client zuletzt gemeldet: {tl.fmt_clock(int(seen), ctx.tz, ctx.today, ctx.today)}")
    warnings = []
    if ctx.laptop_warn(dev, lo, hi):
        warnings.append("Laptop war im WLAN, aber der Client hat sich nicht gemeldet (markiert).")

    return Card(
        device=dev,
        status=status,
        status_kind=kind,
        total=tl.fmt_duration(active),
        total_label="aktiv",
        bar=bar(ctx.segs_laptop(dev, sessions, view_lo, hi, d)),
        sessions=day_sessions,
        apps=_app_rows(tl.app_totals(rows, lo, hi), ctx.labels),
        notes=notes,
        warnings=warnings,
    )


def _laptop_status(ctx: Context, dev: Device) -> tuple[str, str]:
    _, sessions = ctx.sessions(dev, ctx.now - 3600, ctx.now)
    if sessions and sessions[-1].end >= ctx.now - tl.LIVE_SLACK:
        return f"aktiv seit {tl.fmt_clock(sessions[-1].start, ctx.tz, ctx.today, ctx.today)}", "on"
    last = db.latest_interval(ctx.conn, dev.id, "app", ctx.now)
    if last:
        return f"zuletzt aktiv {tl.fmt_clock(min(last[1], ctx.now), ctx.tz, ctx.today, ctx.today)}", "off"
    return "noch keine Daten", "off"


def build_week(settings: Settings, conn, now: int, d: date) -> dict:
    ctx = Context(settings, conn, now)
    tz = ctx.tz
    monday = tl.week_start(d)
    days = [monday + timedelta(days=i) for i in range(7)]
    week_lo, week_hi = tl.day_start(monday, tz), tl.day_start(monday + timedelta(days=7), tz)

    cards = []
    for dev in ctx.devices:
        rows_out = []
        if dev.type == "laptop":
            app_rows, sessions = ctx.sessions(dev, week_lo, week_hi)
            week_total = tl.total(((s, e) for s, e, _ in app_rows), week_lo, week_hi)
            apps = _app_rows(tl.app_totals(app_rows, week_lo, week_hi), ctx.labels)[:TOP_APPS]
        else:
            net = tl.cap(db.fetch_intervals(conn, dev.id, "net", week_lo, week_hi), now)
            week_total = tl.total(net, week_lo, week_hi)
            apps = []
        for day in days:
            lo, hi = tl.day_range(day, tz)
            ticks = tl.ticks(day, (0, 6, 12, 18, 24), lo, hi, tz)
            if dev.type == "laptop":
                segs = ctx.segs_laptop(dev, sessions, lo, hi, day)
                secs = tl.total(((s, e) for s, e, _ in app_rows), lo, hi)
            else:
                segs = ctx.segs_tv(dev, lo, hi)
                secs = tl.total(net, lo, hi)
            future = lo > now
            label = "heute" if day == ctx.today else tl.fmt_day_short(day)
            rows_out.append(
                WeekRow(day, label, Bar(segs, ticks, now=ctx.now_pct(lo, hi)),
                        "–" if future else tl.fmt_duration(secs), future)
            )
        cards.append(
            WeekCard(dev, rows_out, tl.fmt_duration(week_total),
                     "aktiv" if dev.type == "laptop" else "im WLAN", apps)
        )

    iso = monday.isocalendar()
    return {
        "view": "week",
        "day": d,
        "title": f"KW {iso.week} · {monday:%d.%m.} – {days[-1]:%d.%m.%Y}",
        "is_today": monday == tl.week_start(ctx.today),
        "prev": monday - timedelta(days=7),
        "next": monday + timedelta(days=7) if days[-1] < ctx.today else None,
        "cards": cards,
        "fritz_stale": ctx.fritz_stale(),
        "fritz_last": tl.fmt_clock(ctx.last_poll_end, tz, ctx.today, ctx.today)
        if ctx.last_poll_end
        else None,
    }


def _render(request: Request, template: str, model: dict) -> HTMLResponse:
    return TEMPLATES.TemplateResponse(request, template, model)


@router.get("/", response_class=HTMLResponse)
def day_view(request: Request, d: str | None = None):
    settings: Settings = request.app.state.settings
    now = int(time.time())
    day = parse_day(d, tl.local_date(now, settings.tz))
    conn = db.connect(settings.db_path)
    try:
        model = build_day(settings, conn, now, day)
    finally:
        conn.close()
    return _render(request, "day.html", model)


@router.get("/week", response_class=HTMLResponse)
def week_view(request: Request, d: str | None = None):
    settings: Settings = request.app.state.settings
    now = int(time.time())
    day = parse_day(d, tl.local_date(now, settings.tz))
    conn = db.connect(settings.db_path)
    try:
        model = build_week(settings, conn, now, day)
    finally:
        conn.close()
    return _render(request, "week.html", model)
