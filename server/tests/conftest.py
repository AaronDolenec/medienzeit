import pytest
from fastapi.testclient import TestClient

from app import collector, db
from app.config import load_settings
from app.main import create_app

from .oidc_fake import FakeProvider, login

DEVICES = [
    ("tv", "Fernseher", "tv", "AA:BB:CC:DD:EE:FF"),
    ("laptop", "Laptop", "laptop", "11:22:33:44:55:66,11:22:33:44:55:77"),
    ("laptop-2", "Laptop 2", "laptop", ""),
]


@pytest.fixture
def env(tmp_path):
    client_dir = tmp_path / "client"
    client_dir.mkdir()
    return {
        "BASE_URL": "https://medienzeit.example.org/",
        "FRITZ_ADDRESS": "192.168.178.1",
        "FRITZ_USER": "medienzeit",
        "FRITZ_PASSWORD": "fritz-secret",
        "OIDC_ISSUER": "https://auth.example.org/application/o/medienzeit/",
        "OIDC_CLIENT_ID": "client",
        "OIDC_CLIENT_SECRET": "oidc-secret",
        "OIDC_ALLOWED_GROUP": "medienzeit",
        "SESSION_SECRET": "s" * 32,
        "TZ": "Europe/Berlin",
        "RETENTION_DAYS": "90",
        "BIND_IP": "",
        "DB_PATH": str(tmp_path / "test.db"),
        "CLIENT_DIR": str(client_dir),
    }


@pytest.fixture
def settings(env):
    s = load_settings(env)
    db.init_db(s.db_path)
    with db.transaction(s.db_path) as conn:
        conn.executemany(
            "INSERT INTO devices (id, name, type, macs, created) VALUES (?, ?, ?, ?, ?)",
            [(*d, i) for i, d in enumerate(DEVICES)],
        )
    return s


@pytest.fixture(autouse=True)
def _reset_host_cache():
    collector.last_hosts = None
    yield
    collector.last_hosts = None


@pytest.fixture
def provider():
    return FakeProvider()


@pytest.fixture
def anon(settings, provider):
    """Client without session (https, so the Secure cookie is kept)."""
    app = create_app(settings, start_collector=False,
                     oidc_client_kwargs={"transport": provider.transport})
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as c:
        yield c


@pytest.fixture
def client(anon, provider):
    """Logged-in client."""
    r = login(anon, provider)
    assert r.status_code == 303, r.text
    return anon
