import time

import pytest

from backend.market_data.kline_provider import BinanceKlineProvider
from backend.strategy.altcoin_scanner import AltcoinAnomalyScanner


def make_pump_klines():
    candles = []
    for _ in range(21):
        candles.append({
            "open": 100,
            "high": 101,
            "low": 99,
            "close": 100,
            "volume": 100,
        })

    previous_close = 100
    for index in range(11):
        close = 102 + index * 2
        candles.append({
            "open": previous_close,
            "high": close + 1,
            "low": previous_close - 1,
            "close": close,
            "volume": 500,
        })
        previous_close = close

    candles.append({
        "open": 122,
        "high": 130,
        "low": 121,
        "close": 129,
        "volume": 500,
    })
    return candles


def make_early_watch_klines():
    candles = [
        {
            "open": 100,
            "high": 101,
            "low": 99,
            "close": 100,
            "volume": 100,
        }
        for _ in range(21)
    ]
    previous_close = 100
    for close in range(101, 112):
        candles.append({
            "open": previous_close,
            "high": close + 1,
            "low": previous_close - 1,
            "close": close,
            "volume": 250,
        })
        previous_close = close

    candles.append({
        "open": 111,
        "high": 112,
        "low": 109,
        "close": 110,
        "volume": 250,
    })
    return candles


def make_scanner(monkeypatch, results=None):
    provider = BinanceKlineProvider()
    results = results or {}

    def fake_fetch(symbol, **kwargs):
        if symbol in results:
            return results[symbol]
        return {
            "status": "success",
            "symbol": symbol,
            "data": make_pump_klines(),
        }

    monkeypatch.setattr(
        provider,
        "fetch_and_cache",
        fake_fetch,
    )
    return AltcoinAnomalyScanner(kline_provider=provider)


def test_scan_symbol_returns_research_alert_without_trade_permission(monkeypatch):
    scanner = make_scanner(monkeypatch)

    result = scanner.scan_symbol("dogeusdt")

    assert result["status"] == "success"
    assert result["symbol"] == "DOGEUSDT"
    assert result["alert"] is True
    assert result["stage"] == "pump_detected"
    assert result["short_executable"] is False
    assert "executed" not in result


def test_scan_symbols_deduplicates_and_sorts_alerts(monkeypatch):
    scanner = make_scanner(monkeypatch)

    result = scanner.scan_symbols([
        "DOGEUSDT",
        "XRPUSDT",
        "dogeusdt",
    ])

    assert result["status"] == "success"
    assert result["scanned"] == 2
    assert len(result["alerts"]) == 2
    assert result["alerts"][0]["anomaly_score"] >= (
        result["alerts"][1]["anomaly_score"]
    )
    assert all(
        item["short_executable"] is False
        for item in result["results"]
    )


def test_scan_symbol_fails_closed_on_provider_error(monkeypatch):
    provider = BinanceKlineProvider()

    def broken_fetch(**kwargs):
        raise RuntimeError("public endpoint failed")

    monkeypatch.setattr(provider, "fetch_and_cache", broken_fetch)
    scanner = AltcoinAnomalyScanner(kline_provider=provider)

    result = scanner.scan_symbol("BTCUSDT")

    assert result["status"] == "error"
    assert result["alert"] is False
    assert result["short_executable"] is False


def test_scan_symbols_reports_partial_failures(monkeypatch):
    scanner = make_scanner(
        monkeypatch,
        results={
            "BADUSDT": {
                "status": "error",
                "message": "symbol unavailable",
                "data": [],
            },
        },
    )

    result = scanner.scan_symbols(["DOGEUSDT", "BADUSDT"])

    assert result["status"] == "partial"
    assert result["scanned"] == 2
    assert result["error_count"] == 1
    assert len(result["alerts"]) == 1


def test_scan_symbols_rejects_more_than_maximum(monkeypatch):
    scanner = make_scanner(monkeypatch)

    result = scanner.scan_symbols([
        f"COIN{index}USDT"
        for index in range(51)
    ])

    assert result["status"] == "error"
    assert result["scanned"] == 0


def test_scan_symbols_rejects_invalid_symbol_before_fetch(monkeypatch):
    calls = []
    provider = BinanceKlineProvider()
    monkeypatch.setattr(
        provider,
        "fetch_and_cache",
        lambda **kwargs: calls.append(kwargs),
    )
    scanner = AltcoinAnomalyScanner(kline_provider=provider)

    result = scanner.scan_symbols(["DOGEUSDT", "BAD-USDT"])

    assert result["status"] == "error"
    assert calls == []


@pytest.mark.parametrize(
    "threshold",
    [True, -1, 101, float("nan"), float("inf")],
)
def test_scanner_rejects_invalid_alert_threshold(threshold):
    with pytest.raises(ValueError):
        AltcoinAnomalyScanner(
            alert_score_threshold=threshold
        )



def test_scanner_alerts_on_early_watch_before_full_pump():
    provider = BinanceKlineProvider()
    monkeypatch_results = {
        "EARLYUSDT": {
            "status": "success",
            "symbol": "EARLYUSDT",
            "data": make_early_watch_klines(),
        },
    }

    def fake_fetch(symbol, **kwargs):
        return monkeypatch_results[symbol]

    provider.fetch_and_cache = fake_fetch
    scanner = AltcoinAnomalyScanner(kline_provider=provider)

    result = scanner.scan_symbol("EARLYUSDT")

    assert result["status"] == "success"
    assert result["stage"] == "early_watch"
    assert result["alert"] is True
    assert result["pump_detected"] is False
    assert result["short_executable"] is False
