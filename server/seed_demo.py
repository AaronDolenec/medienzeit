"""Fill the database with demo devices and plausible data for the last 14 days.

Usage: python seed_demo.py [--force]
Refuses to touch a database that already contains devices or intervals unless --force is given.
"""

from __future__ import annotations

import random
import sys
import time
from datetime import timedelta

from app import db
from app import timeline as tl
from app.config import ConfigError, load_settings

DAYS = 14
APPS = [
    ("minecraft.exe", "Minecraft", 5),
    ("chrome.exe", "Google Chrome", 6),
    ("robloxplayerbeta.exe", "Roblox", 3),
    ("spotify.exe", "Spotify", 1),
    ("winword.exe", "Microsoft Word", 1),
    ("discord.exe", "Discord", 2),
    ("netflix.exe", "Netflix", 1),
    ("explorer.exe", "Windows-Explorer", 1),
    ("steam.exe", "Steam", 1),
    ("vlc.exe", "VLC media player", 1),
]


def laptop_session(rng, start: int, end: int) -> list[tuple[int, int, str]]:
    """App segments between start and end with small pauses."""
    out, t = [], start
    while t < end:
        exe = rng.choices([a[0] for a in APPS], weights=[a[2] for a in APPS])[0]
        seg_end = min(end, t + rng.randint(120, 1800))
        out.append((t, seg_end, exe))
        t = seg_end + rng.choice([0, 0, 0, 5, 30, 90, 240])
    return out


def main(argv: list[str]) -> int:
    try:
        settings = load_settings()
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    db.init_db(settings.db_path)
    conn = db.connect(settings.db_path)
    existing = conn.execute(
        "SELECT (SELECT COUNT(*) FROM intervals) + (SELECT COUNT(*) FROM devices)"
    ).fetchone()[0]
    if existing and "--force" not in argv:
        print("Datenbank enthält bereits Daten. Abbruch (--force zum Überschreiben).")
        return 1
    devices = [
        db.Device("demo-tv", "Fernseher", "tv", ("AA:BB:CC:DD:EE:FF",)),
        db.Device("demo-laptop", "Laptop", "laptop", ("11:22:33:44:55:66",)),
        db.Device("demo-laptop2", "Laptop (alt)", "laptop", ()),
    ]

    tz = settings.tz
    now = int(time.time())
    today = tl.local_date(now, tz)
    rng = random.Random(42)
    rows: list[tuple[str, str, str, int, int]] = []

    def at(day, hour, minute=0):
        return tl.local_ts(day, 0, tz) + hour * 3600 + minute * 60

    first = today - timedelta(days=DAYS)
    gap_day = today - timedelta(days=3)
    gap = (at(gap_day, 16, 10), at(gap_day, 16, 45))
    rows.append((db.FRITZ_DEVICE, "poll", "", tl.day_start(first, tz), gap[0]))
    rows.append((db.FRITZ_DEVICE, "poll", "", gap[1], now))

    for dev_index, dev in enumerate(devices):
        for i in range(DAYS + 1):
            day = first + timedelta(days=i)
            spans: list[tuple[int, int]] = []
            if dev.type == "tv":
                if rng.random() < 0.8:
                    spans.append((at(day, 18, rng.randint(0, 50)), at(day, 19, rng.randint(30, 59))))
                if day.weekday() >= 5:
                    spans.append((at(day, 9, rng.randint(0, 30)), at(day, 10, rng.randint(0, 50))))
                for s, e in spans:
                    if s < now:
                        rows.append((dev.id, "net", "", s, min(e, now)))
                continue

            primary = dev_index == next(j for j, d in enumerate(devices) if d.type == "laptop")
            if primary:
                spans.append((at(day, 15, rng.randint(0, 40)), at(day, 16, rng.randint(10, 50))))
                if i % 2 == 0 or day == today - timedelta(days=1):
                    late = rng.randint(0, 2) if day != today - timedelta(days=1) else 2
                    spans.append((at(day, 21, rng.randint(0, 20)), at(day, 23 + late, rng.randint(5, 55))))
                if day == today:
                    spans.append((at(day, 9, 2), at(day, 11, 30)))
            elif rng.random() < 0.4:
                spans.append((at(day, 17, rng.randint(0, 30)), at(day, 18, rng.randint(0, 40))))

            for s, e in spans:
                if s >= now:
                    continue
                e = min(e, now)
                for seg in laptop_session(rng, s, e):
                    rows.append((dev.id, "app", seg[2], seg[0], seg[1]))
                on = (s - 300, min(e + 600, now))
                rows.append((dev.id, "poll", "", *on))
                if dev.macs:
                    rows.append((dev.id, "net", "", *on))

            if dev.macs and day == today - timedelta(days=2):
                # laptop in WLAN while the client was not running
                rows.append((dev.id, "net", "", at(day, 19, 5), at(day, 19, 50)))

    with db.transaction(settings.db_path) as tx:
        for table in ("intervals", "apps", "devices", "state"):
            tx.execute(f"DELETE FROM {table}")
        tx.executemany(
            "INSERT INTO devices (id, name, type, macs, created) VALUES (?, ?, ?, ?, ?)",
            [(d.id, d.name, d.type, ",".join(d.macs), now + i) for i, d in enumerate(devices)],
        )
        tx.executemany(
            "INSERT OR REPLACE INTO intervals (device, kind, app, start, end) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        tx.executemany("INSERT OR REPLACE INTO apps (exe, label) VALUES (?, ?)", [a[:2] for a in APPS])
        for dev in (d for d in devices if d.type == "laptop"):
            db.set_state(tx, f"agent_last_seen:{dev.id}", str(now - 40))
    conn.close()
    print(f"{len(rows)} Demo-Intervalle geschrieben nach {settings.db_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
