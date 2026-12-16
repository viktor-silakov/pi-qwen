import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import series


def example():
    return dict(context=1048576, settings={}, host_preflight=dict(status="ready"),
                tasks=[dict(passed=False, metrics=dict(turns=2, tool_errors=1),
                            host=dict(gateway_completions=2, samples=3, memory_pressure_peak=1))])


class SeriesTest(unittest.TestCase):
    def test_gateway_boundaries(self):
        for key, verdict in (("gateway_overlap", "contended"), ("gateway_restart", "invalid"),
                             ("gateway_unverified", "unknown")):
            data = example()
            data["settings"]["initial_server_paused"] = False
            data["tasks"][0]["metrics"][key] = 1
            self.assertEqual(series.classify(data), verdict)
            self.assertFalse(series.gateway_isolated(data))

    def test_isolation_is_separate_from_timing(self):
        data = example()
        data["settings"]["initial_server_paused"] = False
        data["tasks"][0]["host"]["memory_pressure_peak"] = 2
        self.assertEqual(series.classify(data), "contended")
        self.assertTrue(series.gateway_isolated(data))
        for count in [3, 1, None]:
            data["tasks"][0]["host"]["gateway_completions"] = count
            self.assertFalse(series.gateway_isolated(data))

    def test_scored_failures_are_retained(self):
        data = example()
        self.assertEqual(series.classify(data), "clean")
        data["tasks"][0]["metrics"]["timeouts"] = 1
        self.assertEqual(series.classify(data), "invalid")

    def test_contended_or_unverified(self):
        data = example()
        for count, outcome in ((3, "contended"), (1, "unknown"), (None, "unknown")):
            data["tasks"][0]["host"]["gateway_completions"] = count
            self.assertEqual(series.classify(data), outcome)
        data = example()
        data.pop("host_preflight")
        self.assertEqual(series.classify(data), "unknown")
        data["host_preflight"] = {"status": "busy"}
        self.assertEqual(series.classify(data), "contended")
        data = example()
        data["tasks"][0]["host"]["memory_pressure_peak"] = 2
        self.assertEqual(series.classify(data), "contended")
        data = example()
        data["settings"]["initial_server_paused"] = True
        self.assertEqual(series.classify(data), "invalid")

    def test_collection_retains_contended_and_only_retries_missing_level(self):
        results = [example() for _ in range(6)]
        results[1]["host_preflight"]["status"] = "busy"
        with tempfile.TemporaryDirectory() as directory, patch("run.measure") as measure, patch("run._save_result") as save:
            args = SimpleNamespace(tunnel="devbox", harness="classic", history=Path(directory),
                                   output=Path(directory)/"report.html", attempts=3, clean=1,
                                   effort="both", until=10)
            measure.side_effect = [(r, {}) for r in results]
            self.assertEqual(series.collect(args, clock=lambda: 1), 0)
            self.assertEqual(save.call_count, 6)
            self.assertEqual([c.args[-1] for c in measure.call_args_list], ["low"]*2+["high"]*2+["low"]*2)
            self.assertEqual(results[0]["pair_id"], results[2]["pair_id"])
            self.assertEqual(results[4]["round_id"], results[5]["round_id"])
            self.assertNotEqual(results[1]["round_id"], results[4]["round_id"])
            self.assertEqual(series.collect(args, clock=lambda: 10), 2)
            self.assertEqual(save.call_count, 6)
