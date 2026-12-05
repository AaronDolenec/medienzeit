"""OIDC login (Authorization Code + PKCE via Authlib) and the login guard middleware."""

from __future__ import annotations

import logging
import time
from urllib.parse import quote

import httpx

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from .config import Settings

log = logging.getLogger(__name__)

SESSION_COOKIE = "mz_session"
SESSION_MAX_AGE = 7 * 86400
PUBLIC_PATHS = {"/healthz", "/api/ingest", "/favicon.ico"}
PUBLIC_PREFIXES = ("/auth/", "/static/")

router = APIRouter(prefix="/auth")


def build_oauth(settings: Settings, **client_kwargs) -> OAuth:
    """Register the OIDC client. Extra client_kwargs (e.g. an httpx transport) are for tests."""
    oauth = OAuth()
    oauth.register(
        name="oidc",
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret,
        server_metadata_url=settings.oidc_issuer.rstrip("/") + "/.well-known/openid-configuration",
        client_kwargs={
            "scope": settings.oidc_scopes,
            "code_challenge_method": "S256",
            "timeout": 10,
            **client_kwargs,
        },
    )
    return oauth


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def session_valid(session: dict, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    login_at = session.get("login_at")
    return (
        isinstance(session.get("user"), dict)
        and isinstance(login_at, int)
        and 0 <= now - login_at < SESSION_MAX_AGE
    )


def safe_next(value: str | None) -> str:
    """Only local absolute paths, never back into /auth/ (open-redirect protection)."""
    if (
        not value
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or value.startswith("/auth/")
    ):
        return "/"
    return value


class RequireLogin:
    """Default deny: everything except the public paths needs a valid session.

    Must run inside Starlette's SessionMiddleware (which provides scope["session"]).
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or is_public(scope["path"]):
            await self.app(scope, receive, send)
            return
        session = scope.get("session")
        if session is not None and session_valid(session):
            await self.app(scope, receive, send)
            return
        if session:
            session.clear()  # expired or incomplete
        response: Response
        headers = dict(scope.get("headers") or [])
        dest = headers.get(b"sec-fetch-dest", b"document")
        if scope["method"] in ("GET", "HEAD") and dest in (b"document", b"empty"):
            # only page navigations start a login; images etc. must not overwrite the session
            target = scope["path"]
            if scope.get("query_string"):
                target += "?" + scope["query_string"].decode("latin-1")
            response = RedirectResponse("/auth/login?next=" + quote(target, safe=""), status_code=303)
        else:
            response = PlainTextResponse("Nicht angemeldet", status_code=401)
        await response(scope, receive, send)


def _message(request: Request, status: int, title: str, text: str, action_label: str) -> Response:
    from .views import TEMPLATES

    return TEMPLATES.TemplateResponse(
        request,
        "denied.html",
        {"title": title, "text": text, "action": "/auth/login", "action_label": action_label},
        status_code=status,
    )


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/login")
async def login(request: Request, next: str | None = None):
    settings: Settings = request.app.state.settings
    oauth: OAuth = request.app.state.oauth
    request.session.pop("user", None)
    request.session["next"] = safe_next(next)
    try:
        return _no_store(await oauth.oidc.authorize_redirect(request, settings.base_url + "/auth/callback"))
    except Exception as e:
        log.warning("OIDC login start failed: %s: %s", type(e).__name__, e)
        return _message(
            request, 502, "Anmeldung nicht möglich",
            "Der Anmeldedienst ist gerade nicht erreichbar. Bitte später erneut versuchen.",
            "Erneut versuchen",
        )


@router.get("/callback")
async def callback(request: Request):
    settings: Settings = request.app.state.settings
    oauth: OAuth = request.app.state.oauth
    try:
        token = await oauth.oidc.authorize_access_token(request)
    except OAuthError as e:
        if session_valid(request.session):
            # e.g. the callback URL was requested twice; the first request already logged in
            return RedirectResponse("/", status_code=303)
        log.warning("OIDC callback rejected: %s (login must start and end at BASE_URL)", e.error)
        return _message(request, 400, "Anmeldung fehlgeschlagen",
                        "Die Anmeldung konnte nicht abgeschlossen werden.", "Erneut anmelden")
    except httpx.HTTPError as e:
        log.warning("OIDC provider unreachable: %s: %s", type(e).__name__, e)
        return _message(request, 502, "Anmeldung fehlgeschlagen",
                        "Der Anmeldedienst ist gerade nicht erreichbar.", "Erneut versuchen")
    except Exception as e:  # invalid ID token (signature, issuer, audience, nonce, expiry)
        log.warning("OIDC token validation failed: %s: %s", type(e).__name__, e)
        return _message(request, 400, "Anmeldung fehlgeschlagen",
                        "Die Anmeldung konnte nicht abgeschlossen werden.", "Erneut anmelden")

    claims = token.get("userinfo")
    if not claims or not claims.get("sub"):
        log.warning("OIDC callback without validated ID token")
        return _message(request, 400, "Anmeldung fehlgeschlagen",
                        "Die Anmeldung konnte nicht abgeschlossen werden.", "Erneut anmelden")

    groups = await _groups(oauth, token, claims, settings.oidc_groups_claim)
    allowed = {g.casefold() for g in settings.oidc_allowed_groups}
    if not {g.strip().casefold() for g in groups} & allowed:
        log.warning(
            "access denied for sub=%s: claim %r contains %s, allowed are %s; ID token claims: %s",
            claims["sub"], settings.oidc_groups_claim, groups or "nothing",
            list(settings.oidc_allowed_groups), sorted(k for k in claims if k not in ("nonce", "at_hash")),
        )
        request.session.clear()
        return _message(request, 403, "Kein Zugriff",
                        "Dieses Konto hat keinen Zugriff auf Medienzeit.", "Erneut anmelden")

    next_url = safe_next(request.session.get("next"))
    request.session.clear()
    request.session["user"] = {
        "sub": str(claims["sub"]),
        "name": str(claims.get("name") or claims.get("preferred_username") or ""),
    }
    request.session["login_at"] = int(time.time())
    log.info("login sub=%s", claims["sub"])
    return RedirectResponse(next_url, status_code=303)


def _as_groups(value) -> list[str] | None:
    """A groups claim as list of names: list of strings, or a single string."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [g for g in value if isinstance(g, str)]
    return None


async def _groups(oauth: OAuth, token: dict, claims: dict, claim: str) -> list[str]:
    """Groups from the ID token; falls back to the userinfo endpoint if the claim is missing."""
    groups = _as_groups(claims.get(claim))
    if groups is not None:
        return groups
    try:
        info = await oauth.oidc.userinfo(token=token)
    except Exception as e:
        log.warning("userinfo request failed: %s: %s", type(e).__name__, e)
        return []
    if info.get("sub") != claims.get("sub"):  # userinfo must describe the same user
        log.warning("userinfo sub does not match ID token")
        return []
    return _as_groups(info.get(claim)) or []


@router.get("/logout")
async def logout(request: Request):
    request.session.clear()
    return _message(request, 200, "Abgemeldet", "Du bist abgemeldet.", "Wieder anmelden")
