"""Binance Vision USD-M月度aggTrades批量归档CLI。"""

import argparse
import json
from datetime import datetime, timezone
from urllib.error import HTTPError

from backend.market_data.binance_vision_agg_trade_archive import archive_monthly_agg_trades


def _parse_month(value):
    try:
        parsed = datetime.strptime(value, "%Y-%m").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("月份必须采用YYYY-MM格式") from None
    return parsed.year, parsed.month


def _next_month(year, month):
    return (year + 1, 1) if month == 12 else (year, month + 1)


def main(argv=None, *, archive_func=archive_monthly_agg_trades):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    parser = argparse.ArgumentParser(description="归档Binance Vision USD-M历史聚合成交")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--start-month", type=_parse_month, required=True)
    parser.add_argument("--end-month", type=_parse_month, required=True)
    parser.add_argument("--database", default="data/agg_trade_history.sqlite3")
    parser.add_argument("--batch-size", type=int, default=5000)
    args = parser.parse_args(argv)
    if args.start_month > args.end_month:
        parser.error("--start-month不能晚于--end-month")
    months = []
    current = args.start_month
    while current <= args.end_month:
        months.append(current)
        if len(months) > 120:
            parser.error("单次最多归档120个月，请分批执行")
        current = _next_month(*current)
    reports = []
    for year, month in months:
        try:
            reports.append(archive_func(
                args.symbol.strip().upper(), year, month,
                database_path=args.database, batch_size=args.batch_size,
            ))
        except HTTPError as error:
            reports.append({
                "status": "not_available" if error.code == 404 else "error",
                "year": year, "month": month, "reason": f"HTTP {error.code}",
            })
        except Exception as error:
            reports.append({
                "status": "error", "year": year, "month": month,
                "reason": str(error),
            })
    errors = sum(item["status"] == "error" for item in reports)
    result = {
        "status": "error" if errors else "success",
        "symbol": args.symbol.strip().upper(),
        "months_requested": len(months),
        "months_archived_or_empty": sum(
            item["status"] in {"success", "empty"} for item in reports
        ),
        "months_not_available": sum(
            item["status"] == "not_available" for item in reports
        ),
        "errors": errors, "reports": reports,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
