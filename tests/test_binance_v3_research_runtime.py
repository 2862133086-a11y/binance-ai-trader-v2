import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from backend.market_data.binance_v3_research_runtime import (
    V3ResearchRuntime,
    _DepthManagedCollector,
    write_research_snapshot,
    append_research_history,
)


class FakeDepth:
    def __init__(self, symbols, ready=True):
        self.symbols = list(symbols)
        self.ready = ready
        self.stopped = False
        self.run_called = False

    def run_forever(self):
        self.run_called = True

    def get_book(self, symbol, max_age_ms=5000):
        return {
            "status": "success" if self.ready else "stale",
            "synchronized": self.ready,
        }

    def stop(self):
        self.stopped = True


class FakeCollector:
    def __init__(self, depth):
        self.depth = depth
        self.symbols = None

    def collect_symbols(self, symbols):
        self.symbols = list(symbols)
        return {
            "status": "success",
            "symbol_count": len(symbols),
            "ready_count": len(symbols),
            "results": {s: {"status": "success"} for s in symbols},
            "research_only": True,
            "ranking_enabled": False,
            "trading_enabled": False,
        }


class V3ResearchRuntimeTests(unittest.TestCase):
    def test_depth_managed_collector_starts_waits_collects_and_stops(self):
        depths = []
        collectors = []

        def depth_factory(symbols):
            depth = FakeDepth(symbols)
            depths.append(depth)
            return depth

        def collector_factory(depth):
            collector = FakeCollector(depth)
            collectors.append(collector)
            return collector

        proxy = _DepthManagedCollector(
            depth_client_factory=depth_factory,
            collector_factory=collector_factory,
            ready_timeout_seconds=1,
            monotonic=lambda: 0,
            sleep=lambda _seconds: None,
        )
        result = proxy.collect_symbols(["ABCUSDT", "XYZUSDT"])
        self.assertEqual(result["ready_count"], 2)
        self.assertTrue(depths[0].run_called)
        self.assertTrue(depths[0].stopped)
        self.assertEqual(collectors[0].symbols, ["ABCUSDT", "XYZUSDT"])


    def test_depth_readiness_timeout_fails_closed_without_rest_collection(self):
        depths = []
        collector_calls = []
        clock = {"now": 0.0}

        def sleep(seconds):
            clock["now"] += seconds

        def depth_factory(symbols):
            depth = FakeDepth(symbols, ready=False)
            depths.append(depth)
            return depth

        def collector_factory(depth):
            collector_calls.append(depth)
            return FakeCollector(depth)

        proxy = _DepthManagedCollector(
            depth_client_factory=depth_factory,
            collector_factory=collector_factory,
            ready_timeout_seconds=1,
            monotonic=lambda: clock["now"],
            sleep=sleep,
        )
        result = proxy.collect_symbols(["ABCUSDT", "XYZUSDT"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["ready_count"], 0)
        self.assertEqual(set(result["results"]), {"ABCUSDT", "XYZUSDT"})
        self.assertTrue(all(item["status"] == "incomplete" for item in result["results"].values()))
        self.assertTrue(result["research_only"])
        self.assertFalse(result["ranking_enabled"])
        self.assertFalse(result["trading_enabled"])
        self.assertEqual(collector_calls, [])
        self.assertTrue(depths[0].stopped)

    def test_pipeline_result_is_forced_to_research_only_and_persisted(self):
        captured = {}

        def runner(collector, **kwargs):
            captured["collector"] = collector
            captured["kwargs"] = kwargs
            return {
                "status": "partial",
                "scoring_allowed": False,
                "research_only": True,
                "trading_enabled": False,
            }

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "latest.json"
            runtime = V3ResearchRuntime(
                output_path=str(output),
                cycle_runner=runner,
                clock_ms=lambda: 123456,
                snapshot_writer=write_research_snapshot,
                depth_client_factory=lambda symbols: FakeDepth(symbols),
                collector_factory=lambda depth: FakeCollector(depth),
            )
            result = runtime.run_cycle()
            stored = json.loads(output.read_text())
            self.assertEqual(result["runtime"], "v3_independent_research")
            self.assertFalse(result["scoring_allowed"])
            self.assertFalse(result["ranking_enabled"])
            self.assertFalse(result["trading_enabled"])
            self.assertEqual(stored, result)
            self.assertEqual(captured["kwargs"]["limit"], 20)
            self.assertEqual(captured["kwargs"]["clock_ms"](), 123456)

    def test_public_snapshot_output_is_opt_in_and_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            private_output = Path(directory) / "latest.json"
            public_output = Path(directory) / "public-v3.json"
            runtime = V3ResearchRuntime(
                output_path=str(private_output),
                public_snapshot_path=str(public_output),
                cycle_runner=lambda collector, **kwargs: {
                    "status": "partial", "research_only": True,
                    "trading_enabled": False, "ranking_enabled": False,
                },
                clock_ms=lambda: 1_800_000_000_000,
                depth_client_factory=lambda symbols: FakeDepth(symbols),
                collector_factory=lambda depth: FakeCollector(depth),
            )
            runtime.run_cycle()
            published = json.loads(public_output.read_text())
            self.assertEqual(published["schema_version"], 3)
            self.assertEqual(published["status"], "blocked")
            self.assertFalse(published["trading_enabled"])
            self.assertEqual(os.stat(public_output).st_mode & 0o777, 0o644)

    def test_snapshot_writer_replaces_atomically_with_private_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nested" / "latest.json"
            write_research_snapshot(str(output), {"status": "success"})
            self.assertEqual(json.loads(output.read_text()), {"status": "success"})
            self.assertEqual(os.stat(output).st_mode & 0o777, 0o600)

    def test_snapshot_writer_rejects_symlink_target(self):
        with tempfile.TemporaryDirectory() as directory:
            actual = Path(directory) / "actual.json"
            actual.write_text("{}")
            link = Path(directory) / "latest.json"
            link.symlink_to(actual)
            with self.assertRaises(ValueError):
                write_research_snapshot(str(link), {"status": "error"})

    def test_runtime_appends_private_v3_history_when_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "latest.json"
            history = Path(directory) / "history.jsonl"
            runtime = V3ResearchRuntime(
                output_path=str(output),
                history_output_path=str(history),
                cycle_runner=lambda _collector, **_kwargs: {
                    "status": "partial",
                    "market_cap_filter_status": "passed",
                    "research_only": True,
                },
                clock_ms=lambda: 123456,
                depth_client_factory=lambda symbols: FakeDepth(symbols),
                collector_factory=lambda depth: FakeCollector(depth),
            )
            result = runtime.run_cycle()
            lines = history.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0]), result)
            self.assertEqual(os.stat(history).st_mode & 0o777, 0o600)

    def test_append_research_history_rotates_at_configured_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "history.jsonl"
            first = {"payload": "a" * 700}
            second = {"payload": "b" * 700}
            append_research_history(history, first, max_bytes=1024, backup_count=2)
            append_research_history(history, second, max_bytes=1024, backup_count=2)
            self.assertEqual(json.loads(history.with_name("history.jsonl.1").read_text()), first)
            self.assertEqual(json.loads(history.read_text()), second)

    def test_append_research_history_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "actual.jsonl"
            target.write_text("")
            link = Path(directory) / "history.jsonl"
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                append_research_history(link, {"status": "success"})

    def test_interval_and_limit_are_bounded(self):
        with self.assertRaises(ValueError):
            V3ResearchRuntime(interval_seconds=10)
        with self.assertRaises(ValueError):
            V3ResearchRuntime(limit=21)

    def test_run_forever_waits_between_cycles_and_stops(self):
        calls = []
        stop = threading.Event()

        class Clock:
            value = 0.0
            def __call__(self):
                return self.value

        clock = Clock()

        def runner(_collector, **_kwargs):
            calls.append(1)
            stop.set()
            return {"status": "error"}

        runtime = V3ResearchRuntime(
            interval_seconds=60,
            cycle_runner=runner,
            clock_ms=lambda: 123456,
            monotonic=clock,
            snapshot_writer=lambda _path, _result: None,
        )
        runtime.run_forever(stop)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
