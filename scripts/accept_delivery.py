"""Keep review/commit/integration recovery evidence without making model requests."""

import argparse
import json
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_platform.storage import Store
from agent_platform.workspace import git


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, help="Restore an already completed candidate instead of generating fake fixtures")
    args = parser.parse_args()
    destination = args.directory.resolve()
    destination.mkdir(parents=True, exist_ok=False)
    log = []

    def command(argv, expected=0):
        result = subprocess.run(list(map(str, argv)), cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120)
        log.append({"argv": list(map(str, argv)), "exit_code": result.returncode, "stdout": result.stdout, "stderr": result.stderr})
        (destination / "commands.json").write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
        require(result.returncode == expected, f"expected {expected}, received {result.returncode}: {result.stderr}")
        return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]

    def cli(state, *words, expected=0):
        return command([sys.executable, "-B", "-m", "agent_platform", "--state", state, *words], expected)

    def crash(state, run, review, action, fault, request):
        program = """
import sys
from pathlib import Path
from agent_platform.integration import DeliveryService
from agent_platform.storage import Store
store=Store(Path(sys.argv[1]))
getattr(DeliveryService(store),sys.argv[4])(sys.argv[2],sys.argv[3],sys.argv[6],fault=sys.argv[5])
"""
        command([sys.executable, "-B", "-c", program, state, run, review, action, fault, request], expected=86)

    summaries = {}
    for case, fault in (("control", None), ("commit-crash", "after_commit"),
                        ("integration-crash", "after_integration"), ("postcheck-crash", "after_integration_test")):
        directory = destination / case
        state = directory / "state"
        if args.snapshot:
            cli(state, "snapshot-restore", "--snapshot", args.snapshot.resolve(), "--target", state)
            store = Store(state)
            try:
                runs = store.db.execute("SELECT id FROM runs WHERE state='completed'").fetchall()
                require(len(runs) == 1, "snapshot must contain exactly one completed candidate")
                run = runs[0][0]
            finally:
                store.close()
        else:
            run = cli(state, "demo", "--directory", directory / "repo")[0]["run_id"]
        store = Store(state)
        try:
            row = store.get("runs", run)
            task = store.get("tasks", row["task_id"])
            repo = Path(store.get("projects", task["project_id"])["repo_path"])
            original_steps, original_elapsed = row["steps"], row["elapsed"]
            provider, base = row["adapter"], row["base_head"]
            head = git(repo, "rev-parse", "HEAD")
            branch = "codex/acceptance-target"
            # This is the newly created/restored disposable fixture, never the source snapshot's repository.
            git(repo, "checkout", "-b", branch, head)
        finally:
            store.close()

        review = cli(state, "candidate-review", "--run", run)[0]
        if fault == "after_commit":
            crash(state, run, review["hash"], "commit", fault, "acceptance-commit")
        committed = cli(state, "candidate-commit", "--run", run, "--review-hash", review["hash"], "--request-id", "acceptance-commit")[0]
        require(committed == cli(state, "candidate-commit", "--run", run, "--review-hash", review["hash"], "--request-id", "acceptance-commit")[0], "commit request is not idempotent")
        reviewed = cli(state, "integration-review", "--run", run, "--target-branch", branch)[0]
        if fault in {"after_integration", "after_integration_test"}:
            crash(state, run, reviewed["hash"], "integrate", fault, "acceptance-integrate")
        if fault == "after_integration_test":
            cli(state, "integrate", "--run", run, "--review-hash", reviewed["hash"], "--request-id", "acceptance-integrate", expected=2)
            pending = cli(state, "recovery-inspect", "--run", run)[0]["operations"]
            require(len(pending) == 1 and pending[0]["tool"] == "integration_test", "interrupted test was not retained")
            resolved = cli(state, "test-resolve", "--run", run, "--operation", pending[0]["operation_id"],
                "--expected-workspace-hash", pending[0]["workspace_hash"], "--confirm-processes-stopped",
                "--reason", "专用故障点位于集成测试进程树退出之后，已核对 worker 终止", "--request-id", "acceptance-resolve")[0]
            require(resolved["result"]["exit_code"] is None, "resolution invented a test exit code")
        integrated = cli(state, "integrate", "--run", run, "--review-hash", reviewed["hash"], "--request-id", "acceptance-integrate")[0]
        require(integrated == cli(state, "integrate", "--run", run, "--review-hash", reviewed["hash"], "--request-id", "acceptance-integrate")[0], "integration request is not idempotent")
        status = cli(state, "status", "--run", run)[0]
        require(status["task_state"] == "completed", "task not accepted")
        require(git(repo, "rev-parse", "refs/heads/" + branch) == integrated["commit"], "target ref does not match recorded commit")
        require(git(repo, "status", "--porcelain") == "", "target checkout is dirty")
        require(git(repo, "rev-list", "--count", "--merges", base + ".." + integrated["commit"]) == "1", "duplicate merge")
        store = Store(state)
        try:
            row = store.get("runs", run)
            require(row["steps"] == original_steps and row["elapsed"] == original_elapsed, "delivery reset or changed model budget counters")
            events = [dict(row) for row in store.db.execute("SELECT * FROM events WHERE run_id=? ORDER BY sequence", (run,))]
            (directory / "events.json").write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8")
            require(store.db.execute("PRAGMA foreign_key_check").fetchall() == [], "broken FK links")
        finally:
            store.close()
        snapshot = directory / "completed-snapshot"
        cli(state, "snapshot-create", "--target", snapshot)
        cli(state, "snapshot-verify", "--snapshot", snapshot)
        cli(state, "snapshot-restore", "--snapshot", snapshot, "--target", directory / "restored")
        restored = cli(directory / "restored", "status", "--run", run)[0]
        require(restored["task_state"] == "completed", "restored task lost completion")
        summaries[case] = {"run_id": run, "candidate_provider": provider, "candidate_commit": committed,
                           "integration": integrated, "status": status, "model_steps": original_steps,
                           "model_elapsed": original_elapsed, "snapshot_restored": True}
        print(case + ": passed", flush=True)
    summary = {"python": platform.python_version(), "platform": platform.platform(), "new_model_calls": 0,
               "source_snapshot": str(args.snapshot.resolve()) if args.snapshot else None, "cases": summaries}
    (destination / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("evidence: " + str(destination / "summary.json"), flush=True)


if __name__ == "__main__":
    main()
