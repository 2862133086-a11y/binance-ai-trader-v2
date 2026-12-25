"""Post-event confirmation for liquidity sweeps and sustained breaks.

This research-only helper consumes candles strictly after the sweep candle.
It never emits executable orders and never infers intrabar price paths.
"""
from __future__ import annotations

import math

from backend.market_data.data_validator import validate_kline


def classify_liquidity_event(
    *,
    side: str,
    level_low: float,
    level_high: float,
    followup_klines: list,
    breakout_buffer: float = 0.0,
    required_closes: int = 2,
) -> dict:
    """Classify a swept liquidity zone using subsequent CLOSED candles.

    side is high for buy-side liquidity above resistance and low for sell-side
    liquidity below support. A sustained break requires consecutive closes
    beyond the zone plus buffer. A reclaim requires a close through the
    opposite edge. Insufficient/conflicting evidence remains uncertain.
    """
    if side not in {"high", "low"}:
        raise ValueError("side must be high or low")
    values = (level_low, level_high, breakout_buffer)
    if any(
        isinstance(value, bool) or not isinstance(value, (int, float))
        or not math.isfinite(value) for value in values
    ):
        raise ValueError("levels and breakout_buffer must be finite numbers")
    if level_low <= 0 or level_high < level_low or breakout_buffer < 0:
        raise ValueError("liquidity zone or breakout buffer is invalid")
    if not isinstance(required_closes, int) or isinstance(required_closes, bool) or not 1 <= required_closes <= 20:
        raise ValueError("required_closes must be between 1 and 20")
    if not isinstance(followup_klines, list):
        raise ValueError("followup_klines must be a list")
    for index, candle in enumerate(followup_klines):
        if not validate_kline(candle):
            raise ValueError(f"invalid follow-up OHLCV at candle {index}")

    if len(followup_klines) < required_closes:
        return {
            "status": "uncertain",
            "classification": "insufficient_followup",
            "observations": len(followup_klines),
            "required_closes": required_closes,
            "executable_signal": False,
        }

    closes = [float(candle["close"]) for candle in followup_klines]
    if side == "high":
        sustained = all(close > level_high + breakout_buffer for close in closes[-required_closes:])
        reclaimed = closes[-1] < level_low
        direction = "upside"
    else:
        sustained = all(close < level_low - breakout_buffer for close in closes[-required_closes:])
        reclaimed = closes[-1] > level_high
        direction = "downside"

    if sustained and reclaimed:
        classification = "conflicting_evidence"
        status = "uncertain"
    elif sustained:
        classification = f"{direction}_breakout_maintained"
        status = "confirmed"
    elif reclaimed:
        classification = f"{direction}_liquidity_sweep_reclaimed"
        status = "confirmed"
    else:
        classification = "unconfirmed_or_choppy"
        status = "uncertain"

    return {
        "status": status,
        "classification": classification,
        "observations": len(followup_klines),
        "required_closes": required_closes,
        "last_close": closes[-1],
        "executable_signal": False,
        "lookahead_safe": True,
    }
