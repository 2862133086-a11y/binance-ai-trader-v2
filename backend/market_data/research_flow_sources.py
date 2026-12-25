"""Research-only provenance and normalization for on-chain flows, whale labels and liquidations.

No network calls are made here. Acquisition adapters must fetch public/authorized
provider data separately and pass the original payload, source URL and observed
timestamp to these validators. None of these records authorizes an order.
"""
from __future__ import annotations

import hashlib
import re
from decimal import Decimal, InvalidOperation, localcontext
from urllib.parse import urlsplit, urlunsplit

SOURCE_CATALOG = {
    "binance_futures_force_order": {
        "domain": "fstream.binance.com", "kind": "liquidation",
        "trust": "official_exchange", "api_key_required": False,
        "coverage": "best_effort_stream_snapshot_not_complete_tape",
        "caveat": "Force-order stream is a sampled public stream; absence is not evidence of no liquidation.",
    },
    "etherscan_v2": {
        "domain": "api.etherscan.io", "kind": "onchain_transfer",
        "trust": "explorer_index", "api_key_required": True,
        "coverage": "indexed_confirmed_and_pending_records_depend_on_endpoint",
        "caveat": "Explorer indexing delay and chain reorgs must be represented.",
    },
    "tronscan": {
        "domain": "apilist.tronscanapi.com", "kind": "onchain_transfer",
        "trust": "explorer_index", "api_key_required": False,
        "coverage": "indexed_transfer_records",
        "caveat": "Explorer indexing and token metadata can lag or be corrected.",
    },
    "mempool_space": {
        "domain": "mempool.space", "kind": "onchain_transfer",
        "trust": "public_explorer", "api_key_required": False,
        "coverage": "bitcoin_mempool_and_confirmed_transactions",
        "caveat": "Address flows are not exchange deposits/withdrawals unless separately attributed.",
    },
    "glassnode": {
        "domain": "api.glassnode.com", "kind": "onchain_metric",
        "trust": "commercial_aggregator", "api_key_required": True,
        "coverage": "provider_defined_aggregated_metrics",
        "caveat": "Aggregated metrics are provider-defined and may be revised.",
    },
    "whale_alert": {
        "domain": "leviathan.whale-alert.io", "kind": "large_transfer",
        "trust": "commercial_attribution_aggregator", "api_key_required": True,
        "coverage": "provider_detected_large_transfers",
        "caveat": "Large-transfer threshold and wallet labels are provider-defined, not proof of intent.",
    },
}

MIN_CHAIN_CONFIRMATIONS = 12
_HASH_RE = re.compile(r"^(0x[a-fA-F0-9]{64}|[a-fA-F0-9]{64})$")
_ADDRESS_RE = re.compile(r"^[A-Za-z0-9:_-]{12,128}$")


def _timestamp(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive millisecond timestamp")
    return value


def _decimal(value, name, *, positive=False):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a decimal value")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} must be a decimal value") from None
    if not result.is_finite() or (positive and result <= 0):
        raise ValueError(f"{name} must be finite and {'positive' if positive else 'valid'}")
    return result


def _source(source_id, url, expected_kind):
    policy = SOURCE_CATALOG.get(source_id)
    if policy is None or policy["kind"] not in {expected_kind, "large_transfer"}:
        raise ValueError("source is not authorized for this record type")
    if not isinstance(url, str):
        raise ValueError("source URL must use HTTPS")
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.port not in {None, 443}):
        raise ValueError("source URL must be a clean HTTPS URL")
    host = parts.hostname.lower()
    domain = policy["domain"]
    if host != domain and not host.endswith("." + domain):
        raise ValueError("source URL host is not allowlisted")
    return policy


def _safe_source_url(url):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def normalize_chain_transfer(source_id, payload, *, source_url, observed_at_ms):
    """Normalize one chain transfer; never infer exchange intent from an address."""
    if not isinstance(payload, dict):
        raise ValueError("transfer payload must be an object")
    policy = _source(source_id, source_url, "onchain_transfer")
    tx_hash = payload.get("tx_hash")
    if not isinstance(tx_hash, str) or not _HASH_RE.fullmatch(tx_hash):
        raise ValueError("transaction hash invalid")
    chain = payload.get("chain")
    asset = payload.get("asset_symbol")
    if not isinstance(chain, str) or not chain.strip() or len(chain) > 32:
        raise ValueError("chain invalid")
    if not isinstance(asset, str) or not asset.strip() or len(asset) > 24:
        raise ValueError("asset symbol invalid")
    sender, recipient = payload.get("from_address"), payload.get("to_address")
    if not isinstance(sender, str) or not _ADDRESS_RE.fullmatch(sender):
        raise ValueError("from address invalid")
    if not isinstance(recipient, str) or not _ADDRESS_RE.fullmatch(recipient):
        raise ValueError("to address invalid")
    raw_amount = _decimal(payload.get("amount"), "amount", positive=True)
    block_time = _timestamp(payload.get("block_time_ms"), "block_time_ms")
    observed = _timestamp(observed_at_ms, "observed_at_ms")
    block_height = payload.get("block_height")
    block_hash = payload.get("block_hash")
    transfer_index = payload.get("transfer_index", 0)
    confirmations = payload.get("confirmations")
    if any(isinstance(x, bool) or not isinstance(x, int) or x < 0
           for x in (block_height, confirmations, transfer_index)):
        raise ValueError("block height, transfer index and confirmations must be nonnegative integers")
    if confirmations > 0 and (
        not isinstance(block_hash, str)
        or not re.fullmatch(r"(0x)?[a-fA-F0-9]{64}", block_hash)
        or block_height <= 0
    ):
        raise ValueError("confirmed transfer requires a valid block hash and height")
    if confirmations == 0 and block_hash is not None and (
        not isinstance(block_hash, str)
        or not re.fullmatch(r"(0x)?[a-fA-F0-9]{64}", block_hash)
    ):
        raise ValueError("provisional transfer block hash invalid")
    decimals = payload.get("token_decimals", 0)
    if isinstance(decimals, bool) or not isinstance(decimals, int) or not 0 <= decimals <= 36:
        raise ValueError("token_decimals invalid")
    amount_is_base_units = payload.get("amount_is_base_units", False)
    if not isinstance(amount_is_base_units, bool):
        raise ValueError("amount_is_base_units must be boolean")
    if amount_is_base_units:
        with localcontext() as context:
            context.prec = max(100, len(raw_amount.as_tuple().digits) + decimals + 4)
            amount = raw_amount.scaleb(-decimals)
            amount_text = (
                format(amount, "f").split(".", 1)[0]
                if amount == amount.to_integral_value()
                else format(amount, f".{decimals}f").rstrip("0").rstrip(".")
            )
    else:
        amount = raw_amount
        amount_text = str(raw_amount)
    direction = payload.get("direction", "transfer")
    if direction not in {"inbound", "outbound", "transfer", "unknown"}:
        raise ValueError("direction invalid")
    identity = f"{chain.lower()}|{tx_hash.lower()}|{block_hash or 'pending'}|{transfer_index}|{sender}|{recipient}|{asset.upper()}|{amount_text}"
    return {
        "record_id": hashlib.sha256(identity.encode()).hexdigest(),
        "record_type": "onchain_transfer", "source_id": source_id,
        "source_domain": policy["domain"], "source_trust": policy["trust"],
        "source_url": _safe_source_url(source_url), "chain": chain.strip().lower(),
        "tx_hash": tx_hash.lower(), "block_height": block_height,
        "block_hash": block_hash.lower() if isinstance(block_hash, str) else None,
        "transfer_index": transfer_index,
        "block_time_ms": block_time, "observed_at_ms": observed,
        "confirmations": confirmations,
        "finality_status": "finalized" if confirmations >= MIN_CHAIN_CONFIRMATIONS else "provisional",
        "from_address": sender, "to_address": recipient,
        "asset_symbol": asset.strip().upper(), "amount": amount_text,
        "raw_amount": str(raw_amount), "amount_is_base_units": amount_is_base_units,
        "token_decimals": decimals, "direction": direction,
        "address_intent_inferred": False, "research_only": True,
        "trading_authorized": False,
    }


def normalize_onchain_metric(*, source_id, metric, asset, value, unit,
                             period_start_ms, period_end_ms, observed_at_ms,
                             source_url, revision=0):
    """Normalize provider-defined aggregate flows/holder metrics with revision timestamps."""
    policy = _source(source_id, source_url, "onchain_metric")
    if source_id != "glassnode":
        raise ValueError("aggregate on-chain metrics require an approved metric provider")
    allowed_metrics = {
        "exchange_netflow", "exchange_inflow", "exchange_outflow",
        "stablecoin_supply", "stablecoin_netflow", "large_holder_netflow",
        "active_addresses", "exchange_reserve",
    }
    if metric not in allowed_metrics:
        raise ValueError("on-chain metric is not allowlisted")
    if not isinstance(asset, str) or not asset.strip() or len(asset) > 24:
        raise ValueError("asset invalid")
    if not isinstance(unit, str) or not unit.strip() or len(unit) > 24:
        raise ValueError("unit invalid")
    start = _timestamp(period_start_ms, "period_start_ms")
    end = _timestamp(period_end_ms, "period_end_ms")
    observed = _timestamp(observed_at_ms, "observed_at_ms")
    if end < start or end > observed:
        raise ValueError("metric period is invalid or future-dated")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise ValueError("revision must be a nonnegative integer")
    metric_value = _decimal(value, "value")
    identity = f"{source_id}|{metric}|{asset.upper()}|{unit}|{start}|{end}|{revision}"
    return {
        "record_id": hashlib.sha256(identity.encode()).hexdigest(),
        "record_type": "onchain_metric", "source_id": source_id,
        "source_domain": policy["domain"], "source_trust": policy["trust"],
        "source_url": _safe_source_url(source_url), "metric": metric,
        "asset": asset.strip().upper(), "value": str(metric_value), "unit": unit,
        "period_start_ms": start, "period_end_ms": end,
        "observed_at_ms": observed, "revision": revision,
        "provider_defined_metric": True, "may_be_revised": True,
        "research_only": True, "trading_authorized": False,
    }


def normalize_wallet_attribution(*, provider_id, address, label, category,
                                 confidence, label_as_of_ms, observed_at_ms,
                                 source_url):
    """Preserve provider attribution separately from chain facts; stale labels are rejected."""
    policy = _source(provider_id, source_url, "large_transfer")
    if provider_id != "whale_alert":
        raise ValueError("provider is not authorized for wallet attribution")
    if not isinstance(address, str) or not _ADDRESS_RE.fullmatch(address):
        raise ValueError("wallet address invalid")
    if not isinstance(label, str) or not label.strip() or len(label) > 120:
        raise ValueError("wallet label invalid")
    if category not in {"exchange", "custodian", "fund", "miner", "protocol",
                        "bridge", "market_maker", "unknown"}:
        raise ValueError("wallet category invalid")
    score = _decimal(confidence, "confidence")
    if score < 0 or score > 1:
        raise ValueError("confidence must be between zero and one")
    label_time = _timestamp(label_as_of_ms, "label_as_of_ms")
    observed = _timestamp(observed_at_ms, "observed_at_ms")
    if label_time > observed or observed - label_time > 7 * 24 * 60 * 60_000:
        raise ValueError("wallet attribution is stale or future-dated")
    return {
        "record_id": hashlib.sha256(f"{provider_id}|{address}".encode()).hexdigest(),
        "record_type": "wallet_attribution", "source_id": provider_id,
        "address": address, "label": label.strip(), "category": category,
        "provider_id": provider_id, "provider_trust": policy["trust"],
        "source_domain": policy["domain"], "source_url": source_url,
        "confidence": str(score), "label_as_of_ms": label_time,
        "observed_at_ms": observed, "source_url": _safe_source_url(source_url),
        "attribution_is_fact": False, "requires_cross_source_confirmation": True,
        "research_only": True, "trading_authorized": False,
    }


def normalize_liquidation_event(payload, *, source_url, observed_at_ms):
    """Normalize Binance USD-M force-order snapshots without claiming full tape coverage."""
    policy = _source("binance_futures_force_order", source_url, "liquidation")
    if not isinstance(payload, dict):
        raise ValueError("liquidation payload must be an object")
    order = payload.get("order")
    if not isinstance(order, dict):
        order = payload.get("o")
    if not isinstance(order, dict):
        raise ValueError("force-order object missing")
    symbol = order.get("symbol", order.get("s"))
    side = order.get("side", order.get("S"))
    quantity = order.get("filled_quantity", order.get("z"))
    price = order.get("average_price", order.get("ap"))
    event_time = order.get("trade_time_ms", order.get("T", payload.get("event_time_ms")))
    if not isinstance(symbol, str) or not symbol.isalnum() or len(symbol) > 30:
        raise ValueError("liquidation symbol invalid")
    if side not in {"BUY", "SELL"}:
        raise ValueError("liquidation side invalid")
    qty = _decimal(quantity, "filled_quantity", positive=True)
    avg_price = _decimal(price, "average_price", positive=True)
    event_time = _timestamp(event_time, "event_time_ms")
    observed = _timestamp(observed_at_ms, "observed_at_ms")
    if event_time > observed + 5_000 or observed - event_time > 60_000:
        raise ValueError("liquidation event is stale or future-dated")
    identity = f"{symbol}|{side}|{qty}|{avg_price}|{event_time}"
    return {
        "record_id": hashlib.sha256(identity.encode()).hexdigest(),
        "record_type": "liquidation_snapshot", "source_id": "binance_futures_force_order",
        "source_domain": policy["domain"], "source_trust": policy["trust"],
        "source_url": _safe_source_url(source_url), "symbol": symbol.upper(), "order_side": side,
        "filled_quantity": str(qty), "average_price": str(avg_price),
        "notional_quote": str(qty * avg_price), "event_time_ms": event_time,
        "observed_at_ms": observed,
        "coverage": policy["coverage"], "coverage_caveat": policy["caveat"],
        "notional_is_exchange_reported_fill_estimate": True,
        "research_only": True, "trading_authorized": False,
    }


def source_catalog():
    """Return a defensive copy of source metadata for UI/research reports."""
    return {key: dict(value) for key, value in SOURCE_CATALOG.items()}
