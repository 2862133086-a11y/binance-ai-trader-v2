"""结构化日志敏感字段脱敏工具。

此模块不负责加载凭证。应用可在进程启动时调用
install_secret_redaction()，在 LogRecord 创建阶段统一脱敏；
SecretRedactionFilter 仍可用于需要局部过滤的独立 Handler。
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping


_SENSITIVE_KEYS = {
    "apikey", "apisecret", "secret", "signature", "authorization",
    "token", "accesstoken", "refreshtoken", "listenkey",
    "xmbxapikey", "password", "privatekey", "cookie", "setcookie",
}
_KEY_VALUE_PATTERN = re.compile(
    r"""(?ix)
    (["']?(?:api[_-]?key|api[_-]?secret|secret|signature|authorization|
        access[_-]?token|refresh[_-]?token|listen[_-]?key|x-mbx-apikey|
        password|private[_-]?key|cookie|set-cookie)["']\s*:\s*["']?
      |
      (?:api[_-]?key|api[_-]?secret|secret|signature|authorization|
        access[_-]?token|refresh[_-]?token|listen[_-]?key|x-mbx-apikey|
        password|private[_-]?key|cookie|set-cookie)\s*[:=]\s*["']?
    )
    ([^&\s,;}\]"']+)
    """
)
_BEARER_PATTERN = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]+")


def _normalized_key(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def redact_sensitive_data(value):
    """递归脱敏映射、列表和元组中的敏感字段。"""
    if isinstance(value, Mapping):
        return {
            key: ("[REDACTED]" if _normalized_key(key) in _SENSITIVE_KEYS
                  else redact_sensitive_data(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_sensitive_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive_data(item) for item in value)
    if isinstance(value, str):
        text = _BEARER_PATTERN.sub(r"\1[REDACTED]", value)
        return _KEY_VALUE_PATTERN.sub(lambda match: match.group(1) + "[REDACTED]", text)
    return value


class SecretRedactionFilter(logging.Filter):
    """对 LogRecord 的消息和参数执行脱敏，保留原始记录结构。"""

    def filter(self, record):
        try:
            # Format first so values passed through %s are associated with the
            # sensitive key in the final message, then remove consumed args.
            rendered = record.getMessage()
            record.msg = redact_sensitive_data(rendered)
            record.args = ()
        except (TypeError, ValueError, KeyError):
            record.msg = redact_sensitive_data(record.msg)
            if record.args:
                record.args = redact_sensitive_data(record.args)
        return True



def install_secret_redaction():
    """幂等安装进程级日志脱敏，覆盖已有和未来创建的 Handler。"""
    current_factory = logging.getLogRecordFactory()
    if getattr(current_factory, "_secret_redaction_installed", False):
        return False

    def redacting_factory(*args, **kwargs):
        record = current_factory(*args, **kwargs)
        try:
            rendered = record.getMessage()
            record.msg = redact_sensitive_data(rendered)
            record.args = ()
        except (TypeError, ValueError, KeyError):
            record.msg = redact_sensitive_data(record.msg)
            if record.args:
                record.args = redact_sensitive_data(record.args)
        return record

    redacting_factory._secret_redaction_installed = True
    logging.setLogRecordFactory(redacting_factory)
    return True
