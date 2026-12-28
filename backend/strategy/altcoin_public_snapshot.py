"""Safe, bounded public snapshot for the read-only altcoin dashboard."""

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import tempfile


_MAX_RESULTS = 20
_MAX_SNAPSHOT_BYTES = 256 * 1024
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,26}USDT$")
_STAGE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_ALLOWED_STATUSES = {"success", "partial", "error"}


def _finite_number(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or abs(value) > 1e15
    ):
        return None
    return value


def _safe_timestamp(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).isoformat()


def build_public_snapshot(record):
    """Return a strict field allowlist; never copy arbitrary source fields."""
    if not isinstance(record, dict):
        raise ValueError("扫描记录格式无效")
    scanned_at = _safe_timestamp(record.get("scanned_at"))
    result = record.get("result")
    if scanned_at is None or not isinstance(result, dict):
        raise ValueError("扫描记录缺少有效时间或结果")

    status = result.get("status")
    if not isinstance(status, str) or status not in _ALLOWED_STATUSES:
        status = "error"

    raw_results = result.get("results", [])
    if not isinstance(raw_results, list):
        raw_results = []
    public_results = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol")
        if (
            not isinstance(symbol, str)
            or not _SYMBOL_RE.fullmatch(symbol)
            or not symbol.endswith("USDT")
        ):
            continue
        stage = item.get("stage")
        if not isinstance(stage, str) or not _STAGE_RE.fullmatch(stage):
            stage = "unknown"
        market = item.get("market_context")
        if not isinstance(market, dict):
            market = {}
        public_item = {
            "symbol": symbol,
            "underlying_type": (
                market.get("underlying_type")
                if isinstance(market.get("underlying_type"), str)
                else None
            ),
            "status": item.get("status")
            if isinstance(item.get("status"), str)
            and item.get("status") in {"success", "error"}
            else "error",
            "stage": stage,
            "anomaly_score": _finite_number(item.get("anomaly_score")),
            "alert": item.get("status") == "success" and item.get("alert") is True,
            "early_move_detected": item.get("early_move_detected") is True,
            "pump_detected": item.get("pump_detected") is True,
            "exhaustion_signal": item.get("exhaustion_signal") is True,
            "reversal_confirmed": item.get("reversal_confirmed") is True,
            "market": {
                "last_price": _finite_number(market.get("last_price")),
                "price_change_percent": _finite_number(
                    market.get("price_change_percent")
                ),
                "quote_volume": _finite_number(market.get("quote_volume")),
                "volume_change_ratio": _finite_number(market.get("volume_change_ratio")),
            },
        }
        public_results.append(public_item)

    # Rank all valid public records before applying the output cap. Otherwise,
    # an early low-scoring record could crowd a later high-scoring anomaly out.
    public_results.sort(
        key=lambda item: (
            item["anomaly_score"] is None,
            -item["anomaly_score"] if item["anomaly_score"] is not None else 0,
            item["symbol"],
        )
    )
    public_results = public_results[:_MAX_RESULTS]

    def safe_count(key):
        value = result.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, int):
            return 0
        return min(max(value, 0), 1000000)

    snapshot = {
        "schema_version": 2,
        "scanned_at": scanned_at,
        "published_at": datetime.now(timezone.utc).isoformat(),
        "iteration": min(max(record.get("iteration", 0), 0), 1000000000)
        if isinstance(record.get("iteration"), int)
        and not isinstance(record.get("iteration"), bool)
        else 0,
        "status": status,
        "scanned": safe_count("scanned"),
        "candidate_count": safe_count("candidate_count"),
        "error_count": safe_count("error_count"),
        "leverage_context_error_count": safe_count(
            "leverage_context_error_count"
        ),
        "alert_count": sum(item["alert"] for item in public_results),
        "results": public_results,
        "research_only": True,
        "trading_enabled": False,
    }
    encoded = json.dumps(
        snapshot,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(encoded) > _MAX_SNAPSHOT_BYTES:
        raise ValueError("公开研究快照超过容量限制")
    return snapshot


def write_public_snapshot(record, output_path):
    """Atomically publish a bounded JSON snapshot with public read permissions."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = build_public_snapshot(record)
    encoded = json.dumps(
        snapshot,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_path, 0o644)
        os.replace(temporary_path, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    return snapshot
