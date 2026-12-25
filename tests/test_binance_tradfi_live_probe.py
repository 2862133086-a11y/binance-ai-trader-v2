from backend.market_data.binance_tradfi_live_probe import build_live_probe_report


def test_live_probe_report_only_reports_public_equity_candidates_without_authorizing():
    payload = {
        "serverTime": 1800000000000,
        "timezone": "UTC",
        "rateLimits": [],
        "exchangeFilters": [],
        "assets": [],
        "symbols": [
            {
                "symbol": "NVDAUSDT",
                "pair": "NVDAUSDT",
                "contractType": "TRADIFI_PERPETUAL",
                "status": "TRADING",
                "baseAsset": "NVDA",
                "quoteAsset": "USDT",
                "marginAsset": "USDT",
                "underlyingType": "EQUITY",
                "underlyingSubType": ["COMMON_STOCK"],
                "onboardDate": 1760000000000,
                "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}],
                "apiKey": "must-not-appear",
            },
            {
                "symbol": "BTCUSDT",
                "pair": "BTCUSDT",
                "contractType": "PERPETUAL",
                "status": "TRADING",
                "baseAsset": "BTC",
                "quoteAsset": "USDT",
                "marginAsset": "USDT",
                "underlyingType": "COIN",
                "underlyingSubType": [],
                "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.1"}],
            },
        ],
    }
    report = build_live_probe_report(
        payload, observed_at_ms=1800000000100,
    )
    assert report["exchange_info_symbol_count"] == 2
    assert report["non_coin_symbol_count"] == 1
    assert report["equity_candidate_count"] == 1
    candidate = report["equity_candidates"][0]
    assert candidate["symbol"] == "NVDAUSDT"
    assert candidate["underlying_subtype"] == ["COMMON_STOCK"]
    assert candidate["classification_evidence"] == "candidate_only_live_value_unverified"
    assert "apiKey" not in candidate
    assert report["classification_values_verified"] is False
    assert report["automatic_trading_allowed"] is False
    assert report["paper_only"] is True


def test_live_probe_records_http_451_as_blocked_without_fallback():
    from urllib.error import HTTPError

    from backend.market_data.binance_tradfi_live_probe import capture_live_probe_report

    def blocked_opener(url, timeout):
        raise HTTPError(url, 451, "Unavailable For Legal Reasons", {}, None)

    report = capture_live_probe_report(
        opener=blocked_opener,
        clock_ms=lambda: 1800000000100,
    )
    assert report["status"] == "blocked_by_source_region_policy"
    assert report["http_status"] == 451
    assert report["equity_candidates"] == []
    assert report["classification_values_verified"] is False
    assert report["automatic_trading_allowed"] is False
    assert "No alternate endpoint" in report["reason"]
