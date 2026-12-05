"""Web administration: devices, FritzBox MAC assignment, client install package."""

from __future__ import annotations

import io
import json
import re
import time
import zipfile
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from . import collector, db
from . import timeline as tl
from .config import Settings, parse_mac

router = APIRouter(prefix="/admin")

MAX_FORM = 16 * 1024
NAME_MAX = 40
TYPE_LABELS = {
    "tv": "Gerät im WLAN (z. B. Fernseher, Konsole)",
    "laptop": "Windows-Laptop mit Programm",
}
NOTICES = {
    "neu": "Gerät angelegt.",
    "gespeichert": "Gespeichert.",
    "geloescht": "Gerät gelöscht.",
}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


async def _form(request: Request) -> dict[str, list[str]]:
    """Parse an urlencoded form after a same-origin check."""
    settings: Settings = request.app.state.settings
    base = urlparse(settings.base_url)
    origin = request.headers.get("origin")
    referer = request.headers.get("referer", "")
    if origin:
        ok = origin == f"{base.scheme}://{base.netloc}"
    else:
        ok = referer.startswith(settings.base_url + "/")
    if not ok:
        raise HTTPException(403, "Ungültige Herkunft der Anfrage")
    body = await request.body()
    if len(body) > MAX_FORM:
        raise HTTPException(413, "Formular zu groß")
    return parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)


def _one(form: dict, key: str) -> str:
    return (form.get(key) or [""])[0].strip()


def _clean_name(value: str) -> str | None:
    name = _CONTROL.sub("", value).strip()
    return name if 1 <= len(name) <= NAME_MAX else None


def _hosts() -> tuple[str | None, list[dict]]:
    """Last FritzBox host list from the collector (no extra FritzBox request)."""
    snap = collector.last_hosts
    if not snap:
        return None, []
    ts, hosts = snap
    rows = []
    for h in hosts:
        mac = parse_mac(h.get("MACAddress") or "")
        if mac:
            rows.append({"mac": mac, "name": h.get("HostName") or "(ohne Namen)",
                         "ip": h.get("IPAddress") or "", "active": h.get("Active") is True})
    rows.sort(key=lambda r: (not r["active"], r["name"].lower()))
    age = int(time.time()) - ts
    return ("gerade eben" if age < 90 else f"vor {age // 60} min"), rows


def _render(request: Request, template: str, model: dict, status: int = 200) -> Response:
    from .views import TEMPLATES

    model = {"view": "admin", "is_today": False, "type_labels": TYPE_LABELS, **model}
    return TEMPLATES.TemplateResponse(request, template, model, status_code=status)


def _client_files(settings: Settings) -> list:
    d = settings.client_dir
    if not (d / "medienzeit.exe").is_file():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and p.name != "config.json")


def _last_seen(conn, settings: Settings, dev: db.Device, today) -> str | None:
    seen = db.get_state(conn, f"agent_last_seen:{dev.id}")
    return tl.fmt_clock(int(seen), settings.tz, today, today) if seen else None


@router.get("")
def overview(request: Request, ok: str | None = None):
    settings: Settings = request.app.state.settings
    _, hosts = _hosts()
    names = {h["mac"]: h["name"] for h in hosts}
    today = tl.local_date(int(time.time()), settings.tz)
    conn = db.connect(settings.db_path)
    try:
        rows = []
        for dev in db.list_devices(conn):
            if dev.type == "laptop":
                seen = _last_seen(conn, settings, dev, today)
                info = f"Client zuletzt gemeldet: {seen}" if seen else "Programm noch nicht installiert"
                warn = not seen
            else:
                info = ("FritzBox: " + ", ".join(names.get(m, m) for m in dev.macs)) if dev.macs \
                    else "Noch keinem FritzBox-Gerät zugeordnet"
                warn = not dev.macs
            rows.append({"device": dev, "info": info, "warn": warn})
    finally:
        conn.close()
    return _render(request, "admin.html", {
        "title": "Verwaltung", "rows": rows, "notice": NOTICES.get(ok or ""),
    })


@router.post("/devices")
async def create(request: Request):
    form = await _form(request)
    name = _clean_name(_one(form, "name"))
    type_ = _one(form, "type")
    if not name or type_ not in db.DEVICE_TYPES:
        raise HTTPException(400, "Bitte einen Namen (max. 40 Zeichen) und die Art angeben.")
    settings: Settings = request.app.state.settings
    with db.transaction(settings.db_path) as conn:
        device_id = db.create_device(conn, name, type_)
    return RedirectResponse(f"/admin/device/{device_id}?ok=neu", status_code=303)


def _device_or_404(conn, device_id: str) -> db.Device:
    dev = db.get_device(conn, device_id)
    if not dev:
        raise HTTPException(404, "Gerät nicht gefunden")
    return dev


def _edit_model(request: Request, conn, dev: db.Device, error: str | None = None,
                notice: str | None = None, name: str | None = None,
                macs: tuple[str, ...] | None = None) -> dict:
    settings: Settings = request.app.state.settings
    stamp, hosts = _hosts()
    owners = {m: d.name for d in db.list_devices(conn) if d.id != dev.id for m in d.macs}
    selected = set(dev.macs if macs is None else macs)
    known = {h["mac"] for h in hosts}
    for h in hosts:
        h["checked"] = h["mac"] in selected
        h["owner"] = owners.get(h["mac"])
    # stale entries (no IP, not on, not selected, e.g. old random MACs) are collapsed
    main = [h for h in hosts if h["active"] or h["ip"] or h["checked"]]
    stale = [h for h in hosts if h not in main]
    today = tl.local_date(int(time.time()), settings.tz)
    return {
        "title": dev.name,
        "device": dev,
        "name": dev.name if name is None else name,
        "hosts": main,
        "stale_hosts": stale,
        "hosts_stamp": stamp,
        "extra_macs": ", ".join(m for m in sorted(selected) if m not in known),
        "error": error,
        "notice": notice,
        "last_seen": _last_seen(conn, settings, dev, today) if dev.type == "laptop" else None,
        "client_ready": bool(_client_files(settings)),
    }


@router.get("/device/{device_id}")
def edit(request: Request, device_id: str, ok: str | None = None):
    settings: Settings = request.app.state.settings
    conn = db.connect(settings.db_path)
    try:
        dev = _device_or_404(conn, device_id)
        model = _edit_model(request, conn, dev, notice=NOTICES.get(ok or ""))
    finally:
        conn.close()
    return _render(request, "admin_device.html", model)


@router.post("/device/{device_id}")
async def save(request: Request, device_id: str):
    form = await _form(request)
    settings: Settings = request.app.state.settings
    raw_name = _one(form, "name")
    raw_macs = form.get("mac", []) + re.split(r"[\s,;]+", _one(form, "extra"))
    macs, bad = [], []
    for value in raw_macs:
        if not value.strip():
            continue
        mac = parse_mac(value)
        if mac is None:
            bad.append(value.strip())
        elif mac not in macs:
            macs.append(mac)

    with db.transaction(settings.db_path) as conn:
        dev = _device_or_404(conn, device_id)
        name = _clean_name(raw_name)
        owners = {m: d.name for d in db.list_devices(conn) if d.id != dev.id for m in d.macs}
        error = None
        if not name:
            error = "Bitte einen Namen mit höchstens 40 Zeichen eingeben."
        elif bad:
            error = "Ungültige MAC-Adresse: " + ", ".join(bad[:3]) + " (Format AA:BB:CC:DD:EE:FF)"
        elif taken := [m for m in macs if m in owners]:
            error = f"{taken[0]} ist bereits „{owners[taken[0]]}“ zugeordnet."
        elif dev.type == "tv" and not macs:
            error = "Bitte mindestens ein FritzBox-Gerät auswählen."
        if error:
            model = _edit_model(request, conn, dev, error=error, name=raw_name, macs=tuple(macs))
            return _render(request, "admin_device.html", model, status=400)
        db.update_device(conn, dev.id, name, macs)
    return RedirectResponse(f"/admin/device/{device_id}?ok=gespeichert", status_code=303)


@router.post("/device/{device_id}/delete")
async def delete(request: Request, device_id: str):
    form = await _form(request)
    settings: Settings = request.app.state.settings
    with db.transaction(settings.db_path) as conn:
        dev = _device_or_404(conn, device_id)
        if _one(form, "confirm") != "ja":
            model = _edit_model(request, conn, dev,
                                error="Zum Löschen bitte das Häkchen zur Bestätigung setzen.")
            return _render(request, "admin_device.html", model, status=400)
        db.delete_device(conn, dev.id)
    return RedirectResponse("/admin?ok=geloescht", status_code=303)


@router.post("/device/{device_id}/package")
async def package(request: Request, device_id: str):
    await _form(request)
    settings: Settings = request.app.state.settings
    files = _client_files(settings)
    if not files:
        raise HTTPException(503, "Das Windows-Programm ist auf dem Server nicht vorhanden.")
    with db.transaction(settings.db_path) as conn:
        dev = _device_or_404(conn, device_id)
        if dev.type != "laptop":
            raise HTTPException(400, "Nur für Laptops")
        token = db.new_token(conn, dev.id)
    config = {"server_url": settings.base_url, "token": token}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, f"Medienzeit/{p.name}")
        z.writestr("Medienzeit/config.json", json.dumps(config, indent=2))
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="Medienzeit-Installation.zip"',
            "Cache-Control": "no-store",
        },
    )
