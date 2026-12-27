import json
import unittest
from unittest.mock import patch

from scripts.vps_admin_dispatcher import _redact, dispatch, journal_tail


class DispatcherTests(unittest.TestCase):
    def test_exact_health_operation(self):
        with patch("scripts.vps_admin_dispatcher.health_summary", return_value='{"ok": true}'):
            operation, output = dispatch("health-summary")
        self.assertEqual(operation, "health-summary")
        self.assertEqual(json.loads(output), {"ok": True})

    def test_exact_disk_operation(self):
        with patch("scripts.vps_admin_dispatcher.disk_check", return_value='{"ok": true}'):
            operation, _ = dispatch("disk-check")
        self.assertEqual(operation, "disk-check")

    def test_rejects_shell_and_unknown_commands(self):
        for command in ("true", "health-summary; id", "health-summary --help", "sudo id", "", "journal-tail:"):
            with self.subTest(command=command), self.assertRaises(ValueError):
                dispatch(command)

    def test_journal_service_allowlist(self):
        with patch("scripts.vps_admin_dispatcher._run", return_value="safe log"):
            self.assertIn("safe log", journal_tail("binance-paper-api.service"))
        with self.assertRaises(ValueError):
            journal_tail("ssh.service")

    def test_journal_argument_cannot_inject_extra_tokens(self):
        with self.assertRaises(ValueError):
            dispatch("journal-tail:binance-paper-api.service --no-pager")

    def test_redacts_common_secret_formats(self):
        value = "Bearer abc.def api_key=xyz token:secret authorization: Basic abc"
        redacted = _redact(value)
        self.assertNotIn("abc.def", redacted)
        self.assertNotIn("xyz", redacted)
        self.assertNotIn("secret", redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_truncates_large_output(self):
        result = _redact("x" * 9000)
        self.assertLessEqual(len(result), 8020)
        self.assertIn("[OUTPUT TRUNCATED]", result)


if __name__ == "__main__":
    unittest.main()
