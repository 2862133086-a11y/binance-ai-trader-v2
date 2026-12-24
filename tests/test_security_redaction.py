import logging

from backend.security.redaction import (
    SecretRedactionFilter,
    redact_sensitive_data,
)


def test_redact_sensitive_mapping_keys_recursively():
    payload = {
        "api_key": "key-value",
        "nested": {
            "apiSecret": "secret-value",
            "authorization": "Bearer abc",
            "safe": "visible",
        },
        "items": [{"listenKey": "listen-value"}],
    }
    result = redact_sensitive_data(payload)
    assert result["api_key"] == "[REDACTED]"
    assert result["nested"]["apiSecret"] == "[REDACTED]"
    assert result["nested"]["authorization"] == "[REDACTED]"
    assert result["nested"]["safe"] == "visible"
    assert result["items"][0]["listenKey"] == "[REDACTED]"


def test_redact_secret_assignments_json_and_bearer_text():
    message = (
        'api_key=plain-key, "api_secret": "json-secret", '
        "Authorization: Bearer bearer-secret, signature=signed-value"
    )
    result = redact_sensitive_data(message)
    for secret in ("plain-key", "json-secret", "bearer-secret", "signed-value"):
        assert secret not in result
    assert result.count("[REDACTED]") >= 4


def test_logging_filter_redacts_message_and_format_arguments(caplog):
    logger = logging.getLogger("redaction-test")
    logger.addFilter(SecretRedactionFilter())
    try:
        with caplog.at_level(logging.INFO, logger="redaction-test"):
            logger.info(
                "request api_key=%s",
                "argument-secret",
            )
            logger.info({"api_secret": "mapping-secret", "status": "ok"})
        output = caplog.text
        assert "argument-secret" not in output
        assert "mapping-secret" not in output
        assert "[REDACTED]" in output
    finally:
        logger.filters.clear()
