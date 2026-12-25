"""Opt-in public Binance force-order research runtime; disabled by default."""
from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time

from backend.market_data.binance_force_order_research import (
    BinanceForceOrderResearchStream,
)

RETENTION_MS = 2 * 365 * 24 * 60 * 60 * 1000


def main(environ=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    values = os.environ if environ is None else environ
    enabled = values.get("FORCE_ORDER_RESEARCH_ENABLED", "").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        print(json.dumps({
            "status": "disabled",
            "reason": "强平研究采集默认关闭；设置 FORCE_ORDER_RESEARCH_ENABLED=true 显式启用",
        }, ensure_ascii=False))
        return 2
    symbols = tuple(dict.fromkeys(
        item.strip().upper()
        for item in values.get("FORCE_ORDER_RESEARCH_SYMBOLS", "").split(",")
        if item.strip()
    ))
    database_path = values.get(
        "FORCE_ORDER_RESEARCH_DB_PATH", "data/force_order_research.sqlite3"
    )
    try:
        stream = BinanceForceOrderResearchStream(
            symbols, database_path=database_path
        )
        cutoff = int(time.time() * 1000) - RETENTION_MS
        pruned = stream.store.prune_before(cutoff)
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
                "type": "force_order_stream_health",
                **stream.stats,
                "symbols": list(stream.symbols),
                "pruned_older_than_two_years": pruned,
            }, ensure_ascii=False, default=str), file=sys.stderr, flush=True)

    monitor = threading.Thread(
        target=emit_health, name="force-order-health-monitor", daemon=True
    )
    monitor.start()
    try:
        stream.run_forever()
        return 0
    finally:
        stream.stop()
        monitor_stop.set()
        monitor.join(timeout=2)
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    raise SystemExit(main())
