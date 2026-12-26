import logging

from uvicorn.logging import AccessFormatter

from backend.security.redaction import install_secret_redaction


def test_uvicorn_access_formatter_keeps_five_arguments_and_redacts_query_token():
    original_factory = logging.getLogRecordFactory()
    try:
        install_secret_redaction()
        logger = logging.getLogger("uvicorn.access")
        record = logger.makeRecord(
            "uvicorn.access",
            logging.INFO,
            __file__,
            1,
            '%s - "%s %s HTTP/%s" %d',
            ("127.0.0.1:12345", "GET", "/healthz?token=topsecret", "1.1", 200),
            None,
        )

        assert isinstance(record.args, tuple)
        assert len(record.args) == 5
        rendered = AccessFormatter("%(message)s").format(record)
        assert "200" in rendered
        assert "topsecret" not in rendered
        assert "[REDACTED]" in rendered
    finally:
        logging.setLogRecordFactory(original_factory)


def test_regular_log_messages_are_rendered_then_redacted():
    original_factory = logging.getLogRecordFactory()
    try:
        install_secret_redaction()
        logger = logging.getLogger("test.redaction")
        record = logger.makeRecord(
            "test.redaction",
            logging.INFO,
            __file__,
            1,
            "request failed api_key=%s",
            ("topsecret",),
            None,
        )

        assert record.args == ()
        assert "topsecret" not in record.getMessage()
        assert "[REDACTED]" in record.getMessage()
    finally:
        logging.setLogRecordFactory(original_factory)
