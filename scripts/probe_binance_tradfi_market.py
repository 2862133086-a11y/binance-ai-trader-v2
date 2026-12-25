"""Probe all currently listed Binance USDT-settled individual-equity perpetuals.

Read-only public REST requests only. No API key, account endpoint or order call.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from backend.market_data.binance_tradfi_market_runtime import (
    collect_all_listed_usdt_equity_perpetual_snapshots,
)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="Optional JSON output file")
    args = parser.parse_args(argv)
    result = collect_all_listed_usdt_equity_perpetual_snapshots()
    rendered = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(rendered, encoding="utf-8")
        temporary.replace(path)
    print(rendered, end="")
    return 0 if result.get("error_count", 0) == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
