
"""K线完整性检查模块。"""

import math
from collections import Counter

from .data_validator import validate_kline


# 支持的固定时间周期，单位：毫秒
INTERVAL_MS = {
    "1m": 60_000,
    "3m": 180_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
    "3d": 259_200_000,
    "1w": 604_800_000,
}


class KlineIntegrityChecker:
    """检查K线数据的完整性和时间连续性。"""

    def __init__(self, interval="5m"):
        if (
            not isinstance(interval, str)
            or interval not in INTERVAL_MS
        ):
            raise ValueError("不支持的K线周期")

        self.interval = interval
        self.interval_ms = INTERVAL_MS[interval]

    def check(self, klines):
        """
        检查K线数据。

        返回：
        status：success 或 error
        valid：是否完整
        count：有效K线数量
        errors：发现的问题
        missing_timestamps：缺失的开盘时间
        """

        if not isinstance(klines, (list, tuple)):
            raise ValueError("klines必须是列表或元组")

        errors = []
        valid_items = []

        if not klines:
            return {
                "status": "success",
                "valid": False,
                "count": 0,
                "errors": ["K线数据为空"],
                "missing_timestamps": [],
            }

        # 第一阶段：检查每根K线
        for index, kline in enumerate(klines):
            if not isinstance(kline, dict):
                errors.append(
                    f"第{index}根K线不是有效字典"
                )
                continue

            if not validate_kline(kline):
                errors.append(
                    f"第{index}根K线的OHLCV数据无效"
                )
                continue

            timestamp = kline.get("open_time")

            if (
                isinstance(timestamp, bool)
                or not isinstance(timestamp, int)
                or timestamp < 0
            ):
                errors.append(
                    f"第{index}根K线的open_time无效"
                )
                continue

            valid_items.append((index, timestamp))

        timestamps = [
            timestamp
            for _, timestamp in valid_items
        ]

        # 第二阶段：检查重复时间戳
        counts = Counter(timestamps)

        duplicates = sorted(
            timestamp
            for timestamp, count in counts.items()
            if count > 1
        )

        for timestamp in duplicates:
            errors.append(
                f"发现重复开盘时间：{timestamp}"
            )

        # 第三阶段：检查原始输入顺序是否倒退
        for position in range(1, len(valid_items)):
            previous_index, previous_time = valid_items[
                position - 1
            ]

            current_index, current_time = valid_items[
                position
            ]

            if current_time < previous_time:
                errors.append(
                    f"第{current_index}根K线时间戳倒退"
                )

        # 第四阶段：检查缺失周期
        unique_timestamps = sorted(set(timestamps))

        missing_timestamps = []

        for position in range(1, len(unique_timestamps)):
            previous_time = unique_timestamps[
                position - 1
            ]

            current_time = unique_timestamps[
                position
            ]

            difference = current_time - previous_time

            if difference > self.interval_ms:
                missing_count = (
                    difference // self.interval_ms
                ) - 1

                for offset in range(1, missing_count + 1):
                    missing_timestamps.append(
                        previous_time
                        + offset * self.interval_ms
                    )

            elif difference % self.interval_ms != 0:
                errors.append(
                    f"发现不符合周期的时间间隔："
                    f"{previous_time} -> {current_time}"
                )

        # 发现缺失周期也视为完整性问题
        if missing_timestamps:
            errors.append(
                f"发现{len(missing_timestamps)}个缺失K线周期"
            )

        return {
            "status": "success",
            "valid": len(errors) == 0,
            "count": len(valid_items),
            "errors": errors,
            "missing_timestamps": missing_timestamps,
            "duplicate_timestamps": duplicates,
        }


if __name__ == "__main__":
    checker = KlineIntegrityChecker("5m")

    sample = [
        {
            "open_time": 1735689600000,
            "open": 100,
            "high": 105,
            "low": 99,
            "close": 103,
            "volume": 1000,
        },
        {
            "open_time": 1735689900000,
            "open": 103,
            "high": 106,
            "low": 102,
            "close": 105,
            "volume": 1200,
        },
    ]

    print(checker.check(sample))
