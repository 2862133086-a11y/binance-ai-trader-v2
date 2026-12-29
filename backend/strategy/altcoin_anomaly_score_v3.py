"""Independent V3.0 altcoin anomaly scorer.

Research-only: this module does not place orders and is not wired into the V2.2
ranking/alert path. Inputs must be derived from validated, closed market data.
"""
from __future__ import annotations

import math
from typing import Any

MARKET_IMPACT_NOTIONAL_USDT = 1000.0
CORE_ADMISSION_THRESHOLD = 50.0

CORE_WEIGHTS = {
    "volume_same_utc_slot": 15.0,
    "volume_vs_recent_median": 10.0,
    "taker_buy_imbalance": 10.0,
    "taker_net_flow": 10.0,
    "taker_persistence": 5.0,
    "oi_growth": 10.0,
    "oi_price_alignment": 5.0,
    "oi_persistence": 5.0,
    "price_momentum": 8.0,
    "relative_strength": 6.0,
    "breakout_confirmation": 6.0,
    "order_book_imbalance": 4.0,
    "spread": 3.0,
    "market_impact": 3.0,
}
AUXILIARY_WEIGHTS = {
    "ma_trend": 5.0,
    "volatility_health": 4.0,
    "multi_timeframe_confluence": 4.0,
    "funding_health": 3.0,
    "btc_environment": 4.0,
}
CORE_REQUIRED = (
    "same_utc_slot_quote_volume_ratio",
    "quote_volume_vs_median_ratio",
    "taker_buy_ratio",
    "taker_net_flow_quote_usdt",
    "baseline_quote_volume_median_usdt",
    "taker_buy_ratio_last_4",
    "oi_change_1h_percent",
    "price_change_1h_percent",
    "price_change_4x15m_percent",
    "oi_change_last_4_percent",
    "relative_strength_vs_btc_percent",
    "relative_strength_vs_eth_percent",
    "breakout_confirmed",
    "breakout_percent",
    "order_book_imbalance",
    "spread_bps",
    "max_side_impact_bps",
)
AUX_REQUIRED = (
    "ma_aligned",
    "ma_slopes_aligned",
    "price_on_trend_side",
    "volatility_ratio",
    "trend_5m",
    "trend_15m",
    "trend_1h",
    "funding_rate",
    "btc_trend",
    "target_direction",
)


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    return result


def _linear(value: float, low: float, high: float, weight: float) -> float:
    if high <= low:
        raise ValueError("high must be greater than low")
    return weight * min(1.0, max(0.0, (value - low) / (high - low)))


def _direction(value: Any, name: str) -> str:
    if value not in ("up", "down", "neutral", "unknown"):
        raise ValueError(f"{name} must be up/down/neutral/unknown")
    return value


def _grade(score: float) -> str:
    if score >= 105:
        return "极强异动"
    if score >= 90:
        return "强异动"
    if score >= 75:
        return "中等异动"
    if score >= 60:
        return "弱异动"
    return "无明显异动"


def score_altcoin_anomaly_v3(
    metrics: dict, *, data_quality_passed: bool = False,
    market_cap_rank: int | None = None, market_cap_as_of_ms: int | None = None,
    now_ms: int | None = None, market_cap_top10_exclusion_verified: bool = False,
) -> dict:
    """Score normalized metrics using the agreed V3.0 100+20 point model.

    All 15m core inputs must be based on closed 15m candles. 5m and 1h inputs
    are auxiliary only. Missing core inputs yield status='incomplete'; no
    missing field is silently converted to zero. A caller must explicitly
    confirm independent data-quality gates before ranking eligibility is true.
    """
    if not isinstance(metrics, dict):
        raise ValueError("metrics must be a dict")
    if not isinstance(data_quality_passed, bool):
        raise ValueError("data_quality_passed must be bool")
    # CoinGecko global market-cap rank is a hard universe gate. Missing, stale,
    # malformed, or future-dated rank data fails closed before any score is run.
    rank_known = (
        isinstance(market_cap_rank, int)
        and not isinstance(market_cap_rank, bool)
        and market_cap_rank >= 1
    )
    rank_unknown_but_top10_excluded = (
        market_cap_rank is None and market_cap_top10_exclusion_verified is True
    )
    if (
        (not rank_known and not rank_unknown_but_top10_excluded)
        or isinstance(market_cap_as_of_ms, bool)
        or not isinstance(market_cap_as_of_ms, int)
        or market_cap_as_of_ms <= 0
        or isinstance(now_ms, bool)
        or not isinstance(now_ms, int)
        or now_ms <= 0
    ):
        return {
            "version": "3.0", "status": "universe_unverified",
            "universe_filter": "coingecko_global_market_cap_top_10_exclusion",
            "market_cap_rank": None, "core_score": None,
            "auxiliary_score": None, "total_score": None,
            "ranking_eligible": False, "research_only": True,
            "trading_enabled": False,
        }
    rank_age_ms = now_ms - market_cap_as_of_ms
    if rank_age_ms < -300_000 or rank_age_ms > 86_400_000:
        return {
            "version": "3.0", "status": "universe_unverified",
            "universe_filter": "coingecko_global_market_cap_top_10_exclusion",
            "market_cap_rank": market_cap_rank, "core_score": None,
            "auxiliary_score": None, "total_score": None,
            "ranking_eligible": False, "research_only": True,
            "trading_enabled": False,
        }
    if rank_known and market_cap_rank <= 10:
        return {
            "version": "3.0", "status": "excluded_top_10_market_cap",
            "universe_filter": "coingecko_global_market_cap_top_10_exclusion",
            "market_cap_source": "coingecko",
            "market_cap_rank": market_cap_rank,
            "core_score": None, "auxiliary_score": None, "total_score": None,
            "ranking_eligible": False, "research_only": True,
            "trading_enabled": False,
        }

    missing_core = [key for key in CORE_REQUIRED if key not in metrics or metrics[key] is None]
    missing_aux = [key for key in AUX_REQUIRED if key not in metrics or metrics[key] is None]

    core = {}
    auxiliary = {}

    # Core volume
    if not missing_core:
        r_slot = _number(metrics["same_utc_slot_quote_volume_ratio"], "same_utc_slot_quote_volume_ratio")
        r_recent = _number(metrics["quote_volume_vs_median_ratio"], "quote_volume_vs_median_ratio")
        core["volume_same_utc_slot"] = _linear(r_slot, 1.0, 4.0, 15.0)
        core["volume_vs_recent_median"] = _linear(r_recent, 1.0, 4.0, 10.0)

        taker_ratio = _number(metrics["taker_buy_ratio"], "taker_buy_ratio")
        if not 0.0 <= taker_ratio <= 1.0:
            raise ValueError("taker_buy_ratio must be between 0 and 1")
        core["taker_buy_imbalance"] = _linear(abs(taker_ratio - 0.5), 0.0, 0.2, 10.0)

        baseline = _number(metrics["baseline_quote_volume_median_usdt"], "baseline_quote_volume_median_usdt")
        net_flow = _number(metrics["taker_net_flow_quote_usdt"], "taker_net_flow_quote_usdt")
        if baseline <= 0:
            raise ValueError("baseline_quote_volume_median_usdt must be positive")
        core["taker_net_flow"] = _linear(abs(net_flow) / baseline, 0.0, 1.0, 10.0)

        flow_history = metrics["taker_buy_ratio_last_4"]
        if not isinstance(flow_history, (list, tuple)) or len(flow_history) != 4:
            raise ValueError("taker_buy_ratio_last_4 must contain exactly 4 values")
        flow_values = [_number(v, "taker_buy_ratio_last_4") for v in flow_history]
        if any(not 0.0 <= value <= 1.0 for value in flow_values):
            raise ValueError("taker_buy_ratio_last_4 values must be between 0 and 1")
        dominant_sign = 1 if net_flow > 0 else (-1 if net_flow < 0 else 0)
        persistence = sum(
            1 for value in flow_values
            if (dominant_sign > 0 and value >= 0.55)
            or (dominant_sign < 0 and value <= 0.45)
        )
        core["taker_persistence"] = 5.0 * persistence / 4.0

        oi_change = _number(metrics["oi_change_1h_percent"], "oi_change_1h_percent")
        price_change = _number(metrics["price_change_1h_percent"], "price_change_1h_percent")
        core["oi_growth"] = _linear(oi_change, 0.0, 5.0, 10.0)
        if abs(price_change) < 0.05 or abs(oi_change) < 0.05:
            core["oi_price_alignment"] = 2.5
        elif price_change * oi_change > 0:
            core["oi_price_alignment"] = 5.0
        else:
            core["oi_price_alignment"] = 0.0

        oi_history = metrics["oi_change_last_4_percent"]
        if not isinstance(oi_history, (list, tuple)) or len(oi_history) != 4:
            raise ValueError("oi_change_last_4_percent must contain exactly 4 values")
        oi_values = [_number(v, "oi_change_last_4_percent") for v in oi_history]
        core["oi_persistence"] = 5.0 * sum(1 for value in oi_values if value > 0) / 4.0

        price_change_4x15m = _number(metrics["price_change_4x15m_percent"], "price_change_4x15m_percent")
        core["price_momentum"] = _linear(abs(price_change_4x15m), 0.0, 4.0, 8.0)
        rs_btc = _number(metrics["relative_strength_vs_btc_percent"], "relative_strength_vs_btc_percent")
        rs_eth = _number(metrics["relative_strength_vs_eth_percent"], "relative_strength_vs_eth_percent")
        core["relative_strength"] = _linear((abs(rs_btc) + abs(rs_eth)) / 2.0, 0.0, 3.0, 6.0)

        breakout_pct = _number(metrics["breakout_percent"], "breakout_percent")
        if not isinstance(metrics["breakout_confirmed"], bool):
            raise ValueError("breakout_confirmed must be bool")
        core["breakout_confirmation"] = _linear(abs(breakout_pct), 0.0, 1.0, 6.0) if metrics["breakout_confirmed"] else 0.0

        imbalance = _number(metrics["order_book_imbalance"], "order_book_imbalance")
        if not -1.0 <= imbalance <= 1.0:
            raise ValueError("order_book_imbalance must be between -1 and 1")
        core["order_book_imbalance"] = 4.0 * min(1.0, abs(imbalance) / 0.5)
        spread = _number(metrics["spread_bps"], "spread_bps")
        if spread < 0:
            raise ValueError("spread_bps cannot be negative")
        core["spread"] = 3.0 if spread <= 2 else (2.0 if spread <= 5 else (1.0 if spread <= 10 else 0.0))
        impact = _number(metrics["max_side_impact_bps"], "max_side_impact_bps")
        if impact < 0:
            raise ValueError("max_side_impact_bps cannot be negative")
        core["market_impact"] = 3.0 if impact <= 5 else (2.0 if impact <= 10 else (1.0 if impact <= 25 else 0.0))

    if not missing_aux:
        ma_flags = (
            metrics["ma_aligned"],
            metrics["ma_slopes_aligned"],
            metrics["price_on_trend_side"],
        )
        if any(not isinstance(flag, bool) for flag in ma_flags):
            raise ValueError("MA alignment inputs must be bool")
        ma_parts = ma_flags
        auxiliary["ma_trend"] = (2.0 if ma_parts[0] else 0.0) + (1.5 if ma_parts[1] else 0.0) + (1.5 if ma_parts[2] else 0.0)

        volatility_ratio = _number(metrics["volatility_ratio"], "volatility_ratio")
        if volatility_ratio < 0:
            raise ValueError("volatility_ratio cannot be negative")
        auxiliary["volatility_health"] = (
            4.0 if 1.5 <= volatility_ratio <= 3.0
            else (2.0 if 0.8 <= volatility_ratio < 1.5 or 3.0 < volatility_ratio <= 5.0 else 0.0)
        )

        directions = [_direction(metrics[f"trend_{tf}"], f"trend_{tf}") for tf in ("5m", "15m", "1h")]
        known = [d for d in directions if d in ("up", "down")]
        auxiliary["multi_timeframe_confluence"] = 4.0 if len(known) == 3 and len(set(known)) == 1 else (2.0 if len(known) >= 2 and len(set(known)) == 1 else 0.0)

        funding = abs(_number(metrics["funding_rate"], "funding_rate"))
        auxiliary["funding_health"] = 3.0 if funding <= 0.0001 else (2.0 if funding <= 0.0003 else (1.0 if funding <= 0.0005 else 0.0))

        btc = _direction(metrics["btc_trend"], "btc_trend")
        target = _direction(metrics["target_direction"], "target_direction")
        auxiliary["btc_environment"] = 4.0 if btc == target and btc in ("up", "down") else (2.0 if btc == "neutral" or target == "neutral" else 0.0)

    core_complete = not missing_core
    auxiliary_complete = not missing_aux
    core_score = round(sum(core.values()), 4) if core_complete else None
    auxiliary_score = round(sum(auxiliary.values()), 4) if auxiliary_complete else None
    total_score = round(core_score + auxiliary_score, 4) if core_complete and auxiliary_complete else None
    eligible = bool(core_complete and auxiliary_complete and data_quality_passed and core_score >= CORE_ADMISSION_THRESHOLD)
    return {
        "version": "3.0",
        "status": "success" if core_complete and auxiliary_complete else "incomplete",
        "primary_interval": "15m",
        "closed_candles_only": True,
        "universe_filter": "coingecko_global_market_cap_top_10_exclusion",
        "market_cap_source": "coingecko",
        "market_cap_rank": market_cap_rank,
        "market_cap_rank_as_of_ms": market_cap_as_of_ms if rank_known else None,
        "market_cap_snapshot_as_of_ms": market_cap_as_of_ms,
        "market_cap_top10_exclusion_verified": True,
        "core_score": core_score,
        "core_max_score": 100.0,
        "auxiliary_score": auxiliary_score,
        "auxiliary_max_score": 20.0,
        "total_score": total_score,
        "total_max_score": 120.0,
        "market_impact_notional_usdt": MARKET_IMPACT_NOTIONAL_USDT,
        "grade": _grade(total_score) if total_score is not None else None,
        "core_admission": (
            "priority" if core_score is not None and core_score >= 75
            else ("ranked" if core_score is not None and core_score >= CORE_ADMISSION_THRESHOLD
                  else ("watchlist" if core_score is not None and core_score >= 38.0
                        else "excluded"))
        ) if core_score is not None else "incomplete",
        "ranking_eligible": eligible,
        "data_quality_passed": bool(data_quality_passed),
        "component_scores": {"core": core, "auxiliary": auxiliary},
        "missing_core_metrics": missing_core,
        "missing_auxiliary_metrics": missing_aux,
        "research_only": True,
        "trading_enabled": False,
    }
