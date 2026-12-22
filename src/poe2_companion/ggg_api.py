"""Official Grinding Gear Games Path of Exile REST API client."""

from __future__ import annotations

import urllib.parse
from typing import Any, Optional

import httpx

from .config import AppConfig
from .oauth import OAuthTokenStore, OAuthTokens, refresh_access_token
from .rate_limit import PolicyRateLimiter

API_BASE_URL = "https://api.pathofexile.com"
CHARACTER_WINDOW_URL = "https://www.pathofexile.com/character-window"


class GGGAPIError(RuntimeError):
    """Raised when a GGG API call returns an HTTP error or invalid payload."""

    def __init__(self, status_code: int, message: str, body: str = "") -> None:
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code
        self.body = body


class GGGClient:
    """Thin rate-limited wrapper over https://api.pathofexile.com."""

    def __init__(
        self,
        config: AppConfig,
        token_store: Optional[OAuthTokenStore] = None,
        rate_limiter: Optional[PolicyRateLimiter] = None,
    ) -> None:
        self.config = config
        self.token_store = token_store or OAuthTokenStore(config.token_path)
        self.rate_limiter = rate_limiter or PolicyRateLimiter()

    def get_valid_tokens(self) -> Optional[OAuthTokens]:
        """Return non-expired OAuth tokens, auto-refreshing if possible."""
        tokens = self.token_store.load()
        if tokens is None:
            return None
        if tokens.is_expired() and tokens.refresh_token and self.config.client_id:
            refreshed = refresh_access_token(
                client_id=self.config.client_id,
                refresh_token=tokens.refresh_token,
                user_agent=self.config.user_agent,
                client_secret=self.config.client_secret,
            )
            self.token_store.save(refreshed)
            return refreshed
        return tokens

    def _request(
        self,
        path: str,
        *,
        policy: str,
        params: Optional[dict[str, Any]] = None,
        require_auth: bool = True,
    ) -> dict[str, Any]:
        headers = {"User-Agent": self.config.user_agent}
        if require_auth:
            tokens = self.get_valid_tokens()
            if tokens is None:
                raise GGGAPIError(401, "Not authenticated with GGG OAuth 2.1")
            headers["Authorization"] = f"Bearer {tokens.access_token}"

        self.rate_limiter.wait_if_needed(policy)
        url = f"{API_BASE_URL}{path}"
        resp = httpx.get(url, params=params, headers=headers, timeout=15.0)
        self.rate_limiter.update_from_headers(policy, resp.headers)

        if resp.status_code >= 400:
            raise GGGAPIError(resp.status_code, resp.reason_phrase or "API error", resp.text)
        return resp.json()

    def get_profile(self) -> dict[str, Any]:
        """Fetch authenticated account profile (`account:profile`)."""
        return self._request("/profile", policy="account-profile")

    def list_leagues(self, realm: str = "poe2") -> dict[str, Any]:
        """Fetch active leagues (`service:leagues` or public `/league`)."""
        return self._request("/league", policy="leagues", params={"realm": realm}, require_auth=False)

    def list_characters(self, realm: str = "poe2") -> dict[str, Any]:
        """Fetch authenticated character list for `realm` (`account:characters`)."""
        suffix = "" if realm == "pc" else f"/{urllib.parse.quote(realm)}"
        return self._request(f"/character{suffix}", policy=f"character-list-{realm}")

    def get_character(self, name: str, realm: str = "poe2") -> dict[str, Any]:
        """Fetch full character details (`equipment`, `inventory`, `passives`, `jewels`)."""
        suffix = "" if realm == "pc" else f"/{urllib.parse.quote(realm)}"
        encoded_name = urllib.parse.quote(name)
        return self._request(f"/character{suffix}/{encoded_name}", policy=f"character-{realm}")

    def list_stashes(self, league: str, realm: str = "poe2") -> dict[str, Any]:
        """Fetch stash tab metadata for `league` (`account:stashes`)."""
        enc_league = urllib.parse.quote(league)
        path = (
            f"/stash/{enc_league}"
            if realm == "pc"
            else f"/stash/{urllib.parse.quote(realm)}/{enc_league}"
        )
        return self._request(path, policy=f"stash-list-{realm}")

    def get_stash(self, league: str, stash_id: str, realm: str = "poe2") -> dict[str, Any]:
        """Fetch a specific stash tab and its items (`account:stashes`)."""
        enc_league = urllib.parse.quote(league)
        enc_stash = urllib.parse.quote(stash_id)
        path = (
            f"/stash/{enc_league}/{enc_stash}"
            if realm == "pc"
            else f"/stash/{urllib.parse.quote(realm)}/{enc_league}/{enc_stash}"
        )
        return self._request(path, policy=f"stash-{realm}")


def fetch_public_character_window(account_name: str, realm: str = "pc") -> dict[str, Any]:
    """Query legacy public `/character-window/get-characters` (currently PoE1 only)."""
    headers = {"User-Agent": "poe2-companion/0.1.0"}
    resp = httpx.get(
        f"{CHARACTER_WINDOW_URL}/get-characters",
        params={"accountName": account_name, "realm": realm},
        headers=headers,
        timeout=10.0,
    )
    if resp.status_code >= 400:
        return {
            "ok": False,
            "status_code": resp.status_code,
            "error": resp.text[:300],
            "characters": [],
        }
    return {
        "ok": True,
        "status_code": resp.status_code,
        "characters": resp.json(),
        "note": "Legacy character-window only returns PoE1 (realm='pc') characters.",
    }
