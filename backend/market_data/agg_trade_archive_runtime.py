"""公开 aggTrade 实时归档入口；默认关闭，必须显式启用。"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading

from backend.market_data.binance_agg_trade_websocket import BinanceAggTradeArchiveStream


def main(environ=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    values = os.environ if environ is None else environ
    enabled = values.get("AGG_TRADE_ARCHIVE_ENABLED", "").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        print(json.dumps({
            "status": "disabled",
            "reason": "实时聚合成交归档默认关闭；设置AGG_TRADE_ARCHIVE_ENABLED=true显式启用",
        }, ensure_ascii=False))
        return 2
    symbols = tuple(dict.fromkeys(
        item.strip().upper()
        for item in values.get("AGG_TRADE_ARCHIVE_SYMBOLS", "").split(",")
        if item.strip()
    ))
    database_path = values.get(
        "AGG_TRADE_ARCHIVE_DB_PATH", "data/agg_trade_history.sqlite3",
    )
    try:
        stream = BinanceAggTradeArchiveStream(
            symbols, database_path=database_path,
            on_gap=lambda event: print(
                json.dumps({"type": "agg_trade_gap", **event}, ensure_ascii=False),
                file=sys.stderr, flush=True,
            ),
            on_status=lambda status: print(
                json.dumps({"type": "stream_status", **status}, ensure_ascii=False),
                file=sys.stderr, flush=True,
            ),
        )
    except Exception as error:
        print(json.dumps({"status": "error", "reason": str(error)}, ensure_ascii=False))
        return 2

    def stop(signum, frame):
        stream.stop()

    previous_handlers = {}
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, stop)
    monitor_stop = threading.Event()

    def emit_health():
        while not monitor_stop.wait(60):
            print(json.dumps({
                "type": "stream_health", **stream.snapshot(),
            }, ensure_ascii=False, default=str), file=sys.stderr, flush=True)

    monitor = threading.Thread(
        target=emit_health, name="agg-trade-health-monitor", daemon=True,
    )
    monitor.start()
    try:
        result = stream.run_forever()
        print(json.dumps(result, ensure_ascii=False, default=str))
        return 0
    finally:
        stream.stop()
        monitor_stop.set()
        monitor.join(timeout=2)
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    raise SystemExit(main())
