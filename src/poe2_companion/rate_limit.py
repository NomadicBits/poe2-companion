"""GGG X-Rate-Limit header parser and fixed-interval request pacers."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Mapping


@dataclass(slots=True)
class BucketLimit:
    """Single GGG rate-limit window (hits allowed per period + penalty seconds)."""

    max_hits: int
    period: int
    penalty: int
    current_hits: int = 0
    restricted_seconds: int = 0


def parse_rate_limit_pair(limit_header: str, state_header: str) -> list[BucketLimit]:
    """Parse matching GGG `X-Rate-Limit-<Rule>` and `-State` header values."""
    limits = [seg.strip() for seg in limit_header.split(",") if seg.strip()]
    states = [seg.strip() for seg in state_header.split(",") if seg.strip()]
    buckets: list[BucketLimit] = []

    for idx, limit_seg in enumerate(limits):
        limit_parts = limit_seg.split(":")
        if len(limit_parts) != 3:
            continue
        try:
            max_hits, period, penalty = (int(x) for x in limit_parts)
        except ValueError:
            continue

        cur_hits = 0
        restricted = 0
        if idx < len(states):
            state_parts = states[idx].split(":")
            if len(state_parts) >= 3:
                try:
                    cur_hits = int(state_parts[0])
                    restricted = int(state_parts[2])
                except ValueError:
                    pass

        buckets.append(
            BucketLimit(
                max_hits=max_hits,
                period=period,
                penalty=penalty,
                current_hits=cur_hits,
                restricted_seconds=restricted,
            )
        )
    return buckets


class PolicyRateLimiter:
    """Tracks GGG dynamic X-Rate-Limit policies and enforces safe cooldowns."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._blocked_until: dict[str, float] = {}

    def wait_if_needed(self, policy: str) -> float:
        """Sleep until requests for `policy` are permitted; returns seconds waited."""
        with self._lock:
            until = self._blocked_until.get(policy, 0.0)
        delay = max(0.0, until - time.monotonic())
        if delay > 0:
            time.sleep(delay)
        return delay

    def update_from_headers(
        self,
        policy: str,
        headers: Mapping[str, str],
        now: float | None = None,
    ) -> float:
        """Update backoff timestamps from HTTP response headers; returns wait seconds."""
        cur = time.monotonic() if now is None else now
        lower_headers = {k.lower(): v for k, v in headers.items()}
        wait_seconds = 0.0

        retry_after = lower_headers.get("retry-after")
        if retry_after:
            try:
                wait_seconds = max(wait_seconds, float(retry_after))
            except ValueError:
                pass

        rules_raw = lower_headers.get("x-rate-limit-rules", "")
        for rule in [r.strip() for r in rules_raw.split(",") if r.strip()]:
            rule_key = rule.lower()
            limit_hdr = lower_headers.get(f"x-rate-limit-{rule_key}", "")
            state_hdr = lower_headers.get(f"x-rate-limit-{rule_key}-state", "")
            if not limit_hdr:
                continue
            for bucket in parse_rate_limit_pair(limit_hdr, state_hdr):
                if bucket.restricted_seconds > 0:
                    wait_seconds = max(wait_seconds, float(bucket.restricted_seconds))
                elif bucket.current_hits >= max(1, bucket.max_hits - 1):
                    # Approach bucket ceiling gracefully before triggering penalty.
                    wait_seconds = max(wait_seconds, float(bucket.period) / max(1, bucket.max_hits))

        if wait_seconds > 0:
            with self._lock:
                prev = self._blocked_until.get(policy, 0.0)
                self._blocked_until[policy] = max(prev, cur + wait_seconds)

        return wait_seconds


class IntervalLimiter:
    """Thread-safe minimum-interval spacer for public API endpoints."""

    def __init__(self, min_interval_seconds: float) -> None:
        self.min_interval = max(0.0, min_interval_seconds)
        self._lock = threading.Lock()
        self._last_call = 0.0

    def wait(self) -> float:
        """Reserve the next slot and sleep if called sooner than `min_interval`."""
        with self._lock:
            now = time.monotonic()
            remaining = max(0.0, (self._last_call + self.min_interval) - now)
            if remaining > 0:
                time.sleep(remaining)
            self._last_call = time.monotonic()
            return remaining
