"""Official Path of Exile OAuth 2.1 (PKCE S256) client and token store."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.parse
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Optional

import httpx

OAUTH_AUTHORIZE_URL = "https://www.pathofexile.com/oauth/authorize"
OAUTH_TOKEN_URL = "https://www.pathofexile.com/oauth/token"
DEFAULT_SCOPES = ["account:profile", "account:characters", "account:stashes"]


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def generate_code_verifier(nbytes: int = 48) -> str:
    """Generate a URL-safe RFC 7636 PKCE code verifier (43-128 chars)."""
    return _b64url(secrets.token_bytes(nbytes))


def compute_code_challenge(verifier: str) -> str:
    """Compute the RFC 7636 S256 PKCE code challenge from `verifier`."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return _b64url(digest)


def build_authorize_url(
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    scopes: Optional[list[str]] = None,
) -> str:
    """Construct the GGG OAuth 2.1 authorization URL."""
    chosen_scopes = scopes or DEFAULT_SCOPES
    params = {
        "client_id": client_id,
        "response_type": "code",
        "scope": " ".join(chosen_scopes),
        "state": state,
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{OAUTH_AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"


@dataclass(slots=True)
class OAuthTokens:
    """Persisted OAuth 2.1 token bundle."""

    access_token: str
    refresh_token: str = ""
    token_type: str = "bearer"
    scope: str = ""
    expires_at: float = 0.0
    sub: str = ""
    username: str = ""

    def is_expired(self, buffer_seconds: int = 300) -> bool:
        if self.expires_at <= 0:
            return False
        return time.time() >= (self.expires_at - buffer_seconds)


class OAuthTokenStore:
    """Reads and writes OAuth tokens with strict 0600 permissions."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Optional[OAuthTokens]:
        if not self.path.is_file():
            return None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not raw.get("access_token"):
                return None
            return OAuthTokens(
                access_token=raw["access_token"],
                refresh_token=raw.get("refresh_token", ""),
                token_type=raw.get("token_type", "bearer"),
                scope=raw.get("scope", ""),
                expires_at=float(raw.get("expires_at", 0.0)),
                sub=raw.get("sub", ""),
                username=raw.get("username", ""),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self, tokens: OAuthTokens) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        payload = json.dumps(asdict(tokens), indent=2)
        self.path.write_text(payload, encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def clear(self) -> bool:
        if self.path.is_file():
            self.path.unlink()
            return True
        return False


def _tokens_from_response(data: dict[str, Any], prev_refresh: str = "") -> OAuthTokens:
    expires_in = float(data.get("expires_in", 36000))
    return OAuthTokens(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token") or prev_refresh,
        token_type=data.get("token_type", "bearer"),
        scope=data.get("scope", ""),
        expires_at=time.time() + expires_in,
        sub=str(data.get("sub", "")),
        username=str(data.get("username", "")),
    )


def exchange_code_for_token(
    *,
    client_id: str,
    code: str,
    redirect_uri: str,
    code_verifier: str,
    user_agent: str,
    client_secret: str = "",
) -> OAuthTokens:
    """Exchange an authorization code for access and refresh tokens."""
    form: dict[str, str] = {
        "client_id": client_id,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": code_verifier,
    }
    if client_secret:
        form["client_secret"] = client_secret

    resp = httpx.post(
        OAUTH_TOKEN_URL,
        data=form,
        headers={"User-Agent": user_agent},
        timeout=15.0,
    )
    resp.raise_for_status()
    return _tokens_from_response(resp.json())


def refresh_access_token(
    *,
    client_id: str,
    refresh_token: str,
    user_agent: str,
    client_secret: str = "",
) -> OAuthTokens:
    """Refresh an expired OAuth access token."""
    form: dict[str, str] = {
        "client_id": client_id,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }
    if client_secret:
        form["client_secret"] = client_secret

    resp = httpx.post(
        OAUTH_TOKEN_URL,
        data=form,
        headers={"User-Agent": user_agent},
        timeout=15.0,
    )
    resp.raise_for_status()
    return _tokens_from_response(resp.json(), prev_refresh=refresh_token)


def run_loopback_oauth_flow(
    *,
    client_id: str,
    user_agent: str,
    token_store: OAuthTokenStore,
    client_secret: str = "",
    port: int = 0,
    scopes: Optional[list[str]] = None,
    timeout_seconds: float = 180.0,
    open_browser: bool = True,
) -> dict[str, Any]:
    """Run local loopback OAuth 2.1 PKCE login flow and store tokens."""
    verifier = generate_code_verifier()
    challenge = compute_code_challenge(verifier)
    expected_state = secrets.token_hex(16)
    done_event = threading.Event()
    result: dict[str, str] = {}

    class _CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            if "error" in qs:
                result["error"] = qs["error"][0]
                msg = b"Authorization failed. You may close this browser tab."
            elif "code" in qs:
                result["code"] = qs["code"][0]
                result["state"] = qs.get("state", [""])[0]
                msg = b"Authorization received by poe2-companion. You may close this tab."
            else:
                result["error"] = "missing_code"
                msg = b"Missing authorization code."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(msg)
            done_event.set()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = HTTPServer(("127.0.0.1", port), _CallbackHandler)
    actual_port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{actual_port}/callback"
    auth_url = build_authorize_url(
        client_id=client_id,
        redirect_uri=redirect_uri,
        state=expected_state,
        code_challenge=challenge,
        scopes=scopes,
    )

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        if open_browser:
            import webbrowser

            webbrowser.open(auth_url)

        if not done_event.wait(timeout=timeout_seconds):
            raise TimeoutError(
                f"Timed out after {timeout_seconds:.0f}s waiting for OAuth callback on {redirect_uri}"
            )
    finally:
        server.shutdown()
        server.server_close()

    if "error" in result:
        raise RuntimeError(f"OAuth authorization error: {result['error']}")
    if result.get("state") != expected_state:
        raise RuntimeError("OAuth state mismatch; aborting token exchange.")

    tokens = exchange_code_for_token(
        client_id=client_id,
        code=result["code"],
        redirect_uri=redirect_uri,
        code_verifier=verifier,
        user_agent=user_agent,
        client_secret=client_secret,
    )
    token_store.save(tokens)
    return {
        "authenticated": True,
        "username": tokens.username,
        "scope": tokens.scope,
        "expires_at": tokens.expires_at,
        "token_path": str(token_store.path),
    }
