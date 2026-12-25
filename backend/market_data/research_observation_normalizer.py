"""Research-only normalization for large trades, liquidations and on-chain transfers.

These observations are deliberately not convertible into entry signals or market
risk-filter events. Adapters must preserve upstream identifiers and both event
and observation times; this module performs no network access.
"""
from __future__ import annotations

import hashlib
import math
import re

RESEARCH_SOURCES = {
    "binance_agg_trade": {
        "domain": "binance.com", "kind": "large_trade",
        "id_pattern": re.compile(r"^[0-9]{1,24}$"),
    },
    "binance_force_order": {
        "domain": "binance.com", "kind": "liquidation",
        "id_pattern": re.compile(r"^[A-Za-z0-9._:-]{1,128}$"),
    },
    "etherscan_transaction": {
        "domain": "etherscan.io", "kind": "onchain_transfer",
        "id_pattern": re.compile(r"^0x[a-fA-F0-9]{64}$"),
    },
}
MAX_ABS_AMOUNT_USD = 1_000_000_000_000


def _positive_number(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be finite and positive")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be finite and positive") from None
    if not math.isfinite(number) or not 0 < number <= MAX_ABS_AMOUNT_USD:
        raise ValueError(f"{name} must be finite and positive")
    return number


def normalize_research_observation(source_id, payload, *, now_ms):
    """Normalize one point-in-time research observation, never a trade signal.

    Required: event_time_ms, observed_at_ms, source_event_id, url, amount_usd,
    confidence. On-chain records additionally require chain, block_number,
    block_hash and confirmations. Event timestamps may not be in the future;
    observation timestamps may not be after now_ms or precede event time.
    """
    if source_id not in RESEARCH_SOURCES or not isinstance(payload, dict):
        raise ValueError("unknown research source or invalid payload")
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms invalid")
    policy = RESEARCH_SOURCES[source_id]
    required = {"event_time_ms", "observed_at_ms", "source_event_id",
                "url", "amount_usd", "confidence"}
    if not required.issubset(payload):
        raise ValueError("research observation missing required fields")
    event_time = payload["event_time_ms"]
    observed = payload["observed_at_ms"]
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0
           for v in (event_time, observed)):
        raise ValueError("research timestamps invalid")
    if event_time > observed or observed > now_ms:
        raise ValueError("future or out-of-order observation timestamps")
    if now_ms - observed > 24 * 60 * 60_000:
        raise ValueError("research observation is stale")
    source_event_id = payload["source_event_id"]
    if not isinstance(source_event_id, str) or not policy["id_pattern"].fullmatch(source_event_id):
        raise ValueError("source event identifier invalid")
    url = payload["url"]
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError("HTTPS provenance URL required")
    host = url.split("/", 3)[2].lower().split(":")[0]
    domain = policy["domain"]
    if host != domain and not host.endswith("." + domain):
        raise ValueError("provenance URL host does not match source allowlist")
    amount = _positive_number(payload["amount_usd"], "amount_usd")
    confidence = _positive_number(payload["confidence"], "confidence")
    if confidence > 1:
        raise ValueError("confidence must be between 0 and 1")

    record = {
        "observation_id": hashlib.sha256(
            f"{source_id}|{source_event_id}".encode("utf-8")
        ).hexdigest(),
        "kind": policy["kind"], "source": source_id,
        "source_domain": domain, "source_event_id": source_event_id,
        "source_url": url, "event_time_ms": event_time,
        "observed_at_ms": observed, "observation_age_ms": now_ms - observed,
        "amount_usd": amount, "confidence": confidence,
        "symbol": str(payload.get("symbol", "")).strip().upper() or None,
        "side": payload.get("side"),
        "research_only": True, "requires_human_review": True,
        "entry_signal": False, "trading_authorized": False,
    }
    if policy["kind"] == "large_trade":
        if not isinstance(record["symbol"], str) or not re.fullmatch(r"[A-Z0-9]{2,30}", record["symbol"]):
            raise ValueError("large trade symbol invalid")
        if payload.get("side") not in {"buy", "sell"}:
            raise ValueError("large trade side must be buy or sell")
    elif policy["kind"] == "liquidation":
        if not isinstance(record["symbol"], str) or not re.fullmatch(r"[A-Z0-9]{2,30}", record["symbol"]):
            raise ValueError("liquidation symbol invalid")
        if payload.get("side") not in {"buy", "sell"}:
            raise ValueError("liquidation side must be buy or sell")
    else:
        chain = payload.get("chain")
        block_number = payload.get("block_number")
        block_hash = payload.get("block_hash")
        confirmations = payload.get("confirmations")
        if not isinstance(chain, str) or not chain.strip() or len(chain) > 40:
            raise ValueError("on-chain network invalid")
        if (isinstance(block_number, bool) or not isinstance(block_number, int)
                or block_number <= 0):
            raise ValueError("on-chain block number invalid")
        if not isinstance(block_hash, str) or not re.fullmatch(r"0x[a-fA-F0-9]{64}", block_hash):
            raise ValueError("on-chain block hash invalid")
        if (isinstance(confirmations, bool) or not isinstance(confirmations, int)
                or confirmations < 0):
            raise ValueError("on-chain confirmation count invalid")
        record.update({
            "chain": chain.strip().lower(), "block_number": block_number,
            "block_hash": block_hash.lower(), "confirmations": confirmations,
            "finality_sufficient": confirmations >= int(payload.get("minimum_confirmations", 12)),
        })
    return record
