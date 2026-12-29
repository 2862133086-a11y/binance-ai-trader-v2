"""Fail-closed CoinGecko global market-cap snapshot and Binance base-asset gate.

Only public market data is used. A Demo API key is read from the environment;
no credentials are embedded in source or returned in result objects.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import threading
import time
from datetime import datetime
from urllib.request import Request, urlopen
from urllib.parse import urlencode

from backend.market_data.http_client import request_json

COINGECKO_BASE_URL = "https://api.coingecko.com/api/v3"
MARKET_CAP_TOP_N = 10
MARKET_PAGE_SIZE = 250
MAX_SNAPSHOT_AGE_MS = 24 * 60 * 60 * 1000
FUTURE_SKEW_MS = 5 * 60 * 1000
REQUEST_TIMEOUT_SECONDS = 15
DEFAULT_CACHE_PATH = "data/coingecko_global_market_cap_top250.json"


def _timestamp_ms(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("CoinGecko last_updated timestamp is missing")
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as error:
        raise ValueError("CoinGecko last_updated timestamp is invalid") from error
    if parsed.tzinfo is None:
        raise ValueError("CoinGecko last_updated timestamp must include a timezone")
    result = int(parsed.timestamp() * 1000)
    if result <= 0:
        raise ValueError("CoinGecko last_updated timestamp is invalid")
    return result


def _finite_positive(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and value > 0
    )


def _normalize_records(records, now_ms):
    if not isinstance(records, list) or len(records) < MARKET_CAP_TOP_N:
        raise ValueError("CoinGecko market list does not contain the global Top 10")
    normalized = []
    seen_ids = set()
    seen_ranks = set()
    top10 = {}
    for item in records:
        if not isinstance(item, dict):
            raise ValueError("CoinGecko market record is malformed")
        coin_id = item.get("id")
        symbol = item.get("symbol")
        rank = item.get("market_cap_rank")
        market_cap = item.get("market_cap", item.get("market_cap_usd"))
        if (
            not isinstance(coin_id, str)
            or not coin_id
            or coin_id != coin_id.strip()
            or not isinstance(symbol, str)
            or not symbol
            or symbol != symbol.strip()
        ):
            raise ValueError("CoinGecko coin id or symbol is invalid")
        symbol = symbol.upper()
        if (
            isinstance(rank, bool)
            or not isinstance(rank, int)
            or rank < 1
            or rank > MARKET_PAGE_SIZE
            or not _finite_positive(market_cap)
        ):
            # A malformed non-Top-10 row is not used for identity mapping.
            if rank in range(1, MARKET_CAP_TOP_N + 1):
                raise ValueError("CoinGecko Top-10 rank or market cap is invalid")
            continue
        if coin_id in seen_ids or rank in seen_ranks:
            raise ValueError("CoinGecko market list contains duplicate id or rank")
        seen_ids.add(coin_id)
        seen_ranks.add(rank)
        try:
            raw_updated_at_ms = item.get("last_updated_ms")
            if (
                isinstance(raw_updated_at_ms, int)
                and not isinstance(raw_updated_at_ms, bool)
                and raw_updated_at_ms > 0
            ):
                updated_at_ms = raw_updated_at_ms
            else:
                updated_at_ms = _timestamp_ms(item.get("last_updated"))
        except ValueError:
            if rank <= MARKET_CAP_TOP_N:
                raise
            continue
        age_ms = now_ms - updated_at_ms
        if age_ms < -FUTURE_SKEW_MS or age_ms > MAX_SNAPSHOT_AGE_MS:
            if rank <= MARKET_CAP_TOP_N:
                raise ValueError("CoinGecko Top-10 market data is stale or future-dated")
            continue
        normalized.append({
            "id": coin_id,
            "symbol": symbol,
            "market_cap_rank": rank,
            "market_cap_usd": float(market_cap),
            "last_updated_ms": updated_at_ms,
        })
        if rank <= MARKET_CAP_TOP_N:
            top10[rank] = normalized[-1]

    if set(top10) != set(range(1, MARKET_CAP_TOP_N + 1)):
        raise ValueError("CoinGecko snapshot is missing one or more Top-10 ranks")
    return normalized, [top10[rank] for rank in range(1, MARKET_CAP_TOP_N + 1)]


def validate_coingecko_market_cap_snapshot(snapshot, *, now_ms):
    """Validate a serialized snapshot, including each Top-10 data timestamp."""
    if not isinstance(snapshot, dict) or snapshot.get("source") != "coingecko":
        raise ValueError("CoinGecko snapshot source is invalid")
    fetched_at_ms = snapshot.get("fetched_at_ms")
    if (
        isinstance(fetched_at_ms, bool)
        or not isinstance(fetched_at_ms, int)
        or fetched_at_ms <= 0
        or fetched_at_ms > now_ms + FUTURE_SKEW_MS
    ):
        raise ValueError("CoinGecko snapshot fetch timestamp is invalid")
    fetch_age_ms = now_ms - fetched_at_ms
    if fetch_age_ms < -FUTURE_SKEW_MS or fetch_age_ms > MAX_SNAPSHOT_AGE_MS:
        raise ValueError("CoinGecko snapshot fetch timestamp is older than 24 hours")
    records, top10 = _normalize_records(snapshot.get("coins"), now_ms)
    top10_as_of_ms = min(item["last_updated_ms"] for item in top10)
    age_ms = now_ms - top10_as_of_ms
    if age_ms < -FUTURE_SKEW_MS or age_ms > MAX_SNAPSHOT_AGE_MS:
        raise ValueError("CoinGecko Top-10 snapshot exceeds the 24-hour freshness limit")
    return {
        "status": "success",
        "source": "coingecko",
        "fetched_at_ms": fetched_at_ms,
        "as_of_ms": top10_as_of_ms,
        "age_ms": age_ms,
        "coins": records,
        "top10": top10,
        "top10_ids": [item["id"] for item in top10],
        "top10_symbols": sorted({item["symbol"] for item in top10}),
    }


class CoinGeckoMarketCapProvider:
    """Daily-cached CoinGecko USD market-cap snapshot with atomic disk cache."""

    def __init__(
        self,
        *,
        api_key=None,
        cache_path=DEFAULT_CACHE_PATH,
        opener=urlopen,
        clock_ms=None,
    ):
        self.api_key = api_key if api_key is not None else os.getenv("COINGECKO_DEMO_API_KEY", "")
        self.cache_path = cache_path
        self.opener = opener
        self.clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        if not callable(self.opener) or not callable(self.clock_ms):
            raise ValueError("opener and clock_ms must be callable")
        self._lock = threading.RLock()
        self._cached_snapshot = None

    def _load_cache(self, now_ms):
        if self._cached_snapshot is not None:
            try:
                return validate_coingecko_market_cap_snapshot(
                    self._cached_snapshot, now_ms=now_ms
                )
            except ValueError:
                self._cached_snapshot = None
        if not self.cache_path:
            return None
        try:
            with open(self.cache_path, "r", encoding="utf-8") as handle:
                cached = json.load(handle)
            return validate_coingecko_market_cap_snapshot(cached, now_ms=now_ms)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return None

    def _save_cache(self, snapshot):
        if not self.cache_path:
            return
        directory = os.path.dirname(os.path.abspath(self.cache_path))
        os.makedirs(directory, exist_ok=True)
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=directory,
                prefix=".coingecko-market-cap-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                json.dump(snapshot, handle, separators=(",", ":"), sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
                temporary_path = handle.name
            os.replace(temporary_path, self.cache_path)
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)

    def fetch_snapshot(self, *, force_refresh=False):
        with self._lock:
            now_ms = self.clock_ms()
            if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
                return {"status": "invalid_data", "reason": "Local clock is invalid"}
            if not force_refresh:
                cached = self._load_cache(now_ms)
                if cached is not None:
                    return cached
            if not isinstance(self.api_key, str) or not self.api_key.strip():
                return {
                    "status": "error",
                    "reason": "COINGECKO_DEMO_API_KEY is not configured",
                    "source": "coingecko",
                }

            query = urlencode({
                "vs_currency": "usd",
                "order": "market_cap_desc",
                "per_page": MARKET_PAGE_SIZE,
                "page": 1,
                "sparkline": "false",
            })
            url = f"{COINGECKO_BASE_URL}/coins/markets?{query}"

            def authenticated_opener(request_url, timeout):
                request = Request(
                    request_url,
                    headers={
                        "x-cg-demo-api-key": self.api_key.strip(),
                        "Accept": "application/json",
                        "User-Agent": "binance-ai-trader-v3-research/1.0",
                    },
                )
                return self.opener(request, timeout=timeout)

            try:
                payload = request_json(
                    url,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                    opener=authenticated_opener,
                    max_retries=2,
                    weight=1,
                    budget=None,
                )
                fetched_at_ms = self.clock_ms()
                if (
                    isinstance(fetched_at_ms, bool)
                    or not isinstance(fetched_at_ms, int)
                    or fetched_at_ms < now_ms
                    or fetched_at_ms - now_ms > FUTURE_SKEW_MS
                ):
                    raise ValueError("CoinGecko request completion time is invalid")
                records, _ = _normalize_records(payload, fetched_at_ms)
                serialized = {
                    "source": "coingecko",
                    "fetched_at_ms": fetched_at_ms,
                    "coins": records,
                }
                snapshot = validate_coingecko_market_cap_snapshot(
                    serialized, now_ms=fetched_at_ms
                )
                self._cached_snapshot = serialized
                try:
                    self._save_cache(serialized)
                except OSError as error:
                    # The current in-memory snapshot remains usable; a restart
                    # will fetch again rather than silently trust stale data.
                    snapshot["cache_warning"] = str(error)
                return snapshot
            except Exception as error:
                return {
                    "status": "error",
                    "source": "coingecko",
                    "reason": f"CoinGecko market-cap snapshot unavailable: {error}",
                }


# Explicit identity aliases backed by Binance contract announcements and the
# corresponding CoinGecko project pages. Do not infer these from ticker text.
# Values are (CoinGecko API id, expected CoinGecko symbol, units per contract unit).
MARKET_CAP_IDENTITY_ALIASES = {
    "HOME": ("home", "HOME", 1),
    "BANK": ("lorenzo-protocol", "BANK", 1),
    "CLO": ("yei-finance", "CLO", 1),
    "SKYAI": ("skyai", "SKYAI", 1),
    "TRUST": ("intuition", "TRUST", 1),
    # Binance's 1000PEPE contract represents 1,000 underlying PEPE per unit.
    "1000PEPE": ("pepe", "PEPE", 1000),
    "RIVER": ("river", "RIVER", 1),
}


def filter_v3_candidates_by_market_cap(candidates, snapshot, *, now_ms):
    """Exclude every Binance contract whose base ticker is in CoinGecko Top 10.

    Candidate-to-CoinGecko identity mapping is exact-symbol based against the
    returned market list. Ambiguous or absent mappings are retained for
    research collection but explicitly marked ineligible for scoring.
    """
    try:
        validated = validate_coingecko_market_cap_snapshot(snapshot, now_ms=now_ms)
    except ValueError as error:
        return {
            "status": "error",
            "reason": str(error),
            "candidates": [],
            "excluded": [],
            "market_cap_filter_status": "unverified",
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }
    if not isinstance(candidates, list) or not candidates:
        return {
            "status": "invalid_data",
            "reason": "Candidate list is empty or invalid",
            "candidates": [],
            "excluded": [],
            "market_cap_filter_status": "unverified",
            "scoring_allowed": False,
            "research_only": True,
            "trading_enabled": False,
        }

    by_symbol = {}
    by_id = {}
    for coin in validated["coins"]:
        by_symbol.setdefault(coin["symbol"], []).append(coin)
        by_id[coin["id"]] = coin
    top10_symbols = set(validated["top10_symbols"])
    selected = []
    excluded = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            return {
                "status": "invalid_data",
                "reason": "Binance candidate record is malformed",
                "candidates": [],
                "excluded": excluded,
                "market_cap_filter_status": "unverified",
                "scoring_allowed": False,
                "research_only": True,
                "trading_enabled": False,
            }
        base_asset = candidate.get("base_asset")
        symbol = candidate.get("symbol")
        if (
            not isinstance(base_asset, str)
            or not base_asset
            or base_asset != base_asset.strip().upper()
            or not base_asset.isalnum()
            or not isinstance(symbol, str)
            or symbol != f"{base_asset}USDT"
        ):
            return {
                "status": "invalid_data",
                "reason": "Binance base asset cannot be verified against its USDT symbol",
                "candidates": [],
                "excluded": excluded,
                "market_cap_filter_status": "unverified",
                "scoring_allowed": False,
                "research_only": True,
                "trading_enabled": False,
            }
        alias = MARKET_CAP_IDENTITY_ALIASES.get(base_asset)
        alias_identity_verified = False
        if alias:
            expected_id, expected_symbol, unit_multiplier = alias
            match = by_id.get(expected_id)
            if match is not None and match["symbol"] != expected_symbol:
                # An observed ID/symbol conflict invalidates the curated alias.
                match = None
            elif match is not None:
                alias_identity_verified = True
            elif expected_id not in set(validated["top10_ids"]):
                # The complete, validated Top-10 is always present even when an
                # explicitly mapped asset falls outside the 250-row page. Its
                # curated ID therefore proves it is not Top-10; rank remains
                # unknown rather than being fabricated.
                alias_identity_verified = True
            matches = [match] if match is not None else []
            mapping_method = "explicit_coingecko_id_alias"
        else:
            matches = by_symbol.get(base_asset, [])
            match = matches[0] if len(matches) == 1 else None
            unit_multiplier = 1
            mapping_method = "unique_exact_symbol"

        # Apply the Top-10 exclusion to the resolved underlying asset, including
        # aliases such as 1000PEPE -> PEPE, rather than the contract ticker.
        top_match = match if match and match["market_cap_rank"] <= MARKET_CAP_TOP_N else None
        if top_match or (not alias and base_asset in top10_symbols):
            if top_match is None:
                top_match = next(
                    (item for item in matches if item and item["market_cap_rank"] <= MARKET_CAP_TOP_N),
                    None,
                )
            excluded.append({
                "symbol": symbol,
                "base_asset": base_asset,
                "market_cap_rank": top_match["market_cap_rank"] if top_match else None,
                "coingecko_id": top_match["id"] if top_match else None,
                "reason": "global_market_cap_top_10",
            })
            continue

        enriched = dict(candidate)
        if match is not None:
            enriched.update({
                "market_cap_rank": match["market_cap_rank"],
                "market_cap_id": match["id"],
                "market_cap_data_as_of_ms": match["last_updated_ms"],
                "market_cap_mapping_status": "verified",
                "market_cap_mapping_method": mapping_method,
                "market_cap_unit_multiplier": unit_multiplier,
                "market_cap_scoring_eligible": True,
                "market_cap_snapshot_as_of_ms": validated["as_of_ms"],
                "market_cap_top10_exclusion_verified": True,
            })
        elif alias_identity_verified:
            enriched.update({
                "market_cap_rank": None,
                "market_cap_id": alias[0],
                "market_cap_data_as_of_ms": None,
                "market_cap_mapping_status": "verified",
                "market_cap_mapping_method": mapping_method,
                "market_cap_unit_multiplier": unit_multiplier,
                "market_cap_scoring_eligible": True,
                "market_cap_snapshot_as_of_ms": validated["as_of_ms"],
                "market_cap_top10_exclusion_verified": True,
            })
        elif len(matches) > 1:
            enriched.update({
                "market_cap_rank": None,
                "market_cap_id": None,
                "market_cap_data_as_of_ms": None,
                "market_cap_mapping_status": "ambiguous",
                "market_cap_mapping_method": None,
                "market_cap_unit_multiplier": None,
                "market_cap_scoring_eligible": False,
            })
        else:
            enriched.update({
                "market_cap_rank": None,
                "market_cap_id": None,
                "market_cap_data_as_of_ms": None,
                "market_cap_mapping_status": "unmapped",
                "market_cap_mapping_method": None,
                "market_cap_unit_multiplier": None,
                "market_cap_scoring_eligible": False,
            })
        selected.append(enriched)

    return {
        "status": "success",
        "source": "coingecko",
        "as_of_ms": validated["as_of_ms"],
        "age_ms": validated["age_ms"],
        "top10_ids": validated["top10_ids"],
        "top10_symbols": validated["top10_symbols"],
        "candidates": selected,
        "excluded": excluded,
        "candidate_count": len(selected),
        "excluded_count": len(excluded),
        "market_cap_filter_status": "passed",
        "market_cap_exclusion_required_before_scoring": False,
        "all_market_cap_mappings_verified": all(
            item["market_cap_mapping_status"] == "verified" for item in selected
        ),
        "scoring_allowed": False,
        "research_only": True,
        "trading_enabled": False,
    }


_DEFAULT_PROVIDER = None
_DEFAULT_PROVIDER_LOCK = threading.Lock()


def fetch_coingecko_market_cap_snapshot():
    """Fetch the process-wide daily snapshot using the configured Demo key."""
    global _DEFAULT_PROVIDER
    with _DEFAULT_PROVIDER_LOCK:
        if _DEFAULT_PROVIDER is None:
            _DEFAULT_PROVIDER = CoinGeckoMarketCapProvider(
                cache_path=os.getenv(
                    "COINGECKO_MARKET_CAP_CACHE_PATH", DEFAULT_CACHE_PATH
                )
            )
        provider = _DEFAULT_PROVIDER
    return provider.fetch_snapshot()
