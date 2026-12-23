
"""K线完整性检查模块。"""

import time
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

    def check(self, klines, current_time=None):
        """检查K线数据的完整性。"""

        if not isinstance(klines, (list, tuple)):
            raise ValueError("klines必须是列表或元组")

        if current_time is None:
            current_time = int(time.time() * 1000)

        if (
            isinstance(current_time, bool)
            or not isinstance(current_time, int)
            or current_time < 0
        ):
            raise ValueError("current_time必须是非负毫秒整数")

        errors = []
        valid_items = []

        if not klines:
            return {
                "status": "success",
                "valid": False,
                "count": 0,
                "errors": ["K线数据为空"],
                "missing_timestamps": [],
                "duplicate_timestamps": [],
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

            open_time = kline.get("open_time")
            close_time = kline.get("close_time")

            if (
                isinstance(open_time, bool)
                or not isinstance(open_time, int)
                or open_time < 0
            ):
                errors.append(
                    f"第{index}根K线的open_time无效"
                )
                continue

            if (
                isinstance(close_time, bool)
                or not isinstance(close_time, int)
                or close_time < 0
            ):
                errors.append(
                    f"第{index}根K线的close_time无效"
                )
                continue

            # 检查收盘时间是否晚于开盘时间
            if close_time < open_time:
                errors.append(
                    f"第{index}根K线的close_time早于open_time"
                )
                continue

            # 检查K线时间跨度
            expected_duration = self.interval_ms - 1

            if close_time - open_time != expected_duration:
                errors.append(
                    f"第{index}根K线的时间跨度与周期不匹配"
                )
                continue

            # 检查未来时间
            if open_time > current_time:
                errors.append(
                    f"第{index}根K线的open_time位于未来"
                )
                continue

            if close_time > current_time:
                errors.append(
                    f"第{index}根K线尚未收盘"
                )
                continue

            valid_items.append((index, open_time))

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
            _, previous_time = valid_items[position - 1]
            current_index, current_time_value = valid_items[position]

            if current_time_value < previous_time:
                errors.append(
                    f"第{current_index}根K线时间戳倒退"
                )

        # 第四阶段：检查缺失周期和不规则间隔
        unique_timestamps = sorted(set(timestamps))

        missing_timestamps = []

        for position in range(1, len(unique_timestamps)):
            previous_time = unique_timestamps[position - 1]
            current_time_value = unique_timestamps[position]

            difference = current_time_value - previous_time

            if difference % self.interval_ms != 0:
                errors.append(
                    f"发现不符合周期的时间间隔："
                    f"{previous_time} -> {current_time_value}"
                )

            if difference > self.interval_ms:
                missing_count = (
                    difference // self.interval_ms
                ) - 1

                for offset in range(1, missing_count + 1):
                    missing_timestamps.append(
                        previous_time
                        + offset * self.interval_ms
                    )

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

    now = int(time.time() * 1000)
    interval = 300_000

    open_time = (now // interval - 2) * interval

    sample = [
        {
            "open_time": open_time,
            "close_time": open_time + interval - 1,
            "open": 100,
            "high": 105,
            "low": 99,
            "close": 103,
            "volume": 1000,
        },
        {
            "open_time": open_time + interval,
            "close_time": open_time + 2 * interval - 1,
            "open": 103,
            "high": 106,
            "low": 102,
            "close": 105,
            "volume": 1200,
        },
    ]

    print(checker.check(sample))
