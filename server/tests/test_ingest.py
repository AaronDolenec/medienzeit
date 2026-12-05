import json
import time

import pytest

from app import db, ingest


@pytest.fixture
def tokens(settings):
    with db.transaction(settings.db_path) as conn:
        return {"laptop": db.new_token(conn, "laptop"), "laptop-2": db.new_token(conn, "laptop-2")}


def send(client, token, segments, **kw):
    headers = {"authorization": f"Bearer {token}"} if token else {}
    return client.post("/api/ingest", json={"segments": segments}, headers=headers, **kw)


def seg(start, end, exe="chrome.exe", label="Google Chrome"):
    return {"start": start, "end": end, "exe": exe, "label": label}


def app_rows(settings, device):
    conn = db.connect(settings.db_path)
    rows = conn.execute("SELECT start, end, app FROM intervals WHERE device = ? AND kind = 'app' "
                        "ORDER BY start", (device,)).fetchall()
    conn.close()
    return rows


NOW = int(time.time())


def test_unauthorized(anon, tokens):
    assert send(anon, None, []).status_code == 401
    assert send(anon, "wrong", []).status_code == 401
    r = anon.post("/api/ingest", json={"segments": []}, headers={"authorization": "Basic x"})
    assert r.status_code == 401 and r.json() == {"detail": "unauthorized"}


def test_tv_cannot_get_a_token_based_access(anon, settings):
    with db.transaction(settings.db_path) as conn:
        token = db.new_token(conn, "tv")
    assert send(anon, token, []).status_code == 401


def test_segments_are_stored_for_the_right_laptop(anon, settings, tokens):
    r = send(anon, tokens["laptop-2"], [seg(NOW - 600, NOW - 300), seg(NOW - 300, NOW, "mc.exe", "Minecraft")])
    assert r.status_code == 200 and r.json() == {"accepted": 2}
    assert app_rows(settings, "laptop-2") == [(NOW - 600, NOW - 300, "chrome.exe"), (NOW - 300, NOW, "mc.exe")]
    assert app_rows(settings, "laptop") == []
    conn = db.connect(settings.db_path)
    assert db.app_labels(conn) == {"chrome.exe": "Google Chrome", "mc.exe": "Minecraft"}
    assert NOW <= int(db.get_state(conn, "agent_last_seen:laptop-2")) <= time.time()
    assert db.latest_interval(conn, "laptop-2", "poll")
    conn.close()


def test_resending_is_idempotent_and_extends(anon, settings, tokens):
    t = tokens["laptop"]
    send(anon, t, [seg(NOW - 600, NOW - 300)])
    send(anon, t, [seg(NOW - 600, NOW - 300)])
    assert app_rows(settings, "laptop") == [(NOW - 600, NOW - 300, "chrome.exe")]
    send(anon, t, [seg(NOW - 600, NOW - 100)])  # running segment grew
    send(anon, t, [seg(NOW - 600, NOW - 200)])  # late duplicate never shrinks it
    assert app_rows(settings, "laptop") == [(NOW - 600, NOW - 100, "chrome.exe")]


def test_empty_list_is_a_heartbeat(anon, settings, tokens):
    r = send(anon, tokens["laptop"], [])
    assert r.json() == {"accepted": 0}
    conn = db.connect(settings.db_path)
    assert db.get_state(conn, "agent_last_seen:laptop")
    conn.close()


@pytest.mark.parametrize(
    "segments",
    [
        [seg(NOW, NOW - 1)],                               # negative length
        [seg(NOW - 86401, NOW)],                           # longer than a day
        [seg(NOW + 3600, NOW + 3700)],                     # end in the future
        [seg(NOW - 91 * 86400, NOW - 91 * 86400 + 60)],    # older than retention
        [seg(NOW - 60, NOW, exe="x" * 129)],
        [seg(NOW - 60, NOW, exe="")],
        [seg(NOW - 60, NOW, label="a\nb")],
        [{"start": True, "end": NOW, "exe": "a", "label": "a"}],
        [{"start": "1", "end": NOW, "exe": "a", "label": "a"}],
        [seg(NOW - 60, NOW)] * 501,
        ["not an object"],
    ],
)
def test_limits(anon, settings, tokens, segments):
    r = send(anon, tokens["laptop"], segments)
    assert r.status_code == 400
    assert app_rows(settings, "laptop") == []  # all or nothing


def test_invalid_json_and_shape(anon, tokens):
    h = {"authorization": f"Bearer {tokens['laptop']}", "content-type": "application/json"}
    assert anon.post("/api/ingest", content=b"{nope", headers=h).status_code == 400
    assert anon.post("/api/ingest", content=b"[]", headers=h).status_code == 400


def test_body_too_large(anon, tokens):
    h = {"authorization": f"Bearer {tokens['laptop']}", "content-type": "application/json"}
    body = json.dumps({"segments": [], "pad": "x" * (ingest.MAX_BODY + 1)}).encode()
    assert anon.post("/api/ingest", content=body, headers=h).status_code == 413


def test_ingest_shows_up_in_dashboard(client, settings, tokens):
    send(client, tokens["laptop"], [seg(NOW - 1200, NOW - 30, "mc.exe", "Minecraft")])
    r = client.get("/")
    assert "Minecraft" in r.text and "aktiv seit" in r.text
