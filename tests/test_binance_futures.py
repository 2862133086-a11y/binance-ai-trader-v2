
import json
import time
from unittest.mock import patch

from urllib.error import URLError, HTTPError

from backend.market_data.binance_futures import (
    get_futures_price,
    get_futures_order_book,
    get_futures_24h_tickers,
    get_futures_open_interest_history,
    get_futures_funding_rate,
    get_futures_leverage_context,
    get_futures_global_long_short_ratio,
    get_futures_contract_metadata,
    get_verified_futures_contract_metadata,
)


class FakeResponse:
    """模拟币安合约 API 响应。"""

    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self):
        return json.dumps(self.data).encode("utf-8")


def test_get_futures_price_success():
    """测试正常获取合约价格。"""

    response_data = {
        "symbol": "BTCUSDT",
        "price": "95000.50",
    }

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_price("BTCUSDT")

    assert result["status"] == "success"
    assert result["symbol"] == "BTCUSDT"
    assert result["price"] == 95000.50
    assert result["timestamp"] > 0
    assert result["source"] == "binance_usdm_rest"
    assert result["timestamp_kind"] == "local_received"
    assert result["received_at_ms"] > 0


def test_symbol_normalization():
    """测试币种名称自动转为大写。"""

    response_data = {
        "symbol": "BTCUSDT",
        "price": "95000",
    }

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ) as mock_urlopen:
        result = get_futures_price(" btcusdt ")

    assert result["status"] == "success"
    mock_urlopen.assert_called_once()


def test_invalid_symbol():
    """测试无效币种名称。"""

    result = get_futures_price("")

    assert result["status"] == "error"


def test_non_string_symbol():
    """测试非字符串币种名称。"""

    result = get_futures_price(123)

    assert result["status"] == "error"


def test_invalid_price():
    """测试无效合约价格。"""

    response_data = {
        "symbol": "BTCUSDT",
        "price": "-100",
    }

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_price("BTCUSDT")

    assert result["status"] == "error"


def test_wrong_returned_symbol():
    """测试返回币种与请求不一致。"""

    response_data = {
        "symbol": "ETHUSDT",
        "price": "3000",
    }

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_price("BTCUSDT")

    assert result["status"] == "error"


def test_network_error():
    """测试网络连接失败。"""

    with patch(
        "backend.market_data.binance_futures.urlopen",
        side_effect=URLError("connection failed"),
    ):
        result = get_futures_price("BTCUSDT")

    assert result["status"] == "error"
    assert "网络连接失败" in result["message"]


def test_http_error():
    """测试 HTTP 错误。"""

    error = HTTPError(
        url="https://fapi.binance.com",
        code=500,
        msg="Server Error",
        hdrs=None,
        fp=None,
    )

    with patch(
        "backend.market_data.binance_futures.urlopen",
        side_effect=error,
    ):
        result = get_futures_price("BTCUSDT")

    assert result["status"] == "error"
    assert "HTTP 请求失败" in result["message"]


def test_invalid_json_data():
    """测试错误的数据结构。"""

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse([]),
    ):
        result = get_futures_price("BTCUSDT")

    assert result["status"] == "error"


def test_missing_price():
    """测试缺少价格字段。"""

    response_data = {
        "symbol": "BTCUSDT",
    }

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_price("BTCUSDT")

    assert result["status"] == "error"


def test_get_futures_order_book_success():
    response_data = {
        "lastUpdateId": 12345,
        "bids": [["99.99", "10"]],
        "asks": [["100.01", "12"]],
    }

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_order_book("BTCUSDT", limit=20)

    assert result["status"] == "success"
    assert result["symbol"] == "BTCUSDT"
    assert result["last_update_id"] == 12345
    assert result["bids"] == response_data["bids"]
    assert result["asks"] == response_data["asks"]
    assert result["timestamp"] > 0


def test_get_futures_order_book_rejects_invalid_limit():
    for limit in [0, 1, 15, 1001, True]:
        result = get_futures_order_book("BTCUSDT", limit=limit)
        assert result["status"] == "error"


def test_get_futures_order_book_rejects_invalid_payload():
    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse([]),
    ):
        result = get_futures_order_book("BTCUSDT")

    assert result["status"] == "error"


def test_get_futures_order_book_rejects_missing_update_id():
    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse({
            "bids": [["99.99", "10"]],
            "asks": [["100.01", "12"]],
        }),
    ):
        result = get_futures_order_book("BTCUSDT")

    assert result["status"] == "error"


def test_get_futures_order_book_handles_network_error():
    with patch(
        "backend.market_data.binance_futures.urlopen",
        side_effect=URLError("connection failed"),
    ):
        result = get_futures_order_book("BTCUSDT")

    assert result["status"] == "error"
    assert "网络连接失败" in result["message"]



def test_get_futures_price_rejects_boolean_price():
    response_data = {
        "symbol": "BTCUSDT",
        "price": True,
    }

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_price("BTCUSDT")

    assert result["status"] == "error"



def test_get_futures_24h_tickers_success():
    response_data = [
        {
            "symbol": "BTCUSDT",
            "priceChangePercent": "2.5",
            "quoteVolume": "100000000",
            "lastPrice": "95000",
        },
        {
            "symbol": "ETHBTC",
            "priceChangePercent": "1.0",
            "quoteVolume": "1000",
            "lastPrice": "0.05",
        },
    ]

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_24h_tickers()

    assert result["status"] == "success"
    assert result["count"] == 1
    assert result["data"][0]["symbol"] == "BTCUSDT"
    assert result["data"][0]["quote_volume"] == 100000000


def test_get_futures_24h_tickers_rejects_boolean_market_values():
    response_data = [{
        "symbol": "BTCUSDT",
        "priceChangePercent": True,
        "quoteVolume": "100000000",
        "lastPrice": "95000",
    }]

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_24h_tickers()

    assert result["status"] == "error"
    assert result["data"] == []


def test_get_futures_24h_tickers_rejects_non_list_response():
    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse({"symbol": "BTCUSDT"}),
    ):
        result = get_futures_24h_tickers()

    assert result["status"] == "error"
    assert result["data"] == []


def test_get_futures_24h_tickers_handles_network_error():
    with patch(
        "backend.market_data.binance_futures.urlopen",
        side_effect=URLError("connection failed"),
    ):
        result = get_futures_24h_tickers()

    assert result["status"] == "error"
    assert result["data"] == []



def test_get_futures_open_interest_history_success():
    response_data = [
        {
            "timestamp": 1000,
            "sumOpenInterest": "100",
            "sumOpenInterestValue": "100000",
        },
        {
            "timestamp": int(time.time() * 1000),
            "sumOpenInterest": "110",
            "sumOpenInterestValue": "110000",
        },
    ]

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_open_interest_history("BTCUSDT")

    assert result["status"] == "success"
    assert result["count"] == 2
    assert result["data"][-1]["open_interest"] == 110


def test_get_futures_open_interest_history_rejects_out_of_order_data():
    response_data = [
        {
            "timestamp": int(time.time() * 1000),
            "sumOpenInterest": "100",
            "sumOpenInterestValue": "100000",
        },
        {
            "timestamp": 1000,
            "sumOpenInterest": "110",
            "sumOpenInterestValue": "110000",
        },
    ]

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_open_interest_history("BTCUSDT")

    assert result["status"] == "error"
    assert result["data"] == []


def test_get_futures_open_interest_history_rejects_boolean_values():
    response_data = [
        {
            "timestamp": 1000,
            "sumOpenInterest": True,
            "sumOpenInterestValue": "100000",
        },
        {
            "timestamp": int(time.time() * 1000),
            "sumOpenInterest": "110",
            "sumOpenInterestValue": "110000",
        },
    ]

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_open_interest_history("BTCUSDT")

    assert result["status"] == "error"


def test_get_futures_open_interest_history_rejects_invalid_period_and_limit():
    invalid_period = get_futures_open_interest_history(
        "BTCUSDT",
        period=[],
    )
    invalid_limit = get_futures_open_interest_history(
        "BTCUSDT",
        limit=True,
    )

    assert invalid_period["status"] == "error"
    assert invalid_limit["status"] == "error"


def test_get_futures_funding_rate_success():
    response_data = [{
        "symbol": "BTCUSDT",
        "fundingTime": 2000,
        "fundingRate": "0.0006",
        "markPrice": "95000",
    }]

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_funding_rate("BTCUSDT")

    assert result["status"] == "success"
    assert result["latest"]["funding_rate"] == 0.0006
    assert result["latest"]["mark_price"] == 95000


def test_get_futures_funding_rate_rejects_boolean_rate():
    response_data = [{
        "symbol": "BTCUSDT",
        "fundingTime": 2000,
        "fundingRate": True,
        "markPrice": "95000",
    }]

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_funding_rate("BTCUSDT")

    assert result["status"] == "error"


def test_get_futures_leverage_context_detects_crowded_long_context():
    with patch(
        "backend.market_data.binance_futures.get_futures_open_interest_history",
        return_value={
            "status": "success",
            "symbol": "BTCUSDT",
            "period": "5m",
            "data": [
                {
                    "open_interest": 100,
                    "timestamp": int(time.time() * 1000) - 300_000,
                },
                {
                    "open_interest": 106,
                    "timestamp": int(time.time() * 1000),
                },
            ],
        },
    ), patch(
        "backend.market_data.binance_futures.get_futures_funding_rate",
        return_value={
            "status": "success",
            "latest": {
                "funding_rate": 0.0006,
                "timestamp": int(time.time() * 1000),
            },
        },
    ):
        result = get_futures_leverage_context("BTCUSDT")

    assert result["status"] == "success"
    assert result["open_interest_change_percent"] == 6
    assert result["leverage_signal"] == "long_leverage_crowded"
    assert "不能作为交易指令" in result["warning"]


def test_get_futures_leverage_context_detects_short_crowding():
    with patch(
        "backend.market_data.binance_futures.get_futures_open_interest_history",
        return_value={
            "status": "success",
            "symbol": "BTCUSDT",
            "period": "5m",
            "data": [
                {
                    "open_interest": 100,
                    "timestamp": int(time.time() * 1000) - 300_000,
                },
                {
                    "open_interest": 106,
                    "timestamp": int(time.time() * 1000),
                },
            ],
        },
    ), patch(
        "backend.market_data.binance_futures.get_futures_funding_rate",
        return_value={
            "status": "success",
            "latest": {
                "funding_rate": -0.0006,
                "timestamp": int(time.time() * 1000),
            },
        },
    ):
        result = get_futures_leverage_context("BTCUSDT")

    assert result["leverage_signal"] == "short_leverage_crowded"


def test_get_futures_leverage_context_detects_open_interest_falling():
    with patch(
        "backend.market_data.binance_futures.get_futures_open_interest_history",
        return_value={
            "status": "success",
            "symbol": "BTCUSDT",
            "period": "5m",
            "data": [
                {
                    "open_interest": 100,
                    "timestamp": int(time.time() * 1000) - 300_000,
                },
                {
                    "open_interest": 94,
                    "timestamp": int(time.time() * 1000),
                },
            ],
        },
    ), patch(
        "backend.market_data.binance_futures.get_futures_funding_rate",
        return_value={
            "status": "success",
            "latest": {
                "funding_rate": 0,
                "timestamp": int(time.time() * 1000),
            },
        },
    ):
        result = get_futures_leverage_context("BTCUSDT")

    assert result["leverage_signal"] == "open_interest_falling"


def test_get_futures_leverage_context_fails_closed_when_source_unavailable():
    with patch(
        "backend.market_data.binance_futures.get_futures_open_interest_history",
        return_value={
            "status": "error",
            "message": "OI unavailable",
        },
    ):
        result = get_futures_leverage_context("BTCUSDT")

    assert result["status"] == "error"
    assert "OI unavailable" in result["message"]



def test_get_futures_funding_rate_rejects_mismatched_symbol():
    response_data = [{
        "symbol": "ETHUSDT",
        "fundingTime": 2000,
        "fundingRate": "0.0006",
        "markPrice": "3000",
    }]

    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_funding_rate("BTCUSDT")

    assert result["status"] == "error"
    assert result["data"] == []


def test_get_futures_leverage_context_rejects_stale_funding_timestamp():
    with patch(
        "backend.market_data.binance_futures.get_futures_open_interest_history",
        return_value={
            "status": "success",
            "symbol": "BTCUSDT",
            "period": "5m",
            "data": [
                {
                    "open_interest": 100,
                    "timestamp": int(time.time() * 1000) - 300_000,
                },
                {
                    "open_interest": 106,
                    "timestamp": int(time.time() * 1000),
                },
            ],
        },
    ), patch(
        "backend.market_data.binance_futures.get_futures_funding_rate",
        return_value={
            "status": "success",
            "latest": {
                "funding_rate": 0.0006,
                "timestamp": int(time.time() * 1000) - 25 * 60 * 60 * 1000,
            },
        },
    ):
        result = get_futures_leverage_context("BTCUSDT")

    assert result["status"] == "error"
    assert "指标计算无效" in result["message"]


def test_get_futures_leverage_context_rejects_gapped_open_interest_series():
    now = int(time.time() * 1000)
    with patch(
        "backend.market_data.binance_futures.get_futures_open_interest_history",
        return_value={
            "status": "success",
            "symbol": "BTCUSDT",
            "period": "5m",
            "data": [
                {"open_interest": 100, "timestamp": now - 2 * 60 * 60 * 1000},
                {"open_interest": 106, "timestamp": now},
            ],
        },
    ), patch(
        "backend.market_data.binance_futures.get_futures_funding_rate",
        return_value={
            "status": "success",
            "latest": {
                "funding_rate": 0.0006,
                "timestamp": now,
            },
        },
    ):
        result = get_futures_leverage_context("BTCUSDT")

    assert result["status"] == "error"
    assert "时间序列存在缺口" in result["message"]


def test_get_futures_leverage_context_rejects_future_funding_timestamp():
    now = int(time.time() * 1000)
    with patch(
        "backend.market_data.binance_futures.get_futures_open_interest_history",
        return_value={
            "status": "success",
            "symbol": "BTCUSDT",
            "period": "5m",
            "data": [
                {"open_interest": 100, "timestamp": now - 300_000},
                {"open_interest": 106, "timestamp": now},
            ],
        },
    ), patch(
        "backend.market_data.binance_futures.get_futures_funding_rate",
        return_value={
            "status": "success",
            "latest": {
                "funding_rate": 0.0006,
                "timestamp": now + 120_000,
            },
        },
    ):
        result = get_futures_leverage_context("BTCUSDT")

    assert result["status"] == "error"
    assert "指标计算无效" in result["message"]



def test_get_futures_contract_metadata_filters_and_listing_age():
    server_time = 1_800_000_000_000
    payload = {
        "serverTime": server_time,
        "symbols": [
            {
                "symbol": "BTCUSDT", "status": "TRADING",
                "contractType": "PERPETUAL", "quoteAsset": "USDT",
                "underlyingType": "COIN", "baseAsset": "BTC", "marginAsset": "USDT",
                "onboardDate": server_time - 10 * 86_400_000,
                "deliveryDate": 0,
                "filters": [
                    {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                    {"filterType": "LOT_SIZE", "stepSize": "0.001"},
                ],
            },
            {
                "symbol": "OLDUSDT", "status": "SETTLING",
                "contractType": "PERPETUAL", "quoteAsset": "USDT",
                "underlyingType": "COIN", "baseAsset": "OLD", "marginAsset": "USDT",
                "onboardDate": server_time - 100 * 86_400_000,
                "deliveryDate": server_time + 86_400_000,
                "filters": [],
            },
        ],
    }
    with patch(
        "backend.market_data.binance_futures.time.time", return_value=server_time / 1000,
    ), patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(payload),
    ):
        result = get_futures_contract_metadata("btcusdt")

    assert result["status"] == "success"
    assert result["count"] == 1
    btc = result["data"][0]
    assert btc["symbol"] == "BTCUSDT"
    assert btc["tradable"] is True
    assert btc["listing_age_days"] == 10
    assert btc["filters"]["LOT_SIZE"]["stepSize"] == "0.001"



def test_get_futures_contract_metadata_uses_dedicated_time_endpoint_when_exchange_info_clock_is_stale():
    now = 1_800_000_000_000
    stale_exchange_time = now - 78 * 60 * 1000
    contract_record = {
        "symbol": "BTCUSDT", "status": "TRADING",
        "contractType": "PERPETUAL", "quoteAsset": "USDT",
        "underlyingType": "COIN", "baseAsset": "BTC", "marginAsset": "USDT",
        "onboardDate": now - 10 * 86_400_000, "deliveryDate": 0, "filters": [],
    }
    responses = [
        FakeResponse({"serverTime": stale_exchange_time, "symbols": [contract_record]}),
        FakeResponse({"serverTime": now}),
    ]
    with patch(
        "backend.market_data.binance_futures.time.time", return_value=now / 1000,
    ), patch(
        "backend.market_data.binance_futures.urlopen", side_effect=responses,
    ):
        result = get_futures_contract_metadata()

    assert result["status"] == "success"
    assert result["timestamp_ms"] == now
    assert result["exchange_info_server_time_ms"] == stale_exchange_time
    assert result["timestamp_source"] == "binance_fapi_time"
    assert result["data"][0]["listing_age_days"] == 10


def test_get_futures_contract_metadata_fails_closed_when_dedicated_server_clock_is_skewed():
    now = 1_800_000_000_000
    payload = {
        "serverTime": now,
        "symbols": [{
            "symbol": "BTCUSDT", "status": "TRADING",
            "contractType": "PERPETUAL", "quoteAsset": "USDT",
            "underlyingType": "COIN", "baseAsset": "BTC", "marginAsset": "USDT",
            "onboardDate": now - 10 * 86_400_000, "deliveryDate": 0, "filters": [],
        }],
    }
    responses = [FakeResponse(payload), FakeResponse({"serverTime": now - 120_000})]
    with patch(
        "backend.market_data.binance_futures.time.time", return_value=now / 1000,
    ), patch(
        "backend.market_data.binance_futures.urlopen", side_effect=responses,
    ):
        result = get_futures_contract_metadata()

    assert result["status"] == "error"
    assert "偏差超过60秒" in result["message"]
    assert result["data"] == []

def test_get_futures_contract_metadata_marks_nontrading_contract_not_tradable():
    server_time = 1_800_000_000_000
    payload = {
        "serverTime": server_time,
        "symbols": [{
            "symbol": "OLDUSDT", "status": "SETTLING",
            "contractType": "PERPETUAL", "quoteAsset": "USDT",
            "underlyingType": "COIN", "baseAsset": "OLD", "marginAsset": "USDT",
            "onboardDate": server_time - 100 * 86_400_000,
            "deliveryDate": server_time + 86_400_000,
            "filters": [],
        }],
    }
    with patch(
        "backend.market_data.binance_futures.time.time", return_value=server_time / 1000,
    ), patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(payload),
    ):
        result = get_futures_contract_metadata()

    assert result["status"] == "success"
    assert result["data"][0]["tradable"] is False


def test_get_futures_contract_metadata_rejects_unknown_symbol_and_bad_payload():
    payload = {"serverTime": 1_800_000_000_000, "symbols": []}
    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(payload),
    ):
        assert get_futures_contract_metadata("BTCUSDT")["status"] == "error"

    payload["serverTime"] = True
    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(payload),
    ):
        assert get_futures_contract_metadata()["status"] == "error"




def test_get_futures_contract_metadata_quarantines_malformed_rows():
    server_time = 1_800_000_000_000
    valid_coin = {
        "symbol": "DOGEUSDT", "status": "TRADING",
        "contractType": "PERPETUAL", "quoteAsset": "USDT",
        "underlyingType": "COIN", "baseAsset": "DOGE", "marginAsset": "USDT",
        "onboardDate": server_time - 10 * 86_400_000,
        "deliveryDate": 0, "filters": [],
    }
    malformed = {
        "symbol": "ODDUSDT", "status": "TRADING",
        "contractType": "PERPETUAL", "quoteAsset": "USDT",
        # 缺失 underlyingType：不得推断为加密资产，也不应使其他有效记录全部失效。
        "onboardDate": server_time - 10 * 86_400_000,
        "deliveryDate": 0, "filters": [],
    }
    equity = {
        "symbol": "NVDAUSDT", "status": "TRADING",
        "contractType": "PERPETUAL", "quoteAsset": "USDT",
        "underlyingType": "EQUITY", "baseAsset": "NVDA", "marginAsset": "USDT",
        "onboardDate": server_time - 10 * 86_400_000,
        "deliveryDate": 0, "filters": [],
    }
    with patch(
        "backend.market_data.binance_futures.time.time", return_value=server_time / 1000,
    ), patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse({
            "serverTime": server_time,
            "symbols": [valid_coin, malformed, equity],
        }),
    ):
        result = get_futures_contract_metadata()

    assert result["status"] == "success"
    assert result["rejected_count"] == 1
    by_symbol = {item["symbol"]: item for item in result["data"]}
    assert set(by_symbol) == {"DOGEUSDT", "NVDAUSDT"}
    assert by_symbol["DOGEUSDT"]["tradable"] is True
    assert by_symbol["NVDAUSDT"]["tradable"] is False


def test_get_futures_contract_metadata_fails_closed_for_requested_malformed_symbol():
    server_time = 1_800_000_000_000
    malformed = {
        "symbol": "ODDUSDT", "status": "TRADING",
        "contractType": "PERPETUAL", "quoteAsset": "USDT",
        "onboardDate": server_time - 10 * 86_400_000,
        "deliveryDate": 0, "filters": [],
    }
    with patch(
        "backend.market_data.binance_futures.time.time", return_value=server_time / 1000,
    ), patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse({
            "serverTime": server_time,
            "symbols": [malformed],
        }),
    ):
        result = get_futures_contract_metadata("ODDUSDT")

    assert result["status"] == "error"
    assert result["data"] == []

def test_get_futures_price_preserves_exchange_timestamp_when_valid():
    exchange_time = int(time.time() * 1000) - 500
    response_data = {
        "symbol": "BTCUSDT",
        "price": "95000.50",
        "time": exchange_time,
    }
    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_futures_price("BTCUSDT")
    assert result["status"] == "success"
    assert result["timestamp"] == exchange_time
    assert result["timestamp_kind"] == "exchange"
    assert result["received_at_ms"] >= exchange_time


def test_get_futures_global_long_short_ratio_success():
    payload = [{
        "symbol": "DOGEUSDT",
        "longShortRatio": "1.5",
        "longAccount": "0.6",
        "shortAccount": "0.4",
        "timestamp": 1760000000000,
    }]
    with patch(
        "backend.market_data.binance_futures.urlopen",
        return_value=FakeResponse(payload),
    ):
        result = get_futures_global_long_short_ratio("DOGEUSDT")
    assert result["status"] == "success"
    assert result["latest"]["long_short_ratio"] == 1.5
    assert result["latest"]["long_account"] == 0.6


def test_get_futures_global_long_short_ratio_rejects_invalid_records():
    invalid = [
        {"symbol": "DOGEUSDT", "longShortRatio": "0", "longAccount": "0.5",
         "shortAccount": "0.5", "timestamp": 1760000000000},
        {"symbol": "DOGEUSDT", "longShortRatio": "1.5", "longAccount": "0.8",
         "shortAccount": "0.4", "timestamp": 1760000000000},
        {"symbol": "DOGEUSDT", "longShortRatio": "nan", "longAccount": "0.5",
         "shortAccount": "0.5", "timestamp": 1760000000000},
    ]
    for record in invalid:
        with patch(
            "backend.market_data.binance_futures.urlopen",
            return_value=FakeResponse([record]),
        ):
            result = get_futures_global_long_short_ratio("DOGEUSDT")
        assert result["status"] == "error"



def test_get_verified_futures_contract_metadata_marks_official_exchange_info_source(monkeypatch):
    monkeypatch.setattr(
        "backend.market_data.binance_futures.get_futures_contract_metadata",
        lambda symbol: {
            "status": "success",
            "timestamp_ms": 1_800_000_000_000,
            "data": [{
                "symbol": symbol,
                "status": "TRADING",
                "contract_type": "PERPETUAL",
                "quote_asset": "USDT",
                "underlying_type": "COIN",
            }],
        },
    )

    result = get_verified_futures_contract_metadata("btcusdt")

    assert result["status"] == "success"
    assert result["data"] == [{
        "source": "binance_live_exchange_info_verified",
        "symbol": "BTCUSDT",
        "quoteAsset": "USDT",
        "status": "TRADING",
        "contractType": "PERPETUAL",
        "underlyingType": "COIN",
        "verified_at_ms": 1_800_000_000_000,
    }]


def test_get_verified_futures_contract_metadata_rejects_non_trading_or_non_perpetual(monkeypatch):
    invalid_records = [
        {
            "symbol": "BTCUSDT", "status": "BREAK",
            "contract_type": "PERPETUAL", "quote_asset": "USDT",
            "underlying_type": "COIN",
        },
        {
            "symbol": "BTCUSDT", "status": "TRADING",
            "contract_type": "CURRENT_QUARTER", "quote_asset": "USDT",
            "underlying_type": "COIN",
        },
        {
            "symbol": "BTCUSDT", "status": "TRADING",
            "contract_type": "PERPETUAL", "quote_asset": "",
            "underlying_type": "COIN",
        },
    ]
    for record in invalid_records:
        monkeypatch.setattr(
            "backend.market_data.binance_futures.get_futures_contract_metadata",
            lambda symbol, record=record: {
                "status": "success",
                "timestamp_ms": 1_800_000_000_000,
                "data": [record],
            },
        )
        result = get_verified_futures_contract_metadata("BTCUSDT")
        assert result["status"] == "error"
        assert result["data"] == []


def test_get_verified_futures_contract_metadata_rejects_ambiguous_or_invalid_timestamp(monkeypatch):
    base = {
        "symbol": "BTCUSDT", "status": "TRADING",
        "contract_type": "PERPETUAL", "quote_asset": "USDT",
        "underlying_type": "COIN",
    }
    invalid_payloads = [
        {"status": "success", "timestamp_ms": 1_800_000_000_000, "data": [base, base]},
        {"status": "success", "timestamp_ms": True, "data": [base]},
        {"status": "success", "timestamp_ms": 0, "data": [base]},
    ]
    for payload in invalid_payloads:
        monkeypatch.setattr(
            "backend.market_data.binance_futures.get_futures_contract_metadata",
            lambda symbol, payload=payload: payload,
        )
        result = get_verified_futures_contract_metadata("BTCUSDT")
        assert result["status"] == "error"
        assert result["data"] == []
