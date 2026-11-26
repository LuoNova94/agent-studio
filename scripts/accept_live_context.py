"""Explicit live-model context/recovery acceptance; all fault injection stays in this driver."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_platform.context import input_size, validate_closed_groups
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError, canonical, digest
from agent_platform.models import DeepSeekAdapter
from agent_platform.runtime import Harness
from agent_platform.storage import Store
from agent_platform.snapshots import SnapshotService
from agent_platform.workspace import git, manifest, run_tests

CASE = os.environ.get("CODING_PLATFORM_ACCEPTANCE_CASE", "20261110")
if re.fullmatch(r"[a-z0-9-]{1,40}", CASE) is None:
    raise ValueError("Invalid acceptance case label")
BASE = Path(tempfile.gettempdir()) / ("coding-platform-live-context-" + CASE)
EVIDENCE = ROOT / "work" / ("live-context-" + CASE)
BUDGET = 30000
MIN_REBUILDS = 2
WRITABLE = ["agent_platform/context.py", "agent_platform/models.py"]
BASELINE_SNAPSHOT = ROOT / "work" / "live-context-20261110-core-recovery" / "snapshot"
ARGV = [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_context_stream_task.py", "-v"]
GOAL = (
    "修复本项目已复现的两个恢复缺陷，不能改测试或扩大授权。"
    "context.py：上下文重建应在预算内保留尽可能长的完整工具组后缀；"
    "两个近期文件结果都能装入时，不能只保留最后一个，导致反复重读。"
    "保留必需任务、身份、授权、用户补充指令及完整调用/结果关联；元数据和检索功能仍须可用。"
    "models.py：当前把 SSE 协议元数据也计入固定 1MB 总流量上限，显式增加 max_output_tokens 后长输出仍失败。"
    "请使总流量上限随已配置输出预算有界扩展，默认 2000 tokens 时仍是 1MB；"
    "每条原始流片段 100000 bytes 上限必须保持，不能去掉超时、完整结束和工具参数校验。"
    "这两个文件来自真实项目提交 464db58 的原始代码，测试是实际缺陷复现，不是加法示例。"
    "先运行测试，再逐个修改这两个文件并测试；不要读取或修改其他大文件。"
    "本次会发生上下文重建与进程/网络中断，请利用操作历史判断已完成内容。"
    "file_patch 是整篇文件替换：before 与 after 都必须是完整文件文本，禁止仅提供函数或局部片段。"
    "每次只读取当前要修改的一个大文件，完成后测试；避免一次读取全部文件超出上下文。"
    "只做满足目标的最小改动，不重构其他代码。"
)


def write(name, data):
    (EVIDENCE / name).write_text(canonical(data), encoding="utf-8")


def record(name, data):
    with (EVIDENCE / name).open("a", encoding="utf-8") as stream:
        stream.write(canonical(data) + "\n")


def load_credentials():
    for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        if key.strip() in {"DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"}:
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def snapshot(store, run):
    row = store.get("runs", run)
    return {"run_id": run, "steps": row["steps"], "state": row["state"],
            "manifest": digest(manifest(Path(row["workspace"]))), "elapsed": row["elapsed"],
            "operations": [list(r) for r in store.db.execute(
                "SELECT id,name,status,args_hash FROM operations WHERE run_id=? ORDER BY rowid", (run,))]}


class DroppedResponse:
    def __init__(self, response, store, run):
        self.response, self.store, self.run = response, store, run
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        self.response.close()
    def __iter__(self):
        for line in self.response:
            yield line
            if (EVIDENCE / "disconnect.json").exists() or not line.startswith(b"data:"):
                continue
            try:
                chunk = json.loads(line[5:])
                calls = [call for choice in chunk.get("choices", [])
                         for call in choice.get("delta", {}).get("tool_calls", [])]
                fragment = next((c for c in calls if c.get("function", {}).get("arguments")), None)
            except (ValueError, TypeError):
                continue
            if fragment:
                write("disconnect.json", {"before_failure": snapshot(self.store, self.run),
                      "tool_name_fragment": fragment.get("function", {}).get("name", ""),
                      "argument_fragment_chars": len(fragment["function"]["arguments"]),
                      "usage": None, "usage_status": "unknown", "source": "real HTTPS response, deliberate local stream cut"})
                self.response.close()
                raise ConnectionResetError("acceptance stream cut before a complete model turn")


class AuditClient(DeepSeekAdapter):
    def __init__(self, store, run, cut=False):
        self.store, self.run, self.cut = store, run, cut
        super().__init__(timeout=120, max_output_tokens=32768, transport=self.open)
    def open(self, request, timeout):
        response = urllib.request.urlopen(request, timeout=timeout)
        return DroppedResponse(response, self.store, self.run) if self.cut else response
    def complete(self, messages, definitions):
        validate_closed_groups(messages)
        task = json.loads(messages[1]["content"])
        assert task["goal"] == GOAL and task["writable_files"] == WRITABLE
        assert task["approved_test_argv"] == ARGV
        size = input_size(messages)
        assert size <= BUDGET, size
        before = snapshot(self.store, self.run)
        record("inputs.jsonl", {"steps_before": before["steps"], "input_chars": size,
                                "authorization_hash": digest(task), "input_hash": digest(messages),
                                "max_output_tokens": self.max_output_tokens})
        try:
            turn = super().complete(messages, definitions)
        except PlatformError as exc:
            record("attempts.jsonl", {"before": before, "outcome": "failed", "code": exc.code,
                                      "usage": None, "usage_status": "unknown"})
            raise
        record("attempts.jsonl", {"steps_before": before["steps"], "outcome": "complete", "usage": turn.usage})
        return turn


def prepare():
    if BASELINE_SNAPSHOT is not None and not BASELINE_SNAPSHOT.is_dir():
        raise ValueError("Replay requires the recorded baseline snapshot")
    BASE.mkdir(exist_ok=False)
    EVIDENCE.mkdir(exist_ok=False)
    source_repo = ROOT
    if BASELINE_SNAPSHOT is not None:
        recovered = BASE / "baseline-source"
        SnapshotService.restore(BASELINE_SNAPSHOT, recovered)
        baseline_store = Store(recovered)
        try:
            projects = baseline_store.db.execute("SELECT repo_path FROM projects").fetchall()
            if len(projects) != 1:
                raise ValueError("Expected a single-project acceptance baseline")
            source_repo = Path(projects[0][0])
        finally:
            baseline_store.close()
    repo = BASE / "repo"
    repo.mkdir()
    for folder in ("agent_platform", "tests"):
        origin = ROOT if folder == "tests" else source_repo
        shutil.copytree(origin / folder, repo / folder, ignore=shutil.ignore_patterns("._*", "__pycache__", "*.pyc"))
    for name in ("pyproject.toml", ".gitignore"):
        shutil.copy2(source_repo / name, repo / name)
    git(repo, "init", "-b", "acceptance-base")
    git(repo, "add", "agent_platform", "tests", "pyproject.toml", ".gitignore")
    git(repo, "-c", "user.name=Context Acceptance", "-c", "user.email=acceptance@localhost",
        "commit", "-m", "baseline: project with output-budget regression tests")
    result = run_tests(repo, ARGV, timeout=30)
    write("before-tests.json", result)
    assert result["exit_code"] != 0
    store = Store(BASE / "state")
    try:
        harness = Harness(store)
        project = store.project(repo)
        agent = store.create_agent(project, BACKEND_EXAMPLE, "context-agent")
        task = harness.create_task(project, agent, GOAL, ARGV, "context-stream-task", WRITABLE)
        run = harness.start(task, "deepseek", max_steps=32, max_seconds=900, max_context_chars=BUDGET,
                            max_output_tokens=32768)
        write("run.json", {"run_id": run, "task_id": task, "state": str(store.root), "budget_chars": BUDGET,
                           "original_manifest": manifest(repo), "write_paths": WRITABLE, "goal": GOAL})
    finally:
        store.close()


def worker(phase):
    if re.fullmatch(r"[a-z0-9-]{1,40}", phase) is None:
        raise ValueError("Invalid acceptance phase")
    load_credentials()
    run = json.loads((EVIDENCE / "run.json").read_text(encoding="utf-8"))["run_id"]
    store = Store(BASE / "state")
    try:
        before = snapshot(store, run)
        write(phase + "-before.json", before)
        harness = Harness(store)
        try:
            status = harness.execute(run, AuditClient(store, run, cut=phase == "disconnect"),
                                     fault="after_context_rebuild" if phase == "crash" else None)
            write(phase + "-status.json", status)
        except PlatformError as exc:
            write(phase + "-error.json", {"code": exc.code, "message": str(exc), "after": snapshot(store, run)})
            return 2
        finally:
            write(phase + "-after.json", snapshot(store, run))
    finally:
        store.close()
    return 0


def supervise(phase):
    if re.fullmatch(r"[a-z0-9-]{1,40}", phase) is None:
        raise ValueError("Invalid acceptance phase")
    result = subprocess.run([sys.executable, "-B", str(Path(sys.argv[0]).resolve()), "worker", phase],
                            capture_output=True, text=True, encoding="utf-8")
    write(phase + "-process.json", {"exit_code": result.returncode, "stdout": result.stdout, "stderr": result.stderr})
    print(canonical({"phase": phase, "exit_code": result.returncode}), flush=True)
    return result.returncode


def summarize():
    data = json.loads((EVIDENCE / "run.json").read_text(encoding="utf-8"))
    run = data["run_id"]
    store = Store(BASE / "state")
    try:
        status = Harness(store).status(run)
        assert status["run_state"] == "completed", status
        assert status["context_rebuilds"] >= MIN_REBUILDS, status
        row = store.get("runs", run)
        workspace = Path(row["workspace"])
        assert manifest(BASE / "repo") == data["original_manifest"]
        changed = git(workspace, "diff", "--name-only").splitlines()
        assert set(changed) <= set(WRITABLE) and len(changed) >= 2, changed
        for source in (BASE / "repo" / "tests").glob("*.py"):
            assert source.read_bytes() == (workspace / "tests" / source.name).read_bytes()
        cut = json.loads((EVIDENCE / "disconnect.json").read_text(encoding="utf-8"))["before_failure"]
        paused = json.loads((EVIDENCE / "disconnect-error.json").read_text(encoding="utf-8"))["after"]
        for field in ("run_id", "steps", "operations", "manifest"):
            assert cut[field] == paused[field], field
        assert paused["state"] == "paused"
        crash = json.loads((EVIDENCE / "crash-before.json").read_text(encoding="utf-8"))
        final = snapshot(store, run)
        assert final["steps"] >= cut["steps"] >= crash["steps"]
        assert final["elapsed"] >= paused["elapsed"] >= cut["elapsed"]
        calls = [tuple(r) for r in store.db.execute("SELECT id,call_id,status FROM operations WHERE run_id=?", (run,))]
        assert len({r[0] for r in calls}) == len(calls) == len({r[1] for r in calls})
        assert all(r[2] in {"succeeded", "failed", "denied"} for r in calls)
        inputs = [json.loads(line) for line in (EVIDENCE / "inputs.jsonl").read_text(encoding="utf-8").splitlines()]
        assert max(item["input_chars"] for item in inputs) <= BUDGET
        assert len({item["authorization_hash"] for item in inputs}) == 1
        input_hashes = {item["input_hash"] for item in inputs}
        rebuilds = []
        for sequence, payload in store.db.execute("SELECT sequence,payload FROM events WHERE run_id=? AND type='context.rebuilt'", (run,)):
            event = json.loads(payload)
            assert digest(event["source_transcript"]) == event["source_hash"]
            assert event["after_chars"] <= BUDGET and event["after_chars"] < event["before_chars"]
            checkpoint = json.loads(store.db.execute("SELECT data FROM checkpoints WHERE run_id=? AND event_sequence=?", (run, sequence + 1)).fetchone()[0])
            assert digest(json.loads(checkpoint["transcript"])) == event["rebuilt_hash"]
            assert event["rebuilt_hash"] in input_hashes
            rebuilds.append({key: event[key] for key in ("before_chars", "after_chars", "source_hash", "rebuilt_hash")})
        usage = [json.loads(r[0]).get("usage") for r in store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='model.turn.completed'", (run,))]
        failures = [json.loads(r[0]) for r in store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='model.turn.failed'", (run,))]
        assert failures and all(item["usage"] is None and item["usage_status"] == "unknown" for item in failures)
        summary = {"status": status, "budget_chars": BUDGET, "peak_input_chars": max(i["input_chars"] for i in inputs),
                   "changed_files": changed, "rebuilds": rebuilds, "completed_model_turns": len(usage),
                   "interrupted_turns": len(failures), "interrupted_usage": "unknown",
                   "known_prompt_tokens": sum(u.get("prompt_tokens", 0) for u in usage if u),
                   "known_completion_tokens": sum(u.get("completion_tokens", 0) for u in usage if u),
                   "operation_count": len(calls), "authorization_preserved": True, "interrupted_call_executed": False,
                   "tests_unchanged": True, "source_repo_unchanged": True}
        write("summary.json", summary)
        diff = git(workspace, "diff", "--no-ext-diff", "--no-textconv")
        (EVIDENCE / "candidate.diff").write_bytes((diff + "\n").encode("utf-8"))
        for name in changed:
            target = EVIDENCE / "candidate" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(workspace / name, target)
        print(canonical({"run_id": run, "context_rebuilds": len(rebuilds), "steps": row["steps"], "changed_files": changed}))
    finally:
        store.close()


if __name__ == "__main__":
    if sys.argv[1] == "prepare":
        prepare()
    elif sys.argv[1] == "worker":
        raise SystemExit(worker(sys.argv[2]))
    elif sys.argv[1] == "summarize":
        summarize()
    else:
        raise SystemExit(supervise(sys.argv[1]))
