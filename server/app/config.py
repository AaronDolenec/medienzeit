"""Configuration from environment variables (.env). Devices live in the database."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_DB_PATH = "/data/medienzeit.db"
DEFAULT_CLIENT_DIR = "/app/client"
MIN_SECRET_LEN = 32

_MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")


class ConfigError(Exception):
    """Raised with a human-readable (German) list of all configuration problems."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__(
            "Konfiguration ungültig:\n" + "\n".join(f"  - {p}" for p in problems)
        )


@dataclass(frozen=True)
class FritzSettings:
    address: str
    user: str
    password: str

    def __repr__(self) -> str:  # never expose the password
        return f"FritzSettings(address={self.address!r}, user={self.user!r})"


@dataclass(frozen=True)
class Settings:
    base_url: str
    fritz: FritzSettings
    oidc_issuer: str
    oidc_client_id: str
    oidc_client_secret: str
    oidc_allowed_groups: tuple[str, ...]  # access if the user has any of them
    oidc_groups_claim: str
    oidc_scopes: str
    session_secret: str
    tz: ZoneInfo
    retention_days: int
    db_path: Path
    client_dir: Path

    def __repr__(self) -> str:  # never expose secrets
        return f"Settings(base_url={self.base_url!r}, tz={self.tz.key!r})"


def normalize_mac(value: str) -> str:
    return value.strip().upper().replace("-", ":")


def parse_mac(value: str) -> str | None:
    """Normalized MAC or None if invalid."""
    mac = normalize_mac(value)
    return mac if _MAC_RE.match(mac) else None


def _required(env: Mapping[str, str], key: str, problems: list[str]) -> str:
    value = env.get(key, "").strip()
    if not value:
        problems.append(f"{key} fehlt")
    return value


def _https_url(env: Mapping[str, str], key: str, problems: list[str]) -> str:
    value = _required(env, key, problems)
    if value:
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.netloc:
            problems.append(f"{key} muss eine https://-URL sein")
    return value


def _secret(env: Mapping[str, str], key: str, problems: list[str]) -> str:
    value = _required(env, key, problems)
    if value and len(value) < MIN_SECRET_LEN:
        problems.append(f"{key} muss mindestens {MIN_SECRET_LEN} Zeichen lang sein")
    return value


def _fritz(env: Mapping[str, str], problems: list[str]) -> FritzSettings:
    return FritzSettings(
        address=_required(env, "FRITZ_ADDRESS", problems),
        user=_required(env, "FRITZ_USER", problems),
        password=_required(env, "FRITZ_PASSWORD", problems),
    )


def load_fritz_settings(env: Mapping[str, str] | None = None) -> FritzSettings:
    """Only the FritzBox values; used by the `list` CLI."""
    env = os.environ if env is None else env
    problems: list[str] = []
    fritz = _fritz(env, problems)
    if problems:
        raise ConfigError(problems)
    return fritz


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Load and validate everything. Raises ConfigError listing all problems."""
    env = os.environ if env is None else env
    problems: list[str] = []

    base_url = _https_url(env, "BASE_URL", problems).rstrip("/")
    fritz = _fritz(env, problems)
    oidc_issuer = _https_url(env, "OIDC_ISSUER", problems)
    oidc_client_id = _required(env, "OIDC_CLIENT_ID", problems)
    oidc_client_secret = _required(env, "OIDC_CLIENT_SECRET", problems)
    raw_groups = _required(env, "OIDC_ALLOWED_GROUP", problems)
    oidc_allowed_groups = tuple(g.strip() for g in raw_groups.split(",") if g.strip())
    if raw_groups and not oidc_allowed_groups:
        problems.append("OIDC_ALLOWED_GROUP enthält keine Gruppe")
    oidc_groups_claim = env.get("OIDC_GROUPS_CLAIM", "").strip() or "groups"
    oidc_scopes = " ".join((env.get("OIDC_SCOPES", "").strip() or "openid profile email").split())
    if "openid" not in oidc_scopes.split():
        problems.append("OIDC_SCOPES muss 'openid' enthalten")
    session_secret = _secret(env, "SESSION_SECRET", problems)

    tz = ZoneInfo("UTC")
    tz_name = _required(env, "TZ", problems)
    if tz_name:
        try:
            tz = ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            problems.append(f"TZ {tz_name!r} ist keine bekannte Zeitzone")

    retention_days = 0
    raw_ret = _required(env, "RETENTION_DAYS", problems)
    if raw_ret:
        try:
            retention_days = int(raw_ret)
            if not 1 <= retention_days <= 3650:
                raise ValueError
        except ValueError:
            problems.append("RETENTION_DAYS muss eine ganze Zahl zwischen 1 und 3650 sein")

    db_path = Path(env.get("DB_PATH", "").strip() or DEFAULT_DB_PATH)
    client_dir = Path(env.get("CLIENT_DIR", "").strip() or DEFAULT_CLIENT_DIR)

    if problems:
        raise ConfigError(problems)
    return Settings(
        base_url=base_url,
        fritz=fritz,
        oidc_issuer=oidc_issuer,
        oidc_client_id=oidc_client_id,
        oidc_client_secret=oidc_client_secret,
        oidc_allowed_groups=oidc_allowed_groups,
        oidc_groups_claim=oidc_groups_claim,
        oidc_scopes=oidc_scopes,
        session_secret=session_secret,
        tz=tz,
        retention_days=retention_days,
        db_path=db_path,
        client_dir=client_dir,
    )
