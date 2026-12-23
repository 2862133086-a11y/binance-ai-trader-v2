"""模拟交易记录模块。

使用 JSON 保存模拟交易历史。
采用临时文件和原子替换，降低写入中断造成的数据损坏风险。
"""

import json
import math
import os
import tempfile

from pathlib import Path
from datetime import datetime, timezone


def _reject_constant(value):
    """拒绝 JSON 中的 NaN、Infinity 和 -Infinity。"""

    raise ValueError(
        f"JSON 中包含非法数值：{value}"
    )


def _validate_json_values(value):
    """递归检查数据，拒绝非有限浮点数和不支持的类型。"""

    if isinstance(value, bool) or value is None:
        return

    if isinstance(value, int):
        return

    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("交易记录包含 NaN 或 Infinity")
        return

    if isinstance(value, str):
        return

    if isinstance(value, list):
        for item in value:
            _validate_json_values(item)
        return

    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("交易记录中的字典键必须是字符串")

            _validate_json_values(item)
        return

    raise ValueError(
        f"交易记录包含不支持的数据类型：{type(value).__name__}"
    )


class TradeLogger:

    def __init__(self, file_path="data/trade_history.json"):
        self.file_path = Path(file_path)

        self.file_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

    def load_history(self):
        """读取历史交易记录。"""

        if not self.file_path.exists():
            return []

        try:
            with self.file_path.open(
                "r",
                encoding="utf-8",
            ) as file:
                data = json.load(
                    file,
                    parse_constant=_reject_constant,
                )

        except json.JSONDecodeError as error:
            raise ValueError(
                f"交易记录文件损坏，无法读取：{error}"
            ) from error

        except UnicodeDecodeError as error:
            raise ValueError(
                f"交易记录文件编码错误：{error}"
            ) from error

        except OSError as error:
            raise OSError(
                f"读取交易记录失败：{error}"
            ) from error

        if not isinstance(data, list):
            raise ValueError(
                "交易记录文件格式错误，必须是列表"
            )

        if not all(isinstance(item, dict) for item in data):
            raise ValueError(
                "历史交易记录中存在无效数据"
            )

        for item in data:
            _validate_json_values(item)

        return data

    def save_trade(self, trade):
        """保存一笔交易记录。"""

        if not isinstance(trade, dict):
            raise ValueError("交易记录必须是字典")

        _validate_json_values(trade)

        record = {
            **trade,
            "recorded_at": datetime.now(
                timezone.utc
            ).isoformat(),
        }

        history = self.load_history()
        history.append(record)

        try:
            content = json.dumps(
                history,
                ensure_ascii=False,
                indent=4,
                allow_nan=False,
            )

        except (TypeError, ValueError) as error:
            raise ValueError(
                f"交易记录包含无法保存的数据：{error}"
            ) from error

        temp_path = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.file_path.parent,
                prefix=self.file_path.name + ".",
                suffix=".tmp",
                delete=False,
            ) as file:

                temp_path = Path(file.name)

                file.write(content)
                file.flush()
                os.fsync(file.fileno())

            os.replace(
                temp_path,
                self.file_path,
            )

        except OSError as error:
            raise OSError(
                f"保存交易记录失败：{error}"
            ) from error

        finally:
            if temp_path is not None and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass

        return record
