"""Binance Vision 月度历史K线批量归档CLI。"""

import argparse
import json
from datetime import datetime, timezone
from urllib.error import HTTPError

from backend.market_data.binance_vision_archive import archive_monthly_klines


def _parse_month(value):
    try:
        parsed = datetime.strptime(value, "%Y-%m").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("月份必须采用YYYY-MM格式") from None
    return parsed.year, parsed.month


def _next_month(year, month):
    return (year + 1, 1) if month == 12 else (year, month + 1)


def main(argv=None, *, archive_func=archive_monthly_klines):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    parser = argparse.ArgumentParser(description="从Binance Vision归档月度历史K线")
    parser.add_argument("--market", choices=("spot", "futures"), required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--interval", required=True)
    parser.add_argument("--start-month", type=_parse_month, required=True)
    parser.add_argument("--end-month", type=_parse_month, required=True)
    parser.add_argument("--database", default="data/market_history.sqlite3")
    args = parser.parse_args(argv)
    start = args.start_month
    end = args.end_month
    if start > end:
        parser.error("--start-month不能晚于--end-month")
    months = []
    current = start
    while current <= end:
        months.append(current)
        if len(months) > 120:
            parser.error("单次最多归档120个月，请分批执行")
        current = _next_month(*current)

    reports = []
    for year, month in months:
        try:
            result = archive_func(
                args.market, args.symbol.strip().upper(), args.interval,
                year, month, database_path=args.database,
            )
            reports.append(result)
        except HTTPError as error:
            reports.append({
                "status": "not_available" if error.code == 404 else "error",
                "year": year, "month": month,
                "reason": f"HTTP {error.code}",
            })
        except Exception as error:
            reports.append({
                "status": "error", "year": year, "month": month,
                "reason": str(error),
            })
    errors = sum(item["status"] == "error" for item in reports)
    available = sum(item["status"] in {"success", "empty"} for item in reports)
    result = {
        "status": "error" if errors else "success",
        "market": args.market, "symbol": args.symbol.strip().upper(),
        "interval": args.interval, "months_requested": len(months),
        "months_archived_or_empty": available,
        "months_not_available": sum(item["status"] == "not_available" for item in reports),
        "errors": errors, "reports": reports,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
