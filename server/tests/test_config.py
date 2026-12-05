import pytest

from app.config import ConfigError, load_fritz_settings, load_settings, parse_mac


def test_valid_config(env):
    s = load_settings(env)
    assert s.base_url == "https://medienzeit.example.org"
    assert s.tz.key == "Europe/Berlin"
    assert s.retention_days == 90
    assert str(s.client_dir) == env["CLIENT_DIR"]


def test_defaults_for_paths(env):
    del env["DB_PATH"], env["CLIENT_DIR"]
    s = load_settings(env)
    assert str(s.db_path) == "/data/medienzeit.db" and str(s.client_dir) == "/app/client"


def test_repr_hides_secrets(env):
    s = load_settings(env)
    for text in (repr(s), repr(s.fritz)):
        for secret in ("fritz-secret", "oidc-secret", "s" * 32):
            assert secret not in text


def test_all_problems_reported_at_once(env):
    env.update(BASE_URL="http://x", SESSION_SECRET="short", TZ="Mars/Base", RETENTION_DAYS="abc",
               OIDC_ISSUER="ftp://x")
    del env["FRITZ_PASSWORD"]
    with pytest.raises(ConfigError) as exc:
        load_settings(env)
    msg = str(exc.value)
    for part in ("BASE_URL", "SESSION_SECRET", "TZ", "RETENTION_DAYS", "FRITZ_PASSWORD", "OIDC_ISSUER"):
        assert part in msg
    assert "fritz-secret" not in msg


def test_fritz_only_settings_for_cli():
    f = load_fritz_settings({"FRITZ_ADDRESS": "1.2.3.4", "FRITZ_USER": "u", "FRITZ_PASSWORD": "p"})
    assert f.address == "1.2.3.4"
    with pytest.raises(ConfigError, match="FRITZ_USER"):
        load_fritz_settings({"FRITZ_ADDRESS": "1.2.3.4", "FRITZ_PASSWORD": "p"})


@pytest.mark.parametrize(
    "value, expected",
    [("aa:bb:cc:dd:ee:ff", "AA:BB:CC:DD:EE:FF"), (" AA-BB-CC-DD-EE-FF ", "AA:BB:CC:DD:EE:FF"),
     ("AA:BB:CC:DD:EE", None), ("zz:bb:cc:dd:ee:ff", None), ("", None)],
)
def test_parse_mac(value, expected):
    assert parse_mac(value) == expected


def test_oidc_group_settings(env):
    s = load_settings(env)
    assert s.oidc_allowed_groups == ("medienzeit",)
    assert s.oidc_groups_claim == "groups" and s.oidc_scopes == "openid profile email"
    env.update(OIDC_ALLOWED_GROUP=" eltern ,medienzeit,, ", OIDC_GROUPS_CLAIM="roles",
               OIDC_SCOPES="openid  groups")
    s = load_settings(env)
    assert s.oidc_allowed_groups == ("eltern", "medienzeit")
    assert s.oidc_groups_claim == "roles" and s.oidc_scopes == "openid groups"


@pytest.mark.parametrize("key, value, message", [
    ("OIDC_SCOPES", "profile groups", "openid"),
    ("OIDC_ALLOWED_GROUP", " , ", "keine Gruppe"),
])
def test_oidc_group_settings_invalid(env, key, value, message):
    env[key] = value
    with pytest.raises(ConfigError, match=message):
        load_settings(env)
