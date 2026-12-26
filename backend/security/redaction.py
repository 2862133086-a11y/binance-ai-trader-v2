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
    "token", "accesstoken", "refreshtoken", "idtoken", "clientsecret", "sessionid",
    "accesskey", "secretkey", "passphrase", "jwt", "listenkey",
    "xmbxapikey", "xapikey", "password", "privatekey", "cookie", "setcookie",
}
_KEY_VALUE_PATTERN = re.compile(
    r"""(?ix)
    (["']?(?:api[_-]?key|api[_-]?secret|secret|token|signature|authorization|
        access[_-]?token|refresh[_-]?token|id[_-]?token|client[_-]?secret|
        session[_-]?id|access[_-]?key|secret[_-]?key|passphrase|jwt|
        listen[_-]?key|x-mbx-apikey|x-api-key|password|private[_-]?key|
        cookie|set-cookie)["']\s*:\s*["']?
      |
      (?:api[_-]?key|api[_-]?secret|secret|token|signature|authorization|
        access[_-]?token|refresh[_-]?token|id[_-]?token|client[_-]?secret|
        session[_-]?id|access[_-]?key|secret[_-]?key|passphrase|jwt|
        listen[_-]?key|x-mbx-apikey|x-api-key|password|private[_-]?key|
        cookie|set-cookie)\s*[:=]\s*["']?
    )
    ((?:Bearer\s+)?[^&\s,;}\]"']+)
    """
)
_BEARER_PATTERN = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]+")
_QUERY_PARAMETER_PATTERN = re.compile(
    r"(?i)([?&](?:api[_-]?key|api[_-]?secret|secret|token|signature|authorization|"
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|client[_-]?secret|"
    r"session[_-]?id|access[_-]?key|secret[_-]?key|passphrase|jwt|"
    r"listen[_-]?key|x-mbx-apikey|x-api-key|password|private[_-]?key|"
    r"cookie|set-cookie)=)[^&#\\s]+"
)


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
        def redact_key_value(match):
            secret = match.group(2)
            bearer_prefix = "Bearer " if secret.lower().startswith("bearer ") else ""
            return match.group(1) + bearer_prefix + "[REDACTED]"

        text = _KEY_VALUE_PATTERN.sub(redact_key_value, value)
        text = _QUERY_PARAMETER_PATTERN.sub(r"\1[REDACTED]", text)
        return _BEARER_PATTERN.sub(r"\1[REDACTED]", text)
    return value


_STANDARD_RECORD_FIELDS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__
)


def _redact_log_record(record):
    """Redact log content without breaking Uvicorn's structured access logs."""
    if (
        record.name == "uvicorn.access"
        and isinstance(record.args, tuple)
        and len(record.args) == 5
    ):
        # Uvicorn's AccessFormatter requires these five positional values.
        # Redact each value in place rather than rendering and clearing args.
        record.msg = redact_sensitive_data(record.msg)
        record.args = redact_sensitive_data(record.args)
    else:
        try:
            record.msg = redact_sensitive_data(record.getMessage())
            record.args = ()
        except (TypeError, ValueError, KeyError):
            record.msg = redact_sensitive_data(record.msg)
            if record.args:
                record.args = redact_sensitive_data(record.args)
    if record.exc_info:
        try:
            record.exc_text = redact_sensitive_data(
                logging.Formatter().formatException(record.exc_info)
            )
        except (TypeError, ValueError, KeyError):
            record.exc_text = "[REDACTED_EXCEPTION]"
    elif record.exc_text:
        record.exc_text = redact_sensitive_data(record.exc_text)
    if record.stack_info:
        record.stack_info = redact_sensitive_data(record.stack_info)
    for key, value in tuple(record.__dict__.items()):
        if key not in _STANDARD_RECORD_FIELDS and key not in {
            "msg", "args", "exc_info", "exc_text", "stack_info",
        }:
            record.__dict__[key] = redact_sensitive_data(value)
    return record


class SecretRedactionFilter(logging.Filter):
    """对 LogRecord 的消息和参数执行脱敏，保留原始记录结构。"""

    def filter(self, record):
        _redact_log_record(record)
        return True




def install_secret_redaction():
    """幂等安装进程级日志脱敏，覆盖已有和未来创建的 Handler。"""
    current_factory = logging.getLogRecordFactory()
    if getattr(current_factory, "_secret_redaction_installed", False):
        return False

    def redacting_factory(*args, **kwargs):
        record = current_factory(*args, **kwargs)
        return _redact_log_record(record)


    redacting_factory._secret_redaction_installed = True
    logging.setLogRecordFactory(redacting_factory)
    return True
