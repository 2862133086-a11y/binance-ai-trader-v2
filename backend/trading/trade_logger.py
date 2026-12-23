"""模拟交易记录模块。"""

import json
from pathlib import Path
from datetime import datetime, timezone


class TradeLogger:
    def __init__(self, file_path="data/trade_history.json"):
        self.file_path = Path(file_path)
        self.file_path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

    def save_trade(self, trade):
        """保存一笔交易记录。"""

        if not isinstance(trade, dict):
            raise ValueError("交易记录必须是字典")

        history = self.load_history()

        record = {
            **trade,
            "recorded_at": datetime.now(
                timezone.utc
            ).isoformat()
        }

        history.append(record)

        with self.file_path.open(
            "w",
            encoding="utf-8"
        ) as file:
            json.dump(
                history,
                file,
                ensure_ascii=False,
                indent=4
            )

        return record

    def load_history(self):
        """读取历史交易记录。"""

        if not self.file_path.exists():
            return []

        try:
            with self.file_path.open(
                "r",
                encoding="utf-8"
            ) as file:
                data = json.load(file)

            return data if isinstance(data, list) else []

        except (json.JSONDecodeError, OSError):
            return []
