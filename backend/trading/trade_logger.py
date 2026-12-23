
"""模拟交易记录模块。

使用 JSON 保存模拟交易历史。
采用临时文件和原子替换，降低写入中断造成的数据损坏风险。
"""

import json
import os
import tempfile

from pathlib import Path
from datetime import datetime, timezone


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
                data = json.load(file)

        except json.JSONDecodeError as error:
            raise ValueError(
                f"交易记录文件损坏，无法读取：{error}"
            ) from error

        except OSError as error:
            raise OSError(
                f"读取交易记录失败：{error}"
            ) from error

        if not isinstance(data, list):
            raise ValueError("交易记录文件格式错误，必须是列表")

        if not all(isinstance(item, dict) for item in data):
            raise ValueError("历史交易记录中存在无效数据")

        return data

    def save_trade(self, trade):
        """保存一笔交易记录。"""

        if not isinstance(trade, dict):
            raise ValueError("交易记录必须是字典")

        record = {
            **trade,
            "recorded_at": datetime.now(
                timezone.utc
            ).isoformat(),
        }

        history = self.load_history()
        history.append(record)

        # 禁止保存 NaN 和 Infinity 等非标准 JSON 数值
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
            # 临时文件与目标文件放在同一目录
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

            # 原子替换，避免直接覆盖旧文件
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
