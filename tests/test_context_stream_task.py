import io
import unittest

import test_harness as support
from agent_platform.context import ContextEngine, input_size, validate_closed_groups
from agent_platform.contracts import PlatformError, canonical


class ContextStreamTaskTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def test_recent_file_results_fit_together_after_rebuild(self):
        run = self.harness.start(self.task(), "fake", max_context_chars=24000)
        row = self.store.get("runs", run)
        base = self.harness._messages(row)
        messages = list(base)
        for call_id, content in (("old", "obsolete-" * 2000), ("file-a", "source-a-" * 600), ("file-b", "source-b-" * 600)):
            messages.extend([{"role": "assistant", "content": None, "tool_calls": [
                {"id": call_id, "function": {"name": "file_read", "arguments": canonical({"path": call_id + '.py'})}}]},
                {"role": "tool", "tool_call_id": call_id, "content": content}])
        rebuilt, changed = ContextEngine(self.store).prepare(row, messages, base)
        self.assertTrue(changed)
        self.assertLessEqual(input_size(rebuilt), 24000)
        validate_closed_groups(rebuilt)
        self.assertEqual({m["tool_call_id"] for m in rebuilt if m["role"] == "tool"}, {"file-a", "file-b"})

    def test_protocol_overhead_scales_only_with_explicit_output_budget(self):
        chunk = {"choices": [{"delta": {"content": "x"}}], "protocol_metadata": "m" * 1000}
        payload = support.stream(*([chunk] * 1200), {"choices": [{"delta": {}, "finish_reason": "stop"}]}).getvalue()
        with self.assertRaisesRegex(PlatformError, "超过上限"):
            support.ModelTest().client(io.BytesIO(payload)).complete([], [])
        client = support.ModelTest().client(io.BytesIO(payload))
        client.max_output_tokens = 8192
        self.assertEqual(client.complete([], []).message["content"], "x" * 1200)

    def test_single_oversized_stream_fragment_still_rejected(self):
        client = support.ModelTest().client(io.BytesIO(b"data: " + b"x" * 100001 + b"\n"))
        client.max_output_tokens = 8192
        with self.assertRaisesRegex(PlatformError, "超过上限"):
            client.complete([], [])
