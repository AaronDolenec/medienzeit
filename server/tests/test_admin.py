import io
import json
import zipfile

import pytest

from app import collector, db

ORIGIN = {"origin": "https://medienzeit.example.org"}


def device(settings, device_id):
    conn = db.connect(settings.db_path)
    try:
        return db.get_device(conn, device_id)
    finally:
        conn.close()


def all_devices(settings):
    conn = db.connect(settings.db_path)
    try:
        return db.list_devices(conn)
    finally:
        conn.close()


def post(client, url, data, headers=ORIGIN):
    return client.post(url, data=data, headers=headers)


def test_admin_requires_login(anon):
    assert anon.get("/admin").status_code == 303
    assert anon.post("/admin/devices", data={"name": "x", "type": "tv"}, headers=ORIGIN).status_code == 401


def test_overview_lists_devices(client):
    r = client.get("/admin")
    assert r.status_code == 200
    for text in ("Fernseher", "Laptop 2", "Programm noch nicht installiert", "Gerät hinzufügen"):
        assert text in r.text


def test_create_device(client, settings):
    r = post(client, "/admin/devices", {"name": "  Konsole  ", "type": "tv"})
    assert r.status_code == 303
    new = [d for d in all_devices(settings) if d.name == "Konsole"]
    assert len(new) == 1 and new[0].type == "tv" and new[0].macs == ()
    assert r.headers["location"] == f"/admin/device/{new[0].id}?ok=neu"
    page = client.get(r.headers["location"])
    assert "Gerät angelegt." in page.text


@pytest.mark.parametrize("data", [{"name": "", "type": "tv"}, {"name": "x" * 41, "type": "tv"},
                                  {"name": "A", "type": "phone"}])
def test_create_device_invalid(client, settings, data):
    r = post(client, "/admin/devices", data)
    assert r.status_code == 400 and "<html" in r.text  # friendly page, not JSON
    assert len(all_devices(settings)) == 3


@pytest.mark.parametrize("headers", [{}, {"origin": "https://evil.example"},
                                     {"referer": "https://evil.example/admin"},
                                     {"referer": "https://medienzeit.example.org.evil.example/"}])
def test_post_requires_same_origin(client, settings, headers):
    assert post(client, "/admin/devices", {"name": "A", "type": "tv"}, headers).status_code == 403
    assert len(all_devices(settings)) == 3


def test_referer_is_accepted_without_origin(client, settings):
    r = post(client, "/admin/devices", {"name": "A", "type": "tv"},
             {"referer": "https://medienzeit.example.org/admin"})
    assert r.status_code == 303


def test_edit_shows_fritzbox_hosts(client):
    collector.last_hosts = (2_000_000_000, [
        {"HostName": "LG-TV", "IPAddress": "192.168.178.20", "MACAddress": "aa:bb:cc:dd:ee:ff", "Active": True},
        {"HostName": "PS5", "IPAddress": "192.168.178.30", "MACAddress": "22:22:22:22:22:22", "Active": False},
        {"HostName": "Laptop-WLAN", "MACAddress": "11:22:33:44:55:66", "Active": True},
    ])
    r = client.get("/admin/device/tv")
    assert r.status_code == 200
    assert 'value="AA:BB:CC:DD:EE:FF" checked' in r.text
    assert 'value="22:22:22:22:22:22" >' in r.text or 'value="22:22:22:22:22:22">' in r.text
    assert "gehört zu „Laptop“" in r.text
    assert r.text.index("LG-TV") < r.text.index("PS5")  # active hosts first


def test_edit_without_host_list_offers_manual_entry(client):
    r = client.get("/admin/device/tv")
    assert "nicht verfügbar" in r.text and 'name="extra"' in r.text


def test_save_name_and_macs(client, settings):
    r = post(client, "/admin/device/tv",
             {"name": "TV Wohnzimmer", "mac": ["AA:BB:CC:DD:EE:FF"], "extra": "33-33-33-33-33-33, 44:44:44:44:44:44"})
    assert r.status_code == 303 and r.headers["location"].endswith("ok=gespeichert")
    d = device(settings, "tv")
    assert d.name == "TV Wohnzimmer"
    assert d.macs == ("AA:BB:CC:DD:EE:FF", "33:33:33:33:33:33", "44:44:44:44:44:44")


@pytest.mark.parametrize(
    "data, message",
    [({"name": "TV", "extra": "kaputt"}, "Ungültige MAC-Adresse"),
     ({"name": "TV", "mac": ["11:22:33:44:55:66"]}, "bereits „Laptop“ zugeordnet"),
     ({"name": "TV"}, "mindestens ein FritzBox-Gerät"),
     ({"name": "", "mac": ["AA:BB:CC:DD:EE:FF"]}, "Namen")],
)
def test_save_rejects_invalid_input(client, settings, data, message):
    r = post(client, "/admin/device/tv", data)
    assert r.status_code == 400 and message in r.text
    assert device(settings, "tv").macs == ("AA:BB:CC:DD:EE:FF",)


def test_laptop_may_have_no_macs(client, settings):
    assert post(client, "/admin/device/laptop", {"name": "Laptop"}).status_code == 303
    assert device(settings, "laptop").macs == ()


def test_name_is_escaped(client, settings):
    post(client, "/admin/device/laptop-2", {"name": "<script>x</script>"})
    r = client.get("/admin")
    assert "<script>x</script>" not in r.text and "&lt;script&gt;" in r.text


def test_delete_requires_confirmation(client, settings):
    with db.transaction(settings.db_path) as conn:
        conn.execute("INSERT INTO intervals (device, kind, start, end) VALUES ('tv', 'net', 1, 2)")
    r = post(client, "/admin/device/tv/delete", {})
    assert r.status_code == 400 and device(settings, "tv")
    r = post(client, "/admin/device/tv/delete", {"confirm": "ja"})
    assert r.status_code == 303 and device(settings, "tv") is None
    conn = db.connect(settings.db_path)
    assert conn.execute("SELECT COUNT(*) FROM intervals WHERE device = 'tv'").fetchone()[0] == 0
    conn.close()


def test_unknown_device_is_friendly_404(client):
    r = client.get("/admin/device/nope")
    assert r.status_code == 404 and "nicht gefunden" in r.text


def test_package_without_client_build(client):
    r = client.get("/admin/device/laptop")
    assert "fehlt auf dem Server" in r.text
    assert post(client, "/admin/device/laptop/package", {}).status_code == 503


@pytest.fixture
def client_build(settings):
    for name, content in [("medienzeit.exe", b"MZ fake"), ("install.ps1", b"# install"),
                          ("Installieren.cmd", b"@echo off"), ("config.json", b"{}")]:
        (settings.client_dir / name).write_bytes(content)


def test_package_contains_new_key(client, settings, client_build):
    r = post(client, "/admin/device/laptop/package", {})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert sorted(z.namelist()) == ["Medienzeit/Installieren.cmd", "Medienzeit/config.json",
                                    "Medienzeit/install.ps1", "Medienzeit/medienzeit.exe"]
    cfg = json.loads(z.read("Medienzeit/config.json"))
    assert cfg["server_url"] == "https://medienzeit.example.org"
    conn = db.connect(settings.db_path)
    assert db.device_by_token(conn, cfg["token"]).id == "laptop"
    # only the hash is stored
    assert conn.execute("SELECT COUNT(*) FROM devices WHERE token_hash = ?", (cfg["token"],)).fetchone()[0] == 0
    conn.close()

    # a second package invalidates the first key
    r2 = post(client, "/admin/device/laptop/package", {})
    cfg2 = json.loads(zipfile.ZipFile(io.BytesIO(r2.content)).read("Medienzeit/config.json"))
    conn = db.connect(settings.db_path)
    assert db.device_by_token(conn, cfg["token"]) is None
    assert db.device_by_token(conn, cfg2["token"]).id == "laptop"
    conn.close()
    assert "macht das alte ungültig" in client.get("/admin/device/laptop").text


def test_package_only_for_laptops(client, client_build):
    assert post(client, "/admin/device/tv/package", {}).status_code == 400


def test_stale_hosts_are_collapsed(client):
    collector.last_hosts = (2_000_000_000, [
        {"HostName": "TIZEN", "IPAddress": "192.168.178.44", "MACAddress": "D4:9D:C0:51:B6:6E", "Active": False},
        {"HostName": "PC-6A-B4-03-E9-35-24", "IPAddress": "", "MACAddress": "6A:B4:03:E9:35:24", "Active": False},
    ])
    r = client.get("/admin/device/tv")
    details = r.text.index("Weitere 1 alte Einträge")
    assert r.text.index("TIZEN") < details < r.text.index("PC-6A-B4-03-E9-35-24")
