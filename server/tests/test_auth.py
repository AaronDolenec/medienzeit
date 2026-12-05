import time
from urllib.parse import parse_qs, urlparse

import pytest
from joserfc.jwk import RSAKey

from fastapi.testclient import TestClient

from app import auth
from app.config import load_settings
from app.main import create_app

from .oidc_fake import login


def test_without_session_redirects_to_login(anon):
    r = anon.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/auth/login?next=%2F"
    r = anon.get("/week?d=2026-12-01")
    assert r.headers["location"] == "/auth/login?next=%2Fweek%3Fd%3D2026-12-01"
    assert anon.post("/").status_code == 401
    assert anon.get("/docs").status_code == 303


def test_subresource_requests_never_start_a_login(anon):
    # e.g. the browser's automatic favicon/image request after a failed login
    r = anon.get("/week", headers={"Sec-Fetch-Dest": "image"})
    assert r.status_code == 401 and "set-cookie" not in r.headers
    assert anon.get("/", headers={"Sec-Fetch-Dest": "document"}).status_code == 303
    r = anon.get("/favicon.ico")
    assert r.status_code == 204 and "set-cookie" not in r.headers


def test_public_paths_need_no_session(anon):
    assert anon.get("/healthz").status_code == 200
    assert anon.get("/static/style.css").status_code == 200
    assert auth.is_public("/api/ingest")
    assert not auth.is_public("/auth")  # only the /auth/ prefix is public
    assert not auth.is_public("/api/ingest/x")


def test_login_redirect_uses_pkce_and_fixed_redirect_uri(anon):
    r = anon.get("/auth/login")
    assert r.status_code == 302
    url = urlparse(r.headers["location"])
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.geturl().startswith("https://auth.example.org/application/o/authorize/")
    assert q["response_type"] == "code" and q["client_id"] == "client"
    assert q["redirect_uri"] == "https://medienzeit.example.org/auth/callback"
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) >= 43
    assert "openid" in q["scope"].split() and q["state"] and q["nonce"]
    assert r.headers["cache-control"] == "no-store"


def test_successful_login_sets_secure_session(anon, provider):
    r = login(anon, provider, next_url="/week?d=2026-12-01")
    assert r.status_code == 303 and r.headers["location"] == "/week?d=2026-12-01"
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(auth.SESSION_COOKIE + "=")
    for flag in ("httponly", "secure", "samesite=lax", "max-age=604800"):
        assert flag in cookie.lower()
    assert provider.token_requests[0]["code_verifier"]  # PKCE verifier was sent
    assert anon.get("/").status_code == 200


def test_wrong_group_is_403(anon, provider):
    provider.claims["groups"] = ["andere-gruppe"]
    r = login(anon, provider)
    assert r.status_code == 403 and "Kein Zugriff" in r.text
    assert anon.get("/").status_code == 303  # still not logged in


def test_missing_groups_claim_is_403(anon, provider):
    del provider.claims["groups"]
    assert login(anon, provider).status_code == 403


def test_groups_claim_as_single_string(anon, provider):
    provider.claims["groups"] = "medienzeit"
    assert login(anon, provider).status_code == 303
    provider.claims["groups"] = {"medienzeit": True}  # unusable shape -> no access
    assert login(anon, provider).status_code == 403


@pytest.mark.parametrize(
    "override",
    [{"aud": "other-client"}, {"iss": "https://evil.example.org/"}, {"nonce": "wrong"},
     {"exp": int(time.time()) - 3600}],
)
def test_invalid_id_token_is_rejected(anon, provider, override):
    provider.override = override
    r = login(anon, provider)
    assert r.status_code == 400
    assert anon.get("/").status_code == 303


def test_forged_signature_is_rejected(anon, provider):
    provider.sign_key = RSAKey.generate_key(2048, parameters={"kid": "k1"})
    assert login(anon, provider).status_code == 400


def test_callback_with_wrong_state_or_without_login(anon, provider):
    r = anon.get("/auth/login")
    code, _ = provider.authorize(r.headers["location"])
    assert anon.get("/auth/callback", params={"code": code, "state": "forged"}).status_code == 400
    assert anon.get("/auth/callback", params={"error": "access_denied"}).status_code == 400


def test_provider_unreachable(anon, provider):
    provider.down = True
    r = anon.get("/auth/login")
    assert r.status_code == 502 and "nicht erreichbar" in r.text


@pytest.mark.parametrize(
    "value, expected",
    [("/week?d=1", "/week?d=1"), ("//evil.example", "/"), ("https://evil.example", "/"),
     ("/\\evil.example", "/"), ("/auth/logout", "/"), ("", "/"), (None, "/")],
)
def test_safe_next(value, expected):
    assert auth.safe_next(value) == expected


def test_open_redirect_blocked_after_login(anon, provider):
    assert login(anon, provider, next_url="//evil.example").headers["location"] == "/"


def test_session_expires_after_7_days(client, monkeypatch):
    assert client.get("/").status_code == 200
    real = time.time
    monkeypatch.setattr(auth.time, "time", lambda: real() + 7 * 86400 + 1)
    assert client.get("/").status_code == 303


def test_session_valid():
    now = 1_800_000_000
    ok = {"user": {"sub": "x"}, "login_at": now - 100}
    assert auth.session_valid(ok, now)
    assert not auth.session_valid({**ok, "login_at": now - auth.SESSION_MAX_AGE}, now)
    assert not auth.session_valid({**ok, "login_at": now + 10}, now)
    assert not auth.session_valid({"login_at": now}, now)
    assert not auth.session_valid({}, now)


def test_logout(client):
    r = client.get("/auth/logout")
    assert r.status_code == 200 and "abgemeldet" in r.text
    assert client.get("/").status_code == 303


def test_tampered_cookie_is_ignored(anon, provider):
    login(anon, provider)
    value = anon.cookies.get(auth.SESSION_COOKIE)
    anon.cookies.clear()
    assert anon.get("/", headers={"cookie": f"{auth.SESSION_COOKIE}={value}"}).status_code == 200
    tampered = value[:-4] + "AAAA"
    assert anon.get("/", headers={"cookie": f"{auth.SESSION_COOKIE}={tampered}"}).status_code == 303


def make_client(settings_env, provider, **overrides):
    s = load_settings({**settings_env, **overrides})
    app = create_app(s, start_collector=False, oidc_client_kwargs={"transport": provider.transport})
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def test_custom_groups_claim(env, settings, provider):
    provider.claims = {"sub": "user-1", "roles": ["medienzeit"]}
    with make_client(env, provider, OIDC_GROUPS_CLAIM="roles") as c:
        assert login(c, provider).status_code == 303
    provider.claims = {"sub": "user-1", "groups": ["medienzeit"]}  # wrong claim name
    with make_client(env, provider, OIDC_GROUPS_CLAIM="roles") as c:
        assert login(c, provider).status_code == 403


def test_any_of_several_allowed_groups(env, settings, provider):
    provider.claims["groups"] = ["familie", "eltern"]
    with make_client(env, provider, OIDC_ALLOWED_GROUP="medienzeit, eltern") as c:
        assert login(c, provider).status_code == 303
    provider.claims["groups"] = ["kinder"]
    with make_client(env, provider, OIDC_ALLOWED_GROUP="medienzeit, eltern") as c:
        assert login(c, provider).status_code == 403


def test_groups_from_userinfo_when_missing_in_id_token(anon, provider):
    del provider.claims["groups"]
    provider.userinfo = {"sub": "user-1", "groups": ["medienzeit"]}
    assert login(anon, provider).status_code == 303


def test_userinfo_for_another_user_is_ignored(anon, provider):
    del provider.claims["groups"]
    provider.userinfo = {"sub": "someone-else", "groups": ["medienzeit"]}
    assert login(anon, provider).status_code == 403


def test_userinfo_failure_means_no_access(anon, provider):
    del provider.claims["groups"]  # userinfo endpoint answers 401
    assert login(anon, provider).status_code == 403


def test_configured_scopes_are_requested(env, settings, provider):
    with make_client(env, provider, OIDC_SCOPES="openid profile groups") as c:
        r = c.get("/auth/login")
        q = parse_qs(urlparse(r.headers["location"]).query)
        assert q["scope"] == ["openid profile groups"]


def test_group_names_are_case_insensitive(anon, provider):
    provider.claims["groups"] = ["Medienzeit "]
    assert login(anon, provider).status_code == 303


def test_denied_login_logs_received_groups(anon, provider, caplog):
    provider.claims["groups"] = ["kinder", "familie"]
    with caplog.at_level("WARNING", logger="app.auth"):
        assert login(anon, provider).status_code == 403
    text = caplog.text
    assert "['kinder', 'familie']" in text and "['medienzeit']" in text and "groups" in text


def test_duplicate_callback_after_login_redirects(anon, provider):
    r = anon.get("/auth/login")
    code, state = provider.authorize(r.headers["location"])
    assert anon.get("/auth/callback", params={"code": code, "state": state}).status_code == 303
    again = anon.get("/auth/callback", params={"code": code, "state": state})
    assert again.status_code == 303 and again.headers["location"] == "/"
