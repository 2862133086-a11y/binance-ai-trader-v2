import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import stat
from pathlib import Path

from scripts.vps_admin_dispatcher import _limit_output, dispatch, path_metadata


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

    def test_exact_path_metadata_operation(self):
        with patch("scripts.vps_admin_dispatcher.path_metadata", return_value='{"ok": true}'):
            operation, output = dispatch("path-metadata")
        self.assertEqual(operation, "path-metadata")
        self.assertEqual(json.loads(output), {"ok": True})

    def test_exact_caddy_info_operation(self):
        payload = json.dumps({"operation": "caddy-info", "version": "v2.8.4"})
        with patch("scripts.vps_admin_dispatcher.caddy_info", return_value=payload):
            operation, output = dispatch("caddy-info")
        self.assertEqual(operation, "caddy-info")
        self.assertEqual(json.loads(output)["version"], "v2.8.4")

    def test_caddy_info_uses_only_fixed_read_commands(self):
        from scripts.vps_admin_dispatcher import caddy_info
        with patch("scripts.vps_admin_dispatcher._run", side_effect=[
            "v2.8.4\n",
            "Id=caddy.service\nActiveState=active\nUser=caddy\nGroup=caddy\n",
        ]) as run:
            result = json.loads(caddy_info())
        self.assertEqual(result["version"], "v2.8.4")
        self.assertIn("User=caddy", result["systemd"])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args_list[0].args[0], ("/usr/bin/caddy", "version"))

    def test_exact_backend_info_operation(self):
        payload = json.dumps({"operation": "backend-info", "systemd": "ActiveState=active"})
        with patch("scripts.vps_admin_dispatcher.backend_info", return_value=payload):
            operation, output = dispatch("backend-info")
        self.assertEqual(operation, "backend-info")
        self.assertEqual(json.loads(output)["operation"], "backend-info")

    def test_backend_info_reads_only_fixed_unit_metadata_and_path_metadata(self):
        from scripts.vps_admin_dispatcher import backend_info
        unit = "Id=binance-paper-api.service\nActiveState=active\n"
        paths = json.dumps({"paths": []})
        with patch("scripts.vps_admin_dispatcher._run", return_value=unit) as run, patch(
            "scripts.vps_admin_dispatcher.path_metadata", return_value=paths
        ):
            result = json.loads(backend_info())
        self.assertEqual(result["systemd"], unit.strip())
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][-1], "binance-paper-api.service")
        self.assertIn("never read", result["note"])


    def test_exact_backend_runtime_security_operation(self):
        payload = json.dumps({"operation": "backend-runtime-security", "loopback_only": True})
        with patch("scripts.vps_admin_dispatcher.backend_runtime_security", return_value=payload):
            operation, output = dispatch("backend-runtime-security")
        self.assertEqual(operation, "backend-runtime-security")
        self.assertTrue(json.loads(output)["loopback_only"])

    def test_backend_runtime_security_uses_fixed_probe_and_reports_status_only(self):
        from scripts.vps_admin_dispatcher import backend_runtime_security
        class FakeResponse:
            def __init__(self, status):
                self.status = status
            def read(self, amount=0):
                return b""
        class FakeConnection:
            statuses = [200, 415, 403]
            requests = []
            def __init__(self, host, port, timeout):
                self.requests.append((host, port, timeout))
            def request(self, method, path, body=None, headers=None):
                self.requests.append((method, path, body, headers))
            def getresponse(self):
                return FakeResponse(self.statuses.pop(0))
            def close(self):
                pass
        with patch("scripts.vps_admin_dispatcher._run", return_value="LISTEN 0 128 127.0.0.1:8000 0.0.0.0:*\n"), patch(
            "scripts.vps_admin_dispatcher.http.client.HTTPConnection", FakeConnection
        ):
            result = json.loads(backend_runtime_security())
        self.assertTrue(result["loopback_only"])
        self.assertEqual(result["healthz_status"], 200)
        self.assertEqual(result["csrf_valid_origin_wrong_content_type_status"], 415)
        self.assertEqual(result["csrf_invalid_origin_status"], 403)
        self.assertEqual(len(FakeConnection.requests), 6)
        self.assertNotIn("body", result)

    def test_backend_runtime_security_flags_wildcard_listener(self):
        from scripts.vps_admin_dispatcher import backend_runtime_security
        class FakeResponse:
            status = 404
            def read(self, amount=0):
                return b""
        class FakeConnection:
            def __init__(self, *args, **kwargs):
                pass
            def request(self, *args, **kwargs):
                pass
            def getresponse(self):
                return FakeResponse()
            def close(self):
                pass
        with patch("scripts.vps_admin_dispatcher._run", return_value="LISTEN 0 128 0.0.0.0:8000 0.0.0.0:*\n"), patch(
            "scripts.vps_admin_dispatcher.http.client.HTTPConnection", FakeConnection
        ):
            result = json.loads(backend_runtime_security())
        self.assertFalse(result["loopback_only"])

    def test_path_metadata_uses_lstat_and_reports_only_metadata(self):
        fake = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0, st_gid=0)
        with patch("scripts.vps_admin_dispatcher.os.lstat", return_value=fake) as lstat:
            result = json.loads(path_metadata())
        self.assertEqual(len(result["paths"]), 20)
        self.assertEqual(result["paths"][0]["kind"], "directory")
        self.assertEqual(result["paths"][0]["mode"], "0755")
        self.assertEqual(lstat.call_count, 20)
        self.assertNotIn("content", result["paths"][0])

    def test_path_metadata_reports_missing_paths(self):
        with patch("scripts.vps_admin_dispatcher.os.lstat", side_effect=FileNotFoundError):
            result = json.loads(path_metadata())
        self.assertTrue(all(item["exists"] is False for item in result["paths"]))

    def test_rejects_shell_and_unknown_commands(self):
        for command in (
            "true",
            "health-summary; id",
            "health-summary --help",
            "sudo id",
            "",
            "journal-tail:binance-paper-api.service",
            "service-status && id",
            "path-metadata; id",
            "path-metadata /etc/passwd",
            "caddy-info; id",
            "caddy-info --help",
            "backend-info; id",
            "backend-info --help",
            "backend-runtime-security; id",
            "backend-runtime-security --help",
        ):
            with self.subTest(command=command), self.assertRaises(ValueError):
                dispatch(command)

    def test_truncates_large_output(self):
        result = _limit_output("x" * 9000)
        self.assertLessEqual(len(result), 8020)
        self.assertIn("[OUTPUT TRUNCATED]", result)

    def test_keeps_small_output_unchanged(self):
        self.assertEqual(_limit_output("status=active"), "status=active")

    def test_static_deploy_workflow_locks_are_job_scoped(self):
        workflows = {
            ".github/workflows/vps-console-deploy.yml": "deploy-console",
            ".github/workflows/vps-console-test-deploy.yml": "deploy-console-test",
            ".github/workflows/vps-research-console-deploy.yml": "deploy-research-console",
        }
        for filename, job_name in workflows.items():
            content = Path(filename).read_text(encoding="utf-8")
            self.assertNotIn("\nconcurrency:\n", content)
            command, noop_group = {
                "deploy-console": ("/deploy-console", "vps-binance-console-noop-console"),
                "deploy-console-test": ("/deploy-console-test", "vps-binance-console-noop-console-test"),
                "deploy-research-console": ("/deploy-research-console", "vps-binance-console-noop-research"),
            }[job_name]
            expected = (
                f"  {job_name}:\n"
                "    concurrency:\n"
                f"      group: ${{{{ github.event.comment.body == '{command}' && 'vps-binance-console-deploy' || '{noop_group}' }}}}\n"
                "      cancel-in-progress: false"
            )
            self.assertIn(expected, content)


if __name__ == "__main__":
    unittest.main()
