"""Pure replay of ordinary PaperTrader fills at a funding settlement boundary.

This module reconstructs only a simulated signed position. It does not write
balances, positions, funding events, or accounting cursors.
"""

import math


PAPER_FILL_TIME_BASIS = "paper_engine_event_time_seconds"


def _finite_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}必须是有限数字，要求对账")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"{name}无效，要求对账") from error
    if not math.isfinite(result):
        raise ValueError(f"{name}必须是有限数字，要求对账")
    return result


def _cursor_for(item):
    return {
        "fill_timestamp": item["fill_timestamp"],
        "event_id": item["event_id"],
    }


def _validate_pages(pages):
    if not isinstance(pages, list) or not pages:
        raise ValueError("成交证据分页缺失，要求对账")

    flattened = []
    previous_cursor = None
    finished = False
    for page_index, page in enumerate(pages):
        if finished:
            raise ValueError("最终分页后仍存在额外页面，要求对账")
        if not isinstance(page, dict) or set(page) != {"items", "next_cursor", "has_more"}:
            raise ValueError("成交证据分页结构无效，要求对账")
        items = page["items"]
        has_more = page["has_more"]
        cursor = page["next_cursor"]
        if not isinstance(items, list) or not isinstance(has_more, bool):
            raise ValueError("成交证据分页内容无效，要求对账")
        if not items:
            if has_more or cursor is not None:
                raise ValueError("空分页却声明存在游标或后续页面，要求对账")
            if page_index != len(pages) - 1:
                raise ValueError("空分页不是最后一页，要求对账")
            finished = True
            continue

        last = items[-1]
        if not isinstance(last, dict):
            raise ValueError("成交证据记录格式无效，要求对账")
        expected_cursor = _cursor_for(last)
        if cursor != expected_cursor:
            raise ValueError("成交证据分页游标与最后记录不一致，要求对账")
        if has_more and page_index == len(pages) - 1:
            raise ValueError("成交证据分页被截断，要求对账")
        if not has_more and page_index != len(pages) - 1:
            raise ValueError("分页提前结束但仍有后续页面，要求对账")

        for item in items:
            if not isinstance(item, dict):
                raise ValueError("成交证据记录格式无效，要求对账")
            timestamp = _finite_number(item.get("fill_timestamp"), "fill_timestamp")
            event_id = item.get("event_id")
            if not isinstance(event_id, str) or not event_id.strip():
                raise ValueError("成交事件ID无效，要求对账")
            if previous_cursor is not None:
                prior_ts, prior_id = previous_cursor
                if (timestamp, event_id) <= (prior_ts, prior_id):
                    raise ValueError("成交证据排序重复或倒退，要求对账")
            previous_cursor = (timestamp, event_id)
            flattened.append(item)
        finished = not has_more

    if not finished:
        raise ValueError("成交证据分页未完整结束，要求对账")
    return flattened


def replay_paper_position_at_funding(
    evidence_pages,
    funding_timestamp_ms,
    *,
    expected_account_key=None,
    expected_symbol=None,
):
    """重建资金费结算时点的Paper净持仓；任何不确定性均拒绝推断。

    Paper成交时间为Unix秒，不能伪装成交易所毫秒成交时间。同一秒内
    若存在资金费结算边界成交，因时间精度不足而要求对账。
    """
    if (
        isinstance(funding_timestamp_ms, bool)
        or not isinstance(funding_timestamp_ms, int)
        or funding_timestamp_ms <= 0
    ):
        raise ValueError("funding_timestamp_ms必须是正整数毫秒时间戳")

    items = _validate_pages(evidence_pages)
    settlement_seconds = funding_timestamp_ms / 1000.0
    settlement_second_bucket = funding_timestamp_ms // 1000
    seen_ids = set()
    account_key = expected_account_key
    symbol = expected_symbol
    signed_quantity = 0.0
    included_count = 0
    excluded_after_count = 0

    for item in items:
        event_id = item.get("event_id")
        if event_id in seen_ids:
            raise ValueError("成交事件ID重复，要求对账")
        seen_ids.add(event_id)

        if item.get("fill_time_basis") != PAPER_FILL_TIME_BASIS:
            raise ValueError("成交时间来源未分类或不受支持，要求对账")

        row_account = item.get("account_key")
        row_symbol = item.get("symbol")
        if not isinstance(row_account, str) or not row_account.strip():
            raise ValueError("成交证据账户归属缺失，要求对账")
        if not isinstance(row_symbol, str) or not row_symbol.strip():
            raise ValueError("成交证据交易对缺失，要求对账")
        if account_key is None:
            account_key = row_account
        if symbol is None:
            symbol = row_symbol
        if row_account != account_key or row_symbol != symbol:
            raise ValueError("成交证据跨账户或交易对混杂，要求对账")

        timestamp = _finite_number(item.get("fill_timestamp"), "fill_timestamp")
        if timestamp < 0:
            raise ValueError("成交时间戳不能为负数，要求对账")
        if math.floor(timestamp) == settlement_second_bucket:
            raise ValueError("成交与资金费结算处于同一秒，时间精度不足，要求对账")

        quantity = _finite_number(item.get("fill_quantity"), "fill_quantity")
        if quantity <= 0:
            raise ValueError("成交数量必须大于零，要求对账")
        side = item.get("side")
        intent_type = item.get("intent_type")
        if side not in ("BUY", "SELL") or intent_type not in ("OPEN", "CLOSE"):
            raise ValueError("成交方向或intent类型无效，要求对账")

        if timestamp >= settlement_seconds:
            excluded_after_count += 1
            continue

        delta = quantity if side == "BUY" else -quantity
        epsilon = max(1e-12, quantity * 1e-9)
        if intent_type == "OPEN":
            if signed_quantity and signed_quantity * delta < 0:
                raise ValueError("OPEN成交与现有持仓方向冲突，拒绝反向翻仓，要求对账")
        else:
            if not signed_quantity or signed_quantity * delta >= 0:
                raise ValueError("CLOSE成交没有对应的反向持仓，要求对账")
            if quantity > abs(signed_quantity) + epsilon:
                raise ValueError("CLOSE成交超过可平数量，拒绝反向翻仓，要求对账")

        signed_quantity += delta
        if abs(signed_quantity) <= epsilon:
            signed_quantity = 0.0
        included_count += 1

    return {
        "account_key": account_key,
        "symbol": symbol,
        "funding_timestamp_ms": funding_timestamp_ms,
        "signed_position_quantity": signed_quantity,
        "included_fill_count": included_count,
        "excluded_after_settlement_count": excluded_after_count,
        "time_basis": PAPER_FILL_TIME_BASIS,
        "is_paper_simulation": True,
    }
