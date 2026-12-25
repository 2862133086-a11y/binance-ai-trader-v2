import json

from scripts.extract_binance_usdt_stock_perpetuals import extract_live_stock_contracts


def _record(symbol, *, margin="USDT", quote="USDT", underlying="EQUITY",
            subtype=("COMMON_STOCK",), contract="TRADIFI_PERPETUAL",
            status="TRADING"):
    return {
        "symbol": symbol,
        "pair": symbol,
        "contractType": contract,
        "status": status,
        "baseAsset": symbol.removesuffix("USDT").removesuffix("USDC"),
        "quoteAsset": quote,
        "marginAsset": margin,
        "underlyingType": underlying,
        "underlyingSubType": list(subtype),
        "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}],
    }


def _payload(symbols):
    return {
        "serverTime": 1800000000000,
        "timezone": "UTC",
        "rateLimits": [],
        "exchangeFilters": [],
        "assets": [],
        "symbols": symbols,
    }


def test_extracts_all_usdt_individual_equity_perpetuals_and_excludes_other_products():
    payload = _payload([
        _record("NVDAUSDT"),
        _record("METAUSDT"),
        _record("GOOGLUSDT"),
        _record("AMZNUSDT"),
        _record("MSTRUSDT"),
        _record("CRCLUSDT"),
        _record("COINUSDT"),
        _record("PLTRUSDT"),
        _record("NVDAUSDC", margin="USDC", quote="USDC"),
        _record("KORUUSDT", subtype=("ETF",)),
        _record("BTCUSDT", underlying="COIN", subtype=("CRYPTO",)),
        _record("AAPLUSDT", contract="CURRENT_QUARTER"),
        _record("OLDUSDT", status="SETTLING"),
    ])

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return json.dumps(payload).encode()

    result = extract_live_stock_contracts(
        opener=lambda *_args, **_kwargs: Response(),
        clock_ms=lambda: 1800000000000,
    )
    assert [row["symbol"] for row in result["contracts"]] == [
        "AMZNUSDT", "COINUSDT", "CRCLUSDT", "GOOGLUSDT",
        "METAUSDT", "MSTRUSDT", "NVDAUSDT", "OLDUSDT", "PLTRUSDT",
    ]
    assert result["count"] == 9
    assert result["exchange_server_time_ms"] == 1800000000000
    assert result["contracts"][0]["pair"] == "AMZNUSDT"
    assert result["tradable_count"] == 8
    assert all(row["underlying_type"] in {"EQUITY", "STOCK"} for row in result["contracts"])
    paused = next(row for row in result["contracts"] if row["symbol"] == "OLDUSDT")
    assert paused["tradable"] is False
    assert result["authenticated"] is False
    assert result["read_only"] is True
    assert result["automatic_trading_allowed"] is False
    assert all(row["paper_only"] for row in result["contracts"])


def test_extract_rejects_invalid_capture_clock_before_network_request():
    for invalid in (0, -1, True, "1800000000000"):
        try:
            extract_live_stock_contracts(
                opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network must not run")),
                clock_ms=lambda value=invalid: value,
            )
        except ValueError as error:
            assert "positive integer" in str(error)
        else:
            raise AssertionError("invalid clock must be rejected")


def test_extract_keeps_paused_stock_contract_for_audit_but_marks_not_tradable():
    payload = _payload([_record("NVDAUSDT", status="BREAK")])

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return json.dumps(payload).encode()

    result = extract_live_stock_contracts(
        opener=lambda *_args, **_kwargs: Response(),
        clock_ms=lambda: 1800000000000,
    )
    assert result["count"] == 1
    assert result["tradable_count"] == 0
    assert result["contracts"][0]["tradable"] is False
