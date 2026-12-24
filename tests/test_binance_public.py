
import json
from unittest.mock import patch

from urllib.error import URLError, HTTPError

from backend.market_data.binance_public import get_ticker


class FakeResponse:
    """模拟币安 API 响应。"""

    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self):
        return json.dumps(self.data).encode("utf-8")


def test_get_ticker_success():
    """测试正常获取价格。"""

    response_data = {
        "symbol": "BTCUSDT",
        "price": "95000.50",
    }

    with patch(
        "backend.market_data.binance_public.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_ticker("BTCUSDT")

    assert result["status"] == "success"
    assert result["symbol"] == "BTCUSDT"
    assert result["price"] == 95000.50


def test_symbol_normalization():
    """测试币种名称自动转为大写。"""

    response_data = {
        "symbol": "BTCUSDT",
        "price": "95000",
    }

    with patch(
        "backend.market_data.binance_public.urlopen",
        return_value=FakeResponse(response_data),
    ) as mock_urlopen:
        result = get_ticker(" btcusdt ")

    assert result["status"] == "success"
    mock_urlopen.assert_called_once()


def test_invalid_symbol():
    """测试无效币种名称。"""

    result = get_ticker("")

    assert result["status"] == "error"


def test_non_string_symbol():
    """测试非字符串币种名称。"""

    result = get_ticker(123)

    assert result["status"] == "error"


def test_invalid_price():
    """测试无效价格。"""

    response_data = {
        "symbol": "BTCUSDT",
        "price": "-100",
    }

    with patch(
        "backend.market_data.binance_public.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_ticker("BTCUSDT")

    assert result["status"] == "error"


def test_wrong_returned_symbol():
    """测试返回币种与请求不一致。"""

    response_data = {
        "symbol": "ETHUSDT",
        "price": "3000",
    }

    with patch(
        "backend.market_data.binance_public.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_ticker("BTCUSDT")

    assert result["status"] == "error"


def test_network_error():
    """测试网络连接失败。"""

    with patch(
        "backend.market_data.binance_public.urlopen",
        side_effect=URLError("connection failed"),
    ):
        result = get_ticker("BTCUSDT")

    assert result["status"] == "error"
    assert "网络连接失败" in result["message"]


def test_http_error():
    """测试 HTTP 错误。"""

    error = HTTPError(
        url="https://api.binance.com",
        code=500,
        msg="Server Error",
        hdrs=None,
        fp=None,
    )

    with patch(
        "backend.market_data.binance_public.urlopen",
        side_effect=error,
    ):
        result = get_ticker("BTCUSDT")

    assert result["status"] == "error"
    assert "HTTP 请求失败" in result["message"]


def test_invalid_json_data():
    """测试币安返回错误的数据结构。"""

    with patch(
        "backend.market_data.binance_public.urlopen",
        return_value=FakeResponse([]),
    ):
        result = get_ticker("BTCUSDT")

    assert result["status"] == "error"


def test_missing_price():
    """测试缺少价格字段。"""

    response_data = {
        "symbol": "BTCUSDT",
    }

    with patch(
        "backend.market_data.binance_public.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_ticker("BTCUSDT")

    assert result["status"] == "error"



def test_get_ticker_rejects_boolean_price():
    response_data = {
        "symbol": "BTCUSDT",
        "price": True,
    }

    with patch(
        "backend.market_data.binance_public.urlopen",
        return_value=FakeResponse(response_data),
    ):
        result = get_ticker("BTCUSDT")

    assert result["status"] == "error"
