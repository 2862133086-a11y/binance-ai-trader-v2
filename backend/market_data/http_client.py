"""公开行情 HTTP 请求的统一有界重试策略。"""

import json
from email.utils import parsedate_to_datetime
import math
import time
from urllib.error import HTTPError, URLError


MAX_RETRIES = 2
MAX_RETRY_AFTER_SECONDS = 5.0
BACKOFF_BASE_SECONDS = 0.25


def request_json(url, *, timeout, opener, max_retries=MAX_RETRIES,
                 backoff_base_seconds=BACKOFF_BASE_SECONDS):
    """请求公开 JSON 接口；只重试可恢复错误，封禁及坏 JSON 不重试。"""
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or not 0 <= max_retries <= 5:
        raise ValueError("max_retries 必须是 0 到 5 之间的整数")
    if isinstance(backoff_base_seconds, bool) or not isinstance(backoff_base_seconds, (int, float)):
        raise ValueError("backoff_base_seconds 必须是 0 到 5 秒之间的有限数字")
    try:
        base = float(backoff_base_seconds)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("backoff_base_seconds 必须是 0 到 5 秒之间的有限数字") from error
    if not math.isfinite(base) or not 0 <= base <= MAX_RETRY_AFTER_SECONDS:
        raise ValueError("backoff_base_seconds 必须是 0 到 5 秒之间的有限数字")

    for attempt in range(max_retries + 1):
        try:
            with opener(url, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            retryable = error.code == 429 or 500 <= error.code <= 599
            if not retryable or attempt >= max_retries:
                raise
            retry_after = error.headers.get("Retry-After") if error.headers else None
            if error.code == 429 and retry_after is not None:
                try:
                    delay = float(retry_after)
                except (TypeError, ValueError, OverflowError):
                    try:
                        retry_at = parsedate_to_datetime(retry_after)
                        delay = max(0.0, retry_at.timestamp() - time.time())
                    except (TypeError, ValueError, OverflowError):
                        raise error
                if not math.isfinite(delay) or delay < 0 or delay > MAX_RETRY_AFTER_SECONDS:
                    raise
            else:
                delay = base * (2 ** attempt)
            if delay:
                time.sleep(delay)
        except (URLError, TimeoutError, OSError):
            if attempt >= max_retries:
                raise
            delay = base * (2 ** attempt)
            if delay:
                time.sleep(delay)

    raise RuntimeError("公开行情请求重试状态异常")
