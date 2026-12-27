import json
import unittest
from unittest.mock import patch

from scripts.vps_admin_dispatcher import _limit_output, dispatch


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

    def test_exact_service_status_operation(self):
        with patch("scripts.vps_admin_dispatcher.service_status", return_value='{"ok": true}'):
            operation, _ = dispatch("service-status")
        self.assertEqual(operation, "service-status")

    def test_rejects_shell_and_unknown_commands(self):
        for command in (
            "true",
            "health-summary; id",
            "health-summary --help",
            "sudo id",
            "",
            "journal-tail:binance-paper-api.service",
            "service-status && id",
        ):
            with self.subTest(command=command), self.assertRaises(ValueError):
                dispatch(command)

    def test_truncates_large_output(self):
        result = _limit_output("x" * 9000)
        self.assertLessEqual(len(result), 8020)
        self.assertIn("[OUTPUT TRUNCATED]", result)

    def test_keeps_small_output_unchanged(self):
        self.assertEqual(_limit_output("status=active"), "status=active")


if __name__ == "__main__":
    unittest.main()
