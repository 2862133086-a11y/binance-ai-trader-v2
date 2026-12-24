"""确保当前版本不会意外接入币安真实下单接口。"""

from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1] / "backend"

FORBIDDEN_LIVE_ORDER_MARKERS = (
    "X-MBX-APIKEY",
    "BINANCE_API_KEY",
    "BINANCE_API_SECRET",
    "/fapi/v1/order",
    "/api/v3/order",
    "/fapi/v1/algoOrder",
    "/dapi/v1/order",
    "/dapi/v1/algoOrder",
    "/sapi/v1/margin/order",
    "/sapi/v1/margin/loan",
    "/sapi/v1/margin/repay",
    "futures_create_order",
    "create_order(",
    "place_order(",
    "new_order(",
)


def test_backend_contains_no_live_exchange_order_api_or_credentials():
    """当前阶段只允许公开行情读取和本地模拟成交。"""

    source_files = sorted(BACKEND_ROOT.rglob("*.py"))
    assert source_files, "backend 源码目录为空"

    violations = []
    for path in source_files:
        source = path.read_text(encoding="utf-8")
        for marker in FORBIDDEN_LIVE_ORDER_MARKERS:
            if marker in source:
                violations.append(f"{path.relative_to(BACKEND_ROOT)}: {marker}")

    assert not violations, (
        "检测到真实交易接口或账户凭证相关代码；"
        "当前版本必须保持 paper-only：\n"
        + "\n".join(violations)
    )
