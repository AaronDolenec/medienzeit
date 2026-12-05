"""A minimal in-process OIDC provider (httpx MockTransport) for tests."""

import base64
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qs, urlparse

import httpx
from joserfc import jwt
from joserfc.jwk import RSAKey

ISSUER = "https://auth.example.org/application/o/medienzeit/"
CLIENT_ID = "client"
CLIENT_SECRET = "oidc-secret"


class FakeProvider:
    def __init__(self):
        self.key = RSAKey.generate_key(2048, parameters={"kid": "k1", "use": "sig", "alg": "RS256"})
        self.claims: dict = {"sub": "user-1", "name": "Erwachsene Person", "groups": ["medienzeit"]}
        self.override: dict = {}  # claims forced into the ID token (e.g. wrong aud)
        self.userinfo: dict | None = None  # served at the userinfo endpoint if set
        self.sign_key = self.key
        self.down = False
        self.pending: dict[str, dict] = {}  # code -> {nonce, challenge, redirect_uri}
        self.token_requests: list[dict] = []

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def authorize(self, location: str) -> tuple[str, str]:
        """Simulate the user logging in at the provider; returns (code, state)."""
        q = {k: v[0] for k, v in parse_qs(urlparse(location).query).items()}
        code = secrets.token_urlsafe(16)
        self.pending[code] = {
            "nonce": q.get("nonce"),
            "challenge": q.get("code_challenge"),
            "method": q.get("code_challenge_method"),
            "redirect_uri": q.get("redirect_uri"),
        }
        return code, q["state"]

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("provider down", request=request)
        url = str(request.url)
        if url == ISSUER + ".well-known/openid-configuration":
            return httpx.Response(200, json={
                "issuer": ISSUER,
                "authorization_endpoint": "https://auth.example.org/application/o/authorize/",
                "token_endpoint": "https://auth.example.org/application/o/token/",
                "jwks_uri": ISSUER + "jwks/",
                "userinfo_endpoint": "https://auth.example.org/application/o/userinfo/",
                "id_token_signing_alg_values_supported": ["RS256"],
            })
        if url == ISSUER + "jwks/":
            return httpx.Response(200, json={"keys": [self.key.as_dict(private=False)]})
        if url == "https://auth.example.org/application/o/token/" and request.method == "POST":
            return self._token(request)
        if url == "https://auth.example.org/application/o/userinfo/":
            if request.headers.get("authorization") != "Bearer at" or self.userinfo is None:
                return httpx.Response(401)
            return httpx.Response(200, json=self.userinfo)
        return httpx.Response(404)

    def _token(self, request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.token_requests.append(form)
        expected_auth = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        if request.headers.get("authorization") != expected_auth:
            return httpx.Response(401, json={"error": "invalid_client"})
        grant = self.pending.pop(form.get("code", ""), None)
        if not grant or form.get("redirect_uri") != grant["redirect_uri"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        verifier = form.get("code_verifier", "")
        digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        if grant["method"] != "S256" or digest != grant["challenge"]:
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": "PKCE"})
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT_ID, "iat": now, "exp": now + 300,
                  "nonce": grant["nonce"], **self.claims, **self.override}
        claims = {k: v for k, v in claims.items() if v is not None}
        id_token = jwt.encode({"alg": "RS256", "kid": "k1"}, claims, self.sign_key)
        return httpx.Response(200, json={
            "access_token": "at", "token_type": "Bearer", "expires_in": 300, "id_token": id_token,
        })


def login(client, provider: FakeProvider, next_url: str = "/"):
    r = client.get("/auth/login", params={"next": next_url})
    assert r.status_code == 302, r.text
    code, state = provider.authorize(r.headers["location"])
    return client.get("/auth/callback", params={"code": code, "state": state})
