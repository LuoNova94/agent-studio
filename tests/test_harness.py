import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_platform.cli import fixture
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError, Turn, canonical, digest, validate_profile
from agent_platform.models import DeepSeekAdapter, ScriptedAdapter
from agent_platform.runtime import Harness, task_lock
from agent_platform.storage import Store
from agent_platform.workspace import git, manifest, permitted, run_tests


ROOT = Path(__file__).resolve().parents[1]


class HarnessTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.repo = self.root / "repo"
        fixture(self.repo)
        self.store = Store(self.root / "state")
        self.harness = Harness(self.store)
        self.project = self.store.project(self.repo)
        self.agent = self.store.create_agent(self.project, BACKEND_EXAMPLE, "agent-request")

    def tearDown(self):
        self.store.close()
        self.temporary.cleanup()

    def task(self, request="task-request"):
        return self.harness.create_task(self.project, self.agent, "Fix add", [sys.executable, "-B", "-m", "unittest"], request, ["calculator.py"])

    def run_fixture(self):
        task = self.task()
        run = self.harness.start(task, "fake")
        return run, self.harness.execute(run, ScriptedAdapter())

    def cli(self, *args):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([sys.executable, "-B", "-m", "agent_platform", "--state", str(self.store.root), *args],
                              cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=20)

    def test_default_architect_and_dynamic_agents(self):
        self.assertEqual(self.store.project(self.repo), self.project)
        # Same direction is permitted; duplicate request IDs are not.
        self.assertEqual(self.store.create_agent(self.project, BACKEND_EXAMPLE, "agent-request"), self.agent)
        self.store.create_agent(self.project, BACKEND_EXAMPLE, "second-agent")
        rows = self.store.db.execute("SELECT kind FROM agents").fetchall()
        self.assertEqual([r["kind"] for r in rows].count("architect"), 1)
        self.assertEqual(len(rows), 3)

    def test_cli_reads_utf8_profile(self):
        profile = self.root / "profile.json"
        name = "中文 Agent"
        profile.write_text(canonical({**BACKEND_EXAMPLE, "name": name}), encoding="utf-8")
        result = self.cli("agent-create", "--project", self.project, "--profile", str(profile), "--request-id", "utf8-agent")
        self.assertEqual(result.returncode, 0, result.stderr)
        agent = json.loads(result.stdout)["agent_id"]
        saved = json.loads(self.store.db.execute("SELECT data FROM profiles WHERE agent_id=?", (agent,)).fetchone()[0])
        self.assertEqual(saved["name"], name)

    def test_bad_skill_tree(self):
        data = {**BACKEND_EXAMPLE, "skills": [{"id": "a", "name": "a", "parent_id": "b"},
                                                {"id": "b", "name": "b", "parent_id": "a"}]}
        with self.assertRaises(PlatformError):
            validate_profile(data)
        data["skills"] = [{"id": "a", "name": "a", "parent_id": "missing"}]
        with self.assertRaises(PlatformError):
            validate_profile(data)

    def test_request_id_parameter_conflict(self):
        with self.assertRaisesRegex(PlatformError, "参数已改变"):
            self.store.create_agent(self.project, {**BACKEND_EXAMPLE, "name": "other"}, "agent-request")

    def test_cross_project_rejected(self):
        other = self.root / "other"
        fixture(other)
        project = self.store.project(other)
        with self.assertRaisesRegex(PlatformError, "不属于同一项目"):
            self.harness.create_task(project, self.agent, "fix", [sys.executable], "cross", ["calculator.py"])

    def test_isolated_fix_and_independent_verification(self):
        before = manifest(self.repo)
        run, status = self.run_fixture()
        self.assertEqual(manifest(self.repo), before)
        self.assertEqual(status["run_state"], "completed")
        self.assertEqual(status["task_state"], "verifying")
        self.assertFalse(status["real_model_verified"])
        self.assertIn("return a + b", (Path(status["workspace"]) / "calculator.py").read_text())
        results = self.store.db.execute("SELECT result FROM operations WHERE run_id=? AND name='test_run' ORDER BY rowid", (run,)).fetchall()
        self.assertNotEqual(json.loads(results[0][0])["exit_code"], 0)
        self.assertEqual(json.loads(results[-1][0])["exit_code"], 0)
        events = self.store.db.execute("SELECT sequence FROM events WHERE run_id=? ORDER BY sequence", (run,)).fetchall()
        self.assertEqual([r[0] for r in events], list(range(1, len(events) + 1)))

    def test_two_writers_and_paused_slot_rejected(self):
        task = self.task()
        run = self.harness.start(task, "fake", max_steps=1)
        with self.assertRaisesRegex(PlatformError, "未终结"):
            self.harness.start(task, "fake")
        with self.assertRaisesRegex(PlatformError, "预算"):
            self.harness.execute(run, ScriptedAdapter())
        with self.assertRaises(PlatformError):
            self.harness.start(task, "fake")

    def test_process_lock(self):
        task = self.task()
        run = self.harness.start(task, "fake")
        with task_lock(self.store, task):
            result = self.cli("resume", "--run", run)
        self.assertEqual(result.returncode, 2)
        self.assertIn("RUN_BUSY", result.stderr)

    def test_path_traversal_and_symlink_rejected(self):
        for path in ("../outside", "/tmp/outside", ".env", ".git/config"):
            with self.assertRaises(PlatformError):
                permitted(self.repo, path)
        try:
            (self.repo / "escape").symlink_to(self.root, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows 未授予创建符号链接权限；路径越界检查已执行")
            raise
        with self.assertRaises(PlatformError):
            permitted(self.repo, "escape/secret.txt")

    def test_skill_does_not_authorize_patch_to_tests(self):
        task = self.task()
        run = self.harness.start(task, "fake")

        class BadAdapter:
            def complete(self, messages, tools):
                return Turn({"role": "assistant", "content": None, "tool_calls": [{"id": "bad", "function": {
                    "name": "file_patch", "arguments": canonical({"path": "test_calculator.py", "before": "x", "after": "pass"})}}]})

        with self.assertRaisesRegex(PlatformError, "可写文件清单"):
            self.harness.execute(run, BadAdapter())
        self.assertEqual(self.harness.status(run)["run_state"], "paused")
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM events WHERE type='tool.denied'").fetchone()[0], 1)

    def test_crash_before_and_after_patch_resume(self):
        for fault in ("before_patch", "after_patch"):
            with self.subTest(fault=fault):
                directory = self.root / fault
                result = self.cli("demo", "--directory", str(directory), "--crash", fault)
                self.assertEqual(result.returncode, 86, result.stderr)
                run = json.loads(result.stdout.splitlines()[0])["run_id"]
                self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations WHERE run_id=? AND name='file_patch'", (run,)).fetchone()[0], 1)
                result = self.cli("resume", "--run", run)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["run_state"], "completed")
                operations = self.store.db.execute("SELECT status,result FROM operations WHERE run_id=? AND name='file_patch'", (run,)).fetchall()
                self.assertEqual(len(operations), 1)
                self.assertEqual(operations[0]["status"], "succeeded")
                if fault == "after_patch":
                    self.assertTrue(json.loads(operations[0]["result"])["reconciled"])

    def test_external_change_stops_resume(self):
        result = self.cli("demo", "--directory", str(self.root / "drift"), "--crash", "after_patch")
        run = json.loads(result.stdout.splitlines()[0])["run_id"]
        workspace = Path(self.store.get("runs", run)["workspace"])
        (workspace / "user-note.txt").write_text("user work")
        result = self.cli("resume", "--run", run)
        self.assertEqual(result.returncode, 2)
        self.assertIn("WORKSPACE_DRIFT", result.stderr)
        self.assertEqual((workspace / "user-note.txt").read_text(), "user work")
        self.assertEqual(self.harness.status(run)["task_state"], "blocked")

    def test_head_change_detected(self):
        run = self.harness.start(self.task(), "fake")
        workspace = Path(self.store.get("runs", run)["workspace"])
        git(workspace, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", "commit", "--allow-empty", "-m", "outside")
        with self.assertRaisesRegex(PlatformError, "HEAD"):
            self.harness.execute(run, ScriptedAdapter())

    def test_unknown_test_outcome_not_replayed(self):
        run = self.harness.start(self.task(), "fake")
        row = self.store.get("runs", run)
        with self.store.transaction():
            self.store.db.execute("INSERT INTO operations VALUES('unknown',?,'call','test_run','{}',?,0,'executing',?,NULL)",
                                  (run, digest({"name": "test_run", "args": {}}), row["expected_manifest"]))
        with self.assertRaisesRegex(PlatformError, "不自动重跑"):
            self.harness.execute(run, ScriptedAdapter())
        with self.assertRaises(PlatformError):
            self.harness.cancel(run)
        self.assertEqual(self.store.get("operations", "unknown")["status"], "unknown")

    def test_model_error_pauses_durably(self):
        run = self.harness.start(self.task(), "fake")

        class BrokenAdapter:
            def complete(self, messages, tools):
                raise PlatformError("PROVIDER_ERROR", "disconnected")

        with self.assertRaises(PlatformError):
            self.harness.execute(run, BrokenAdapter())
        self.assertEqual(self.harness.status(run)["run_state"], "paused")
        self.assertEqual(self.harness.execute(run, ScriptedAdapter())["run_state"], "completed")

    def test_backup_and_reopen(self):
        run, _ = self.run_fixture()
        target = self.root / "backup.sqlite"
        self.store.backup(target)
        db = sqlite3.connect(target)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(db.execute("SELECT state FROM runs WHERE id=?", (run,)).fetchone()[0], "completed")
        db.close()
        self.store.close()
        self.store = Store(self.root / "state")
        self.assertEqual(self.store.get("runs", run)["state"], "completed")

    def test_audit_is_append_only(self):
        run = self.harness.start(self.task(), "fake")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute("DELETE FROM events WHERE run_id=?", (run,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.db.execute("UPDATE checkpoints SET hash='broken' WHERE run_id=?", (run,))

    def test_live_state_corruption_is_not_accepted_on_second_resume(self):
        run = self.harness.start(self.task(), "fake")
        self.store.db.execute("UPDATE runs SET steps=50 WHERE id=?", (run,))
        for _ in range(2):
            with self.assertRaisesRegex(PlatformError, "检查点不一致"):
                self.harness.execute(run, ScriptedAdapter())

    def test_no_false_completion_on_failing_tests(self):
        run = self.harness.start(self.task(), "fake")

        class PrematureAdapter:
            def complete(self, messages, tools):
                return Turn({"role": "assistant", "content": "done"})

        with self.assertRaisesRegex(PlatformError, "复验未通过"):
            self.harness.execute(run, PrematureAdapter())
        self.assertEqual(self.harness.status(run)["task_state"], "paused")
        self.assertEqual(self.harness.status(run)["run_state"], "paused")

    def test_rejected_patch_can_be_corrected_without_replaying_it(self):
        run = self.harness.start(self.task(), "fake")
        before = manifest(Path(self.store.get("runs", run)["workspace"]))
        def call(key, old, new):
            return {"id": key, "function": {"name": "file_patch", "arguments": canonical(
                {"path": "calculator.py", "before": old, "after": new})}}
        result = self.harness._tool(self.store.get("runs", run), call("wrong", "return a - b", "return a + b"), None)
        self.assertFalse(result["ok"])
        self.assertEqual(manifest(Path(self.store.get("runs", run)["workspace"])), before)
        self.assertEqual(self.store.db.execute("SELECT status FROM operations WHERE call_id='wrong'").fetchone()[0], "failed")
        old = (Path(self.store.get("runs", run)["workspace"]) / "calculator.py").read_text()
        self.harness._tool(self.store.get("runs", run), call("correct", old, old.replace("a - b", "a + b")), None)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM operations").fetchone()[0], 2)

    def test_cancel_does_not_revive_terminal_run(self):
        run = self.harness.start(self.task(), "fake")
        self.harness.cancel(run)
        self.assertEqual(self.harness.status(run)["task_state"], "cancelled")
        with self.assertRaises(PlatformError):
            self.harness.execute(run, ScriptedAdapter())

    def test_test_timeout_and_output_limit(self):
        result = run_tests(self.repo, [sys.executable, "-c", "import time; time.sleep(20)"], timeout=0.05)
        self.assertTrue(result["timed_out"])
        result = run_tests(self.repo, [sys.executable, "-c", "print('x' * 50000)"], timeout=2)
        self.assertFalse(result['truncated'])
        self.assertGreaterEqual(len(result['output']), 50000)
        result = run_tests(self.repo, [sys.executable, '-c', "print('x' * 1100000)"], timeout=2)
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["output"]), 1000000)

    def test_test_launcher_uses_standard_library_despite_workspace_module_names(self):
        (self.repo / 'json.py').write_text('raise RuntimeError("workspace module")\n', encoding='utf-8')
        result = run_tests(self.repo, [sys.executable, '-I', '-c', 'print("check finished")'])
        self.assertEqual(result['exit_code'], 0, result['output'])
        self.assertEqual(result['output'].strip(), 'check finished')


def stream(*chunks, done=True):
    data = b"".join(b"data: " + json.dumps(chunk).encode() + b"\n\n" for chunk in chunks)
    if done:
        data += b"data: [DONE]\n\n"
    return io.BytesIO(data)


class ModelTest(unittest.TestCase):
    def test_explicit_output_budget_is_sent_to_provider(self):
        requests = []
        response = stream({"choices": [{"index": 0, "delta": {"content": "done"}, "finish_reason": "stop"}]})
        def transport(request, timeout):
            requests.append(json.loads(request.data))
            return response
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test", "DEEPSEEK_MODEL": "test"}):
            client = DeepSeekAdapter(transport=transport, max_output_tokens=8192)
            client.complete([], [])
            self.assertEqual(requests[0]["max_tokens"], 8192)
            with self.assertRaises(PlatformError):
                DeepSeekAdapter(max_output_tokens=True)

    def client(self, response):
        def transport(request, timeout):
            self.assertEqual(request.full_url, "https://api.deepseek.com/chat/completions")
            payload = json.loads(request.data)
            self.assertTrue(payload["stream"])
            self.assertEqual(payload["thinking"], {"type": "disabled"})
            return response
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-not-a-real-secret", "DEEPSEEK_MODEL": "configured-model"}):
            return DeepSeekAdapter(transport=transport)

    def test_stream_tool_arguments_assembled_before_return(self):
        response = stream(
            {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call-1", "function": {"name": "file_read", "arguments": '{"path":'}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"calculator.py"}'}}]}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"total_tokens": 20}})
        turn = self.client(response).complete([], [])
        self.assertEqual(turn.usage["total_tokens"], 20)
        self.assertEqual(json.loads(turn.message["tool_calls"][0]["function"]["arguments"]), {"path": "calculator.py"})

    def test_incomplete_stream_never_emits_a_tool(self):
        response = stream({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "x", "function": {"name": "file_patch", "arguments": '{"path":'}}]}}]}, done=False)
        with self.assertRaisesRegex(PlatformError, "未完整结束"):
            self.client(response).complete([], [])

    def test_large_output_budget_allows_stream_protocol_overhead(self):
        chunk = {"choices": [{"delta": {"content": "x"}}], "protocol_metadata": "m" * 1000}
        payload = stream(*([chunk] * 1200), {"choices": [{"delta": {}, "finish_reason": "stop"}]}).getvalue()
        with self.assertRaisesRegex(PlatformError, "超过上限"):
            self.client(io.BytesIO(payload)).complete([], [])
        client = self.client(io.BytesIO(payload))
        client.max_output_tokens = 8192
        self.assertEqual(client.complete([], []).message["content"], "x" * 1200)

    def test_bad_tool_json_rejected(self):
        response = stream({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "x", "function": {"name": "file_patch", "arguments": "{"}}]}, "finish_reason": "tool_calls"}]})
        with self.assertRaisesRegex(PlatformError, "完整 JSON"):
            self.client(response).complete([], [])

    def test_missing_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(PlatformError, "单独配置"):
                DeepSeekAdapter()


if __name__ == "__main__":
    unittest.main()
