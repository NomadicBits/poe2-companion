"""Tests for OAuth 2.1 PKCE helpers and GGG X-Rate-Limit backoff math."""

from __future__ import annotations

from poe2_companion.oauth import (
    OAuthTokenStore,
    OAuthTokens,
    build_authorize_url,
    compute_code_challenge,
)
from poe2_companion.rate_limit import PolicyRateLimiter, parse_rate_limit_pair


def test_pkce_s256_rfc7636_vector():
    # RFC 7636 Appendix B test vector
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    expected = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    assert compute_code_challenge(verifier) == expected


def test_authorize_url_params():
    url = build_authorize_url(
        client_id="demo-client",
        redirect_uri="http://127.0.0.1:43210/callback",
        state="abc123",
        code_challenge="chal",
    )
    assert "client_id=demo-client" in url
    assert "code_challenge_method=S256" in url
    assert "account%3Acharacters" in url


def test_token_store_roundtrip(tmp_path):
    store = OAuthTokenStore(tmp_path / "oauth_tokens.json")
    tokens = OAuthTokens(
        access_token="tok-1",
        refresh_token="ref-1",
        scope="account:profile account:characters",
        expires_at=9999999999.0,
        username="exile#1234",
    )
    store.save(tokens)
    loaded = store.load()
    assert loaded is not None
    assert loaded.access_token == "tok-1"
    assert loaded.username == "exile#1234"
    assert not loaded.is_expired()


def test_rate_limit_header_parsing():
    buckets = parse_rate_limit_pair("5:10:60,15:60:300", "5:10:42,10:60:0")
    assert len(buckets) == 2
    assert buckets[0].restricted_seconds == 42
    assert buckets[1].current_hits == 10

    limiter = PolicyRateLimiter()
    wait = limiter.update_from_headers(
        "character-poe2",
        {
            "X-Rate-Limit-Rules": "Account",
            "X-Rate-Limit-Account": "5:10:60",
            "X-Rate-Limit-Account-State": "5:10:42",
        },
        now=100.0,
    )
    assert wait == 42.0
