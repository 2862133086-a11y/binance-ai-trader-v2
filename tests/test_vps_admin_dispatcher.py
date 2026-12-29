import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import stat
import tempfile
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
        self.assertEqual(len(result["paths"]), 35)
        self.assertEqual(result["paths"][0]["kind"], "directory")
        self.assertEqual(result["paths"][0]["mode"], "0755")
        self.assertEqual(lstat.call_count, 35)
        self.assertNotIn("content", result["paths"][0])

    def test_path_metadata_reports_missing_paths(self):
        with patch("scripts.vps_admin_dispatcher.os.lstat", side_effect=FileNotFoundError):
            result = json.loads(path_metadata())
        self.assertTrue(all(item["exists"] is False for item in result["paths"]))


    def test_exact_research_snapshot_diagnostics_operation(self):
        with patch("scripts.vps_admin_dispatcher.research_snapshot_diagnostics", return_value='{"status":"success"}'):
            operation, output = dispatch("research-snapshot-diagnostics")
        self.assertEqual(operation, "research-snapshot-diagnostics")
        self.assertEqual(json.loads(output)["status"], "success")

    def test_research_snapshot_diagnostics_returns_only_aggregate_allowlist(self):
        from scripts.vps_admin_dispatcher import research_snapshot_diagnostics
        sample = {
            "scanned_at": "2026-12-28T15:00:00+00:00",
            "published_at": "2026-12-28T15:00:01+00:00",
            "research_only": True,
            "trading_enabled": False,
            "results": [{"symbol": "PRIVATECOINUSDT"} for _ in range(20)],
            "diagnostics": {
                "source_result_count": 25, "v2_result_count": 23,
                "scored_count": 20, "ranking_eligible_count": 18,
                "status_counts": {"success": 20, "incomplete": 3, "stale_data": 0, "invalid_data": 0, "other": 0},
                "overall_grade_counts": {"S": 1, "A": 4, "B": 6, "C": 5, "D": 2},
                "data_quality_grade_counts": {"A": 12, "B": 5, "C": 4, "D": 2},
                "three_day_quote_volume_status_counts": {"success": 22, "incomplete": 1, "missing": 0},
                "raw_score_distribution": {
                    "count": 20, "mean": 42.5, "median": 41, "min": 12, "max": 78,
                    "buckets": {"0_19": 2, "20_39": 7, "40_59": 8, "60_79": 3, "80_100": 0},
                },
                "final_score_distribution": {
                    "count": 20, "mean": 40.5, "median": 39, "min": 10, "max": 76,
                    "buckets": {"0_19": 3, "20_39": 7, "40_59": 8, "60_79": 2, "80_100": 0},
                },
                "score_component_stats": {
                    "volume_anomaly": {
                        "weight": 14, "count": 20, "mean": 5.5, "mean_percent_of_weight": 39.29,
                        "min": 0, "max": 14, "zero_score_count": 4, "full_score_count": 2,
                    },
                    "untrusted_extra_field": {"secret": "must not pass"},
                },
                "direction_counts": {"up": 9, "down": 8, "neutral": 5, "unknown": 1, "extra": 99},
                "full_scan_alert_count": 6,
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps(sample), encoding="utf-8")
            with patch("scripts.vps_admin_dispatcher.RESEARCH_SNAPSHOT_PATH", str(path)):
                result = json.loads(research_snapshot_diagnostics())
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["diagnostics"]["source_result_count"], 25)
        self.assertEqual(result["diagnostics"]["v2_result_count"], 23)
        self.assertEqual(result["diagnostics"]["three_day_quote_volume_status_counts"]["success"], 22)
        self.assertEqual(result["diagnostics"]["raw_score_distribution"]["mean"], 42.5)
        self.assertEqual(result["diagnostics"]["final_score_distribution"]["buckets"]["0_19"], 3)
        self.assertEqual(result["diagnostics"]["score_component_stats"]["volume_anomaly"]["weight"], 14)
        self.assertEqual(result["diagnostics"]["score_component_stats"]["volume_anomaly"]["full_score_count"], 2)
        self.assertIsNone(result["diagnostics"]["score_component_stats"]["price_relative_strength"])
        self.assertEqual(result["diagnostics"]["direction_counts"], {"up": 9, "down": 8, "neutral": 5, "unknown": 1})
        self.assertEqual(result["diagnostics"]["full_scan_alert_count"], 6)
        self.assertNotIn("untrusted_extra_field", json.dumps(result))
        self.assertNotIn("extra", result["diagnostics"]["direction_counts"])
        self.assertEqual(result["displayed_result_count"], 20)
        self.assertTrue(all(value is True for value in result["consistency_checks"].values()))
        self.assertTrue(result["research_only"])
        self.assertFalse(result["trading_enabled"])
        self.assertNotIn("PRIVATECOINUSDT", json.dumps(result))
        self.assertNotIn("results", result)

    def test_research_snapshot_diagnostics_handles_missing_and_invalid_files(self):
        from scripts.vps_admin_dispatcher import research_snapshot_diagnostics
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.json"
            with patch("scripts.vps_admin_dispatcher.RESEARCH_SNAPSHOT_PATH", str(path)):
                missing = json.loads(research_snapshot_diagnostics())
            path.write_text("{not-json", encoding="utf-8")
            with patch("scripts.vps_admin_dispatcher.RESEARCH_SNAPSHOT_PATH", str(path)):
                invalid = json.loads(research_snapshot_diagnostics())
        self.assertEqual(missing["status"], "missing")
        self.assertEqual(invalid["status"], "invalid_json")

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
            "research-snapshot-diagnostics; id",
            "research-snapshot-diagnostics --help",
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
        }
        for filename, job_name in workflows.items():
            content = Path(filename).read_text(encoding="utf-8")
            self.assertNotIn("\nconcurrency:\n", content)
            command, noop_group = {
                "deploy-console": ("/deploy-console", "vps-binance-console-noop-console"),
                "deploy-console-test": ("/deploy-console-test", "vps-binance-console-noop-console-test"),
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


    def test_v3_deploy_diagnostics_are_fixed_metadata_and_unit_allowlists(self):
        from scripts.vps_admin_dispatcher import PATH_METADATA_TARGETS, SERVICES
        expected_paths = {
            "/etc/binance-v3-research.env",
            "/etc/binance-v3-research-deploy/release-ed25519.pub",
            "/etc/systemd/system/binance-v3-research.service",
            "/etc/systemd/system/binance-v3-research-install-worker.service",
            "/etc/systemd/system/binance-v3-research-install.path",
            "/opt/binance-v3-research/backend",
            "/var/lib/binance-v3-deploy/incoming",
            "/var/lib/binance-v3-deploy/status",
            "/usr/local/libexec/binance_v3_research_receiver.py",
            "/usr/local/libexec/binance_v3_research_install_worker.py",
        }
        self.assertTrue(expected_paths.issubset(set(PATH_METADATA_TARGETS)))
        self.assertIn("binance-v3-research.service", SERVICES)
        self.assertIn("binance-v3-research-install.path", SERVICES)
        self.assertIn("binance-v3-research-install-worker.service", SERVICES)
