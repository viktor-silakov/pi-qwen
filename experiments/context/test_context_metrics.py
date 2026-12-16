import json
import unittest
from pathlib import Path

from bench import MODEL, ContextMetrics, read_metrics


def assistant(uncached, cached=0, cache_write=0):
    return {
        "type": "message_end",
        "message": {
            "role": "assistant", "provider": "qwen4-lan", "model": MODEL, "stopReason": "stop",
            "usage": {"input": uncached, "cacheRead": cached, "cacheWrite": cache_write},
        },
    }


def start_read(call_id, path):
    return {"type": "tool_execution_start", "toolName": "read", "toolCallId": call_id, "args": {"path": path}}


def finish_tool(call_id, name, *text_blocks, failed=False):
    return {
        "type": "tool_execution_end", "toolName": name, "toolCallId": call_id,
        "isError": failed, "result": {"content": [{"type": "text", "text": text} for text in text_blocks]},
    }


def collect(events):
    context = ContextMetrics(Path("/workspace"))
    metrics, tools, verified = read_metrics((json.dumps(event) for event in events), context_metrics=context)
    return context.summarize(), metrics, tools, verified


class ContextMetricsTests(unittest.TestCase):
    def test_counts_input_per_turn_growth_and_replay_across_phases(self):
        context, metrics, _, verified = collect([
            assistant(65, 40, 5),
            assistant(100, 70),
            {"type": "benchmark_stage", "name": "phase_2"},
            assistant(90),
            assistant(100, 30),
        ])
        self.assertTrue(verified)
        self.assertEqual(metrics["turns"], 4)
        self.assertEqual(context["input_by_turn"], [110, 170, 90, 130])
        self.assertEqual(context["peak_input_tokens"], 170)
        self.assertEqual(context["context_growth_tokens"], 100)
        self.assertEqual(context["replay_input_tokens"], 290)

    def test_counts_duplicate_utf8_bytes_and_unchanged_successful_reads(self):
        context, _, tools, _ = collect([
            start_read("one", "./spec.md"),
            finish_tool("other", "bash", "été"),
            finish_tool("one", "read", "été"),
            start_read("two", "/workspace/spec.md"),
            finish_tool("two", "read", "été"),
            start_read("three", "examples/../spec.md"),
            finish_tool("three", "read", "nouveau"),
            start_read("four", "spec.md"),
            finish_tool("four", "read", "fail", failed=True),
            start_read("five", "spec.md"),
            finish_tool("five", "read", "nouveau"),
        ])
        self.assertEqual(tools["read"], 5)
        self.assertEqual(context["tool_output_bytes"], 33)
        self.assertEqual(context["duplicate_tool_output_bytes"], 17)
        self.assertEqual(context["repeated_reads"], 3)
        self.assertEqual(context["unchanged_reads"], 2)
        self.assertNotIn("spec.md", json.dumps(context))
        self.assertNotIn("nouveau", json.dumps(context))

    def test_keeps_distinct_results_and_ignores_streamed_and_nontext_payloads(self):
        context, _, _, _ = collect([
            {"type": "tool_execution_update", "toolName": "bash",
             "partialResult": {"content": [{"type": "text", "text": "updated"}]}},
            finish_tool("one", "bash", "ab", "c"),
            finish_tool("two", "bash", "a", "bc"),
            {"type": "tool_execution_end", "toolName": "read",
             "result": {"content": [{"type": "image", "data": "aW1hZ2U="}]}},
            finish_tool("three", "bash", "ab", "c"),
        ])
        self.assertEqual(context["tool_output_bytes"], 9)
        self.assertEqual(context["duplicate_tool_output_bytes"], 3)
        self.assertEqual(context["repeated_reads"], 0)
        self.assertEqual(context["unchanged_reads"], 0)

    def test_no_events_has_empty_series_and_zero_counters(self):
        context, _, _, verified = collect([])
        self.assertFalse(verified)
        self.assertEqual(context.pop("input_by_turn"), [])
        self.assertTrue(all(value == 0 for value in context.values()))


if __name__ == "__main__":
    unittest.main()
