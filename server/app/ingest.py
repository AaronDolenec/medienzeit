"""POST /api/ingest: app segments and heartbeats from the Windows client."""

from __future__ import annotations

import json
import re
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import db
from .config import Settings

router = APIRouter()

MAX_BODY = 256 * 1024
MAX_SEGMENTS = 500
MAX_SEGMENT_LEN = 86400
FUTURE_SLACK = 300
MAX_TEXT = 128
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class Invalid(Exception):
    pass


def _error(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_TEXT or _CONTROL.search(value):
        raise Invalid(f"{field}: 1-{MAX_TEXT} printable characters required")
    return value


def _int(value, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise Invalid(f"{field}: integer required")
    return value


def validate(payload, now: int, retention_days: int) -> list[tuple[int, int, str, str]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("segments"), list):
        raise Invalid("object with 'segments' list required")
    segments = payload["segments"]
    if len(segments) > MAX_SEGMENTS:
        raise Invalid(f"at most {MAX_SEGMENTS} segments")
    oldest = now - retention_days * 86400
    out = []
    for i, seg in enumerate(segments):
        if not isinstance(seg, dict):
            raise Invalid(f"segment {i}: object required")
        start, end = _int(seg.get("start"), f"segment {i} start"), _int(seg.get("end"), f"segment {i} end")
        if not 0 <= end - start <= MAX_SEGMENT_LEN:
            raise Invalid(f"segment {i}: 0 <= end-start <= {MAX_SEGMENT_LEN}")
        if end > now + FUTURE_SLACK:
            raise Invalid(f"segment {i}: end in the future")
        if end < oldest:
            raise Invalid(f"segment {i}: older than retention")
        out.append((start, end, _text(seg.get("exe"), f"segment {i} exe"),
                    _text(seg.get("label"), f"segment {i} label")))
    return out


async def _read_limited(request: Request) -> bytes | None:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY:
            return None
    return bytes(body)


@router.post("/api/ingest")
async def ingest(request: Request):
    settings: Settings = request.app.state.settings
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header[:7].lower() == "bearer " else ""
    if not token:
        return _error(401, "unauthorized")
    conn = db.connect(settings.db_path)
    try:
        device = db.device_by_token(conn, token)
    finally:
        conn.close()
    if device is None:
        return _error(401, "unauthorized")

    body = await _read_limited(request)
    if body is None:
        return _error(413, "body too large")
    now = int(time.time())
    try:
        segments = validate(json.loads(body), now, settings.retention_days)
    except (ValueError, Invalid) as e:  # json.JSONDecodeError is a ValueError
        return _error(400, str(e) if isinstance(e, Invalid) else "invalid JSON")

    with db.transaction(settings.db_path) as conn:
        conn.executemany(
            "INSERT INTO intervals (device, kind, app, start, end) VALUES (?, 'app', ?, ?, ?) "
            "ON CONFLICT(device, kind, start) DO UPDATE SET "
            "end = MAX(intervals.end, excluded.end), app = excluded.app",
            [(device.id, exe, start, end) for start, end, exe, _ in segments],
        )
        conn.executemany(
            "INSERT INTO apps (exe, label) VALUES (?, ?) "
            "ON CONFLICT(exe) DO UPDATE SET label = excluded.label",
            list({exe: label for _, _, exe, label in segments}.items()),
        )
        db.extend_interval(conn, device.id, "poll", now)
        db.set_state(conn, f"agent_last_seen:{device.id}", str(now))
    return {"accepted": len(segments)}
