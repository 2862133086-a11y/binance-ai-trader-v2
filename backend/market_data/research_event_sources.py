"""Trusted, point-in-time market-event source policy and normalization.

Network acquisition is deliberately separated from normalization. Adapters
must only ingest official/public endpoints and preserve source timestamps;
unknown sources and stale snapshots cannot be promoted to trusted events.
"""
from __future__ import annotations

import hashlib
import re

SOURCE_POLICY = {
    "binance_official": {"trust": 1.00, "domain": "binance.com", "types": ("exchange_announcement", "security_incident", "token_unlock")},
    "sec_edgar": {"trust": 1.00, "domain": "sec.gov", "types": ("regulatory", "issuer_filing")},
    "federal_reserve": {"trust": 1.00, "domain": "federalreserve.gov", "types": ("macro",)},
    "bls": {"trust": 1.00, "domain": "bls.gov", "types": ("macro",)},
    "bea": {"trust": 1.00, "domain": "bea.gov", "types": ("macro",)},
    "treasury": {"trust": 1.00, "domain": "treasury.gov", "types": ("macro",)},
    "official_exchange": {"trust": 0.95, "domain": "nyse.com", "types": ("exchange_announcement",)},
}
IMPACT_WINDOWS_MS = {
    "macro": {"pre": 60 * 60_000, "post": 120 * 60_000},
    "exchange_announcement": {"pre": 15 * 60_000, "post": 90 * 60_000},
    "security_incident": {"pre": 0, "post": 24 * 60 * 60_000},
    "token_unlock": {"pre": 6 * 60 * 60_000, "post": 24 * 60 * 60_000},
    "regulatory": {"pre": 0, "post": 12 * 60 * 60_000},
    "issuer_filing": {"pre": 0, "post": 4 * 60 * 60_000},
}
_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def normalize_official_event(source_id, payload):
    """Normalize one upstream event; caller supplies already-fetched raw data."""
    if source_id not in SOURCE_POLICY or not isinstance(payload, dict):
        raise ValueError("unknown source or invalid payload")
    required = ("title", "event_type", "event_time_ms", "published_at_ms", "url")
    if any(key not in payload for key in required):
        raise ValueError("event is missing required point-in-time fields")
    policy = SOURCE_POLICY[source_id]
    event_type = payload["event_type"]
    if event_type not in policy["types"] or event_type not in IMPACT_WINDOWS_MS:
        raise ValueError("event type is not authorized for this source")
    title = payload["title"]
    url = payload["url"]
    if not isinstance(title, str) or not title.strip() or len(title) > 300:
        raise ValueError("invalid title")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError("official HTTPS source URL required")
    host = url.split("/", 3)[2].lower().split(":")[0]
    domain = policy["domain"]
    if host != domain and not host.endswith("." + domain):
        raise ValueError("URL host does not match source allowlist")
    event_time = payload["event_time_ms"]
    published = payload["published_at_ms"]
    if any(isinstance(x, bool) or not isinstance(x, int) or x < 0
           for x in (event_time, published)):
        raise ValueError("invalid event timestamps")
    if published > event_time + 365 * 24 * 60 * 60_000:
        raise ValueError("publication timestamp is implausibly late")
    severity = payload.get("severity", "medium")
    if severity not in {"low", "medium", "high", "critical"}:
        raise ValueError("invalid event severity")
    upstream_id = str(payload.get("source_event_id") or "").strip()
    if upstream_id and not _ID_RE.fullmatch(upstream_id):
        raise ValueError("invalid upstream event id")
    identity = upstream_id or f"{source_id}|{event_type}|{published}|{title.strip()}"
    event_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    window = IMPACT_WINDOWS_MS[event_type]
    return {
        "event_id": event_id, "event_type": event_type,
        "title": title.strip(), "source": source_id, "severity": severity,
        "source_domain": domain, "source_trust": policy["trust"],
        "source_url": url, "published_at_ms": published,
        "event_time_ms": event_time,
        "impact_start_ms": max(0, event_time - window["pre"]),
        "impact_end_ms": event_time + window["post"],
        "market_wide": bool(payload.get("market_wide", event_type == "macro")),
        "symbols": tuple(sorted(set(str(s).upper() for s in payload.get("symbols", ())))),
        "point_in_time_safe": True,
        "requires_human_review": True,
    }


def rank_event_sources(events):
    """Return a deterministic source-quality summary without inventing scores."""
    if not isinstance(events, list):
        raise ValueError("events must be a list")
    counts = {}
    for event in events:
        if not isinstance(event, dict) or event.get("source") not in SOURCE_POLICY:
            raise ValueError("untrusted or malformed event")
        source = event["source"]
        counts[source] = counts.get(source, 0) + 1
    return [{"source": source, "trust": SOURCE_POLICY[source]["trust"],
             "event_count": count}
            for source, count in sorted(counts.items())]


def to_market_event_filter_payload(event):
    """Convert a normalized event into the existing fail-closed risk-filter schema."""
    if not isinstance(event, dict) or event.get("source") not in SOURCE_POLICY:
        raise ValueError("normalized trusted event required")
    event_type = event.get("event_type")
    if event_type == "issuer_filing":
        event_type = "regulatory"
    if event_type not in {"macro", "exchange_announcement", "security_incident",
                          "token_unlock", "regulatory", "other"}:
        raise ValueError("event type cannot be passed to the market risk filter")
    start = event.get("impact_start_ms")
    end = event.get("impact_end_ms")
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0
           for value in (start, end)) or end < start:
        raise ValueError("normalized impact window is invalid")
    symbols = event.get("symbols", ())
    if not isinstance(symbols, (tuple, list)) or len(symbols) > 100:
        raise ValueError("invalid symbol scope")
    return {
        "event_id": event["event_id"],
        "event_type": event_type,
        "severity": event["severity"],
        "title": event["title"],
        "start_time_ms": start,
        "end_time_ms": end,
        "symbols": list(symbols),
        "market_wide": bool(event.get("market_wide", event_type == "macro")),
        "source": event["source"],
    }
