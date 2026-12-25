"""Run chronological chart-pattern OOS reports from the local 2-year Kline archive.

This CLI reads only archived public candles. It never fetches credentials,
creates orders, or promotes patterns into executable strategy signals.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone

from backend.backtest.pattern_oos_validation import (
    SUPPORTED_PATTERNS,
    build_pattern_evaluation_rows,
    evaluate_pattern_walk_forward,
)
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.kline_integrity_checker import (
    ALIGNMENT_OFFSET_MS, KlineIntegrityChecker,
)
from backend.strategy.box_pattern import analyze_box_breakout
from backend.strategy.double_top_bottom_pattern import analyze_double_top_bottom
from backend.strategy.flag_pattern import analyze_flag_breakout
from backend.strategy.head_shoulders_pattern import analyze_head_shoulders_breakout
from backend.strategy.triangle_pattern import analyze_triangle_breakout
from backend.strategy.wedge_pattern import analyze_wedge_breakout
from backend.strategy.price_channel import analyze_price_channel
from backend.strategy.liquidity_sweep import analyze_liquidity_sweep

def _channel_candidate(pattern, signal, direction):
    def detector(history, **kwargs):
        result = analyze_price_channel(history, **kwargs)
        candidate = result.get("status") == "confirmed" and result.get("signal") == signal
        return {
            **result, "status": "confirmed" if candidate else "no_candidate",
            "pattern": pattern, "direction": direction,
            "lookahead_safe": True,
        }
    return detector


def _sweep_candidate(pattern, signal, direction):
    def detector(history, **kwargs):
        result = analyze_liquidity_sweep(history, **kwargs)
        candidate = result.get("status") == "success" and result.get("signal") == signal
        return {
            **result, "status": "confirmed" if candidate else "no_candidate",
            "pattern": pattern, "direction": direction,
            "lookahead_safe": True,
        }
    return detector


DETECTORS = {
    "bull_flag": analyze_flag_breakout,
    "bear_flag": analyze_flag_breakout,
    "symmetrical_triangle": analyze_triangle_breakout,
    "ascending_triangle": analyze_triangle_breakout,
    "descending_triangle": analyze_triangle_breakout,
    "horizontal_box": analyze_box_breakout,
    "rising_wedge": analyze_wedge_breakout,
    "falling_wedge": analyze_wedge_breakout,
    "head_and_shoulders_top": analyze_head_shoulders_breakout,
    "inverse_head_and_shoulders": analyze_head_shoulders_breakout,
    "double_top": analyze_double_top_bottom,
    "double_bottom": analyze_double_top_bottom,
    "channel_upside_breakout": _channel_candidate(
        "channel_upside_breakout", "upside_breakout", "bullish"
    ),
    "channel_downside_breakout": _channel_candidate(
        "channel_downside_breakout", "downside_breakout", "bearish"
    ),
    "bullish_liquidity_sweep": _sweep_candidate(
        "bullish_liquidity_sweep", "bullish_sweep", "bullish"
    ),
    "bearish_liquidity_sweep": _sweep_candidate(
        "bearish_liquidity_sweep", "bearish_sweep", "bearish"
    ),
}
TWO_YEARS_MS = 730 * 24 * 60 * 60 * 1000


def build_parser():
    parser = argparse.ArgumentParser(
        description="按形态运行独立时间顺序样本外研究报告"
    )
    parser.add_argument("--market", choices=("spot", "futures"), default="futures")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--interval", required=True)
    parser.add_argument("--database", default="data/market_history.sqlite3")
    parser.add_argument("--pattern", choices=tuple(sorted(SUPPORTED_PATTERNS)) + ("all",), default="all")
    parser.add_argument("--lookahead-bars", type=int, default=12)
    parser.add_argument("--min-train", type=int, default=500)
    parser.add_argument("--test-size", type=int, default=100)
    parser.add_argument("--embargo-bars", type=int, default=12)
    parser.add_argument("--round-trip-cost-bps", type=float, required=True)
    parser.add_argument("--funding-cost-r", type=float, default=0.0)
    parser.add_argument("--limit", type=int, default=100_000)
    return parser


def run(args):
    symbol = args.symbol.strip().upper()
    store = KlineArchiveStore(args.database)
    coverage_rows = store.coverage(args.market, symbol, args.interval)
    if not coverage_rows:
        raise ValueError("本地归档没有该市场/交易对/周期的数据")
    coverage = coverage_rows[0]
    final_close_time = coverage["last_close_time"]
    now_ms = int(time.time() * 1000)
    interval_slack_ms = (
        31 * 24 * 60 * 60 * 1000 if args.interval == "1M"
        else KlineIntegrityChecker(args.interval).interval_ms
    )
    if final_close_time > now_ms or now_ms - final_close_time > interval_slack_ms + 5_000:
        raise ValueError("本地K线归档末端过旧或时间异常，不能代表最近两年")
    available_coverage_ms = final_close_time - coverage["first_open_time"]
    if available_coverage_ms < TWO_YEARS_MS:
        raise ValueError("本地K线归档不足最近两年，拒绝生成正式验证报告")
    window_start_ms = final_close_time - TWO_YEARS_MS
    if args.interval == "1M":
        start_dt = datetime.fromtimestamp(window_start_ms / 1000, tz=timezone.utc)
        if (start_dt.day == 1 and start_dt.hour == 0 and start_dt.minute == 0
                and start_dt.second == 0 and start_dt.microsecond == 0):
            expected_first_open = window_start_ms
        elif start_dt.month == 12:
            expected_first_open = int(datetime(
                start_dt.year + 1, 1, 1, tzinfo=timezone.utc
            ).timestamp() * 1000)
        else:
            expected_first_open = int(datetime(
                start_dt.year, start_dt.month + 1, 1, tzinfo=timezone.utc
            ).timestamp() * 1000)
    else:
        offset = ALIGNMENT_OFFSET_MS.get(args.interval, 0)
        step = KlineIntegrityChecker(args.interval).interval_ms
        expected_first_open = (
            ((window_start_ms - offset + step - 1) // step) * step + offset
        )
    cursor = max(coverage["first_open_time"], window_start_ms)
    klines = []
    while cursor <= final_close_time:
        page = store.query_klines(
            args.market, symbol, args.interval,
            start_time_ms=cursor, end_time_ms=final_close_time,
            limit=args.limit,
        )
        if not page:
            break
        klines.extend(page)
        if len(klines) > 500_000:
            raise ValueError("两年样本超过研究引擎50万行上限，请使用更高周期分批研究")
        next_cursor = page[-1]["open_time"] + 1
        if next_cursor <= cursor:
            raise ValueError("历史K线分页游标没有前进")
        cursor = next_cursor
        if len(page) < args.limit:
            break
    if len(klines) < args.min_train + args.lookahead_bars + 50:
        raise ValueError("本地归档样本不足，无法进行可靠的时间顺序样本外验证")
    if klines[0]["open_time"] != expected_first_open:
        raise ValueError("最近两年窗口起点缺少应有的第一根K线，拒绝生成正式验证报告")
    coverage_ms = klines[-1]["close_time"] - klines[0]["open_time"]
    interval_slack_ms = (
        31 * 24 * 60 * 60 * 1000 if args.interval == "1M"
        else KlineIntegrityChecker(args.interval).interval_ms
    )
    if coverage_ms < TWO_YEARS_MS - interval_slack_ms:
        raise ValueError("最近两年K线窗口的有效覆盖不足，拒绝生成正式验证报告")
    gaps = store.find_gaps(
        args.market, symbol, args.interval,
        start_time_ms=window_start_ms, end_time_ms=final_close_time,
        max_gaps=100_000,
    )
    if gaps:
        raise ValueError(
            f"最近两年历史K线存在{len(gaps)}个或更多周期缺口，拒绝生成无缺口正式验证报告"
        )
    patterns = sorted(SUPPORTED_PATTERNS) if args.pattern == "all" else [args.pattern]
    reports = []
    for pattern in patterns:
        rows = build_pattern_evaluation_rows(
            klines,
            pattern=pattern,
            detector=DETECTORS[pattern],
            lookahead_bars=args.lookahead_bars,
            round_trip_cost_bps=args.round_trip_cost_bps,
            funding_cost_r=args.funding_cost_r,
        )
        result = evaluate_pattern_walk_forward(
            rows,
            pattern=pattern,
            min_train=args.min_train,
            test_size=args.test_size,
            embargo_bars=max(args.embargo_bars, args.lookahead_bars),
        )
        result["dataset"] = {
            "market": args.market,
            "symbol": symbol,
            "interval": args.interval,
            "candle_count": len(klines),
            "first_open_time_ms": klines[0]["open_time"],
            "last_close_time_ms": klines[-1]["close_time"],
            "coverage_days": round(coverage_ms / 86_400_000, 2),
            "window_start_ms": window_start_ms,
            "window_end_ms": final_close_time,
            "pagination_complete": True,
            "continuous_interval_gaps": 0,
        }
        result["label_definition"] = {
            "event_detection": (
                "future high/low expands at least 1 ATR from decision close in either direction; "
                "precision/recall here measure large-move event coverage, not direction prediction"
            ),
            "directional": (
                "future horizon close displacement of at least 1 ATR up/down; "
                "directional precision/recall are reported separately and neutral outcomes are excluded"
            ),
        }
        result["cost_assumptions"] = {
            "round_trip_cost_bps": args.round_trip_cost_bps,
            "funding_cost_r_per_trade": args.funding_cost_r,
            "warning": (
                "fixed cost proxy only; replace with point-in-time fee tier, "
                "historical spread/slippage and actual funding events before acceptance"
            ),
        }
        result["execution_enabled"] = False
        result["standalone_entry_enabled"] = False
        reports.append(result)
    return {
        "status": "research_only",
        "market": args.market,
        "symbol": symbol,
        "interval": args.interval,
        "pattern_reports": reports,
        "acceptance": "not_accepted_until_real_costs_confidence_intervals_baselines_and_multiple_testing",
    }


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        result = run(args)
    except (ValueError, OSError, RuntimeError) as error:
        print(json.dumps({"status": "blocked", "reason": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
