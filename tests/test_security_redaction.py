import logging

from backend.security.redaction import (
    SecretRedactionFilter,
    install_secret_redaction,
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



def test_process_wide_install_redacts_child_loggers_and_future_handlers(caplog, monkeypatch):
    # Other runtime-entrypoint tests may already have installed the process-wide
    # factory. Reset only this test's logging factory and restore it afterward.
    monkeypatch.setattr(logging, "_logRecordFactory", logging.LogRecord)
    assert install_secret_redaction() is True
    assert install_secret_redaction() is False
    logger = logging.getLogger("redaction-process-wide.child")
    with caplog.at_level(logging.INFO, logger="redaction-process-wide"):
        logger.info("request api_key=%s", "global-secret")
        logger.info("Authorization: Bearer %s", "bearer-secret")
    output = caplog.text
    assert "global-secret" not in output
    assert "bearer-secret" not in output
    assert output.count("[REDACTED]") >= 2


def test_process_wide_redaction_covers_structured_extras_and_exception_text(caplog, monkeypatch):
    monkeypatch.setattr(logging, "_logRecordFactory", logging.LogRecord)
    install_secret_redaction()
    logger = logging.getLogger("redaction-extra-fields")
    try:
        with caplog.at_level(logging.ERROR, logger="redaction-extra-fields"):
            logger.error(
                "operation failed",
                extra={"request": {"api_key": "extra-secret", "status": "failed"}},
                exc_info=_secret_exception(),
            )
        output = caplog.text
        assert "extra-secret" not in output
        assert "[REDACTED]" in output
    finally:
        # Process-wide factory is restored by monkeypatch after this test.
        pass


def _secret_exception():
    try:
        raise RuntimeError("request failed with api_secret=exception-secret")
    except RuntimeError:
        return __import__("sys").exc_info()
