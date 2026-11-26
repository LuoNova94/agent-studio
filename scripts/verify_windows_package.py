"""Verify and prepare an isolated native-window acceptance of a portable build."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def execution_environment():
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL"}}
    git = shutil.which("git")
    assert git, "Git must be installed for the trusted fixture"
    env.update(PATH=os.pathsep.join([str(Path(git).parent), str(Path(os.environ["SYSTEMROOT"]) / "System32")]),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    assert shutil.which("py", path=env["PATH"]) is None
    assert shutil.which("python", path=env["PATH"]) is None
    return env


def launch_app(bundle, profile):
    return subprocess.Popen([str(bundle / "AgentStudio.exe"), "--data-dir=" + str(profile)], cwd=profile.parent,
                            env=execution_environment(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW).pid


def verify(bundle, evidence, launch):
    manifest = json.loads((bundle / "build-manifest.json").read_text(encoding="utf-8"))
    actual = {p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file()}
    assert actual == set(manifest["files"]) | {"build-manifest.json"}
    for relative, expected in manifest["files"].items():
        assert hashlib.sha256((bundle / relative).read_bytes()).hexdigest() == expected, relative
        assert not any(part in {".env", "work", "tests", "node_modules", "__pycache__"} or part.startswith("._") for part in Path(relative).parts)
        assert Path(relative).suffix not in {".sqlite", ".enc", ".tmp"}
    parent = Path.home() / "AgentStudioAcceptance" / "便携包 验收"
    parent.mkdir(parents=True, exist_ok=True)
    fixture = Path(tempfile.mkdtemp(prefix="windows-", dir=parent))
    copied = fixture / "应用 程序"
    shutil.copytree(bundle, copied)
    python = copied / "resources" / "python" / "python.exe"
    env = execution_environment()
    env["PYTHONPATH"] = str(fixture / "untrusted-shadow")
    profile = fixture / "本机 状态"
    seed = r'''
import json,sys
from contextlib import closing
from pathlib import Path
from agent_platform.cli import fixture
from agent_platform.storage import Store
from agent_platform.application import ApplicationService
from agent_platform.contracts import BACKEND_EXAMPLE
from agent_platform.runtime import Harness
from agent_platform.models import ScriptedAdapter
assert sys.flags.isolated
resources=Path(sys.executable).parents[1]
assert all(Path(p).resolve().is_relative_to(resources) for p in sys.path)
profile=Path(sys.argv[1]); repo=profile.parent/'可信 中文仓库'
fixture(repo)
with closing(Store(profile/'state')) as store:
 app=ApplicationService(store)
 project=app.register_project(repo,'便携包中文验收','register')['project_id']
 architect=app.agents(project)[0]
 message=app.send(project,architect['conversation_id'],'这条消息来自便携包内置后端，关闭重开后应保持。','seed-message')
 agent=store.create_agent(project,{**BACKEND_EXAMPLE,'name':'便携包验收工程师'},'engineer')
 harness=Harness(store)
 task=harness.create_task(project,agent,'修复加法并复验',[sys.executable,'-B','-m','unittest'],'task',['calculator.py'])
 run=harness.start(task,'fake')
 result=harness.execute(run,ScriptedAdapter())
 assert result['run_state']=='completed', result
 assert store.get('tasks',task)['state']=='verifying'
 assert (repo/'calculator.py').read_text().endswith('return a - b\n')
 assert store.db.execute('PRAGMA foreign_key_check').fetchall()==[]
 print(json.dumps({'project_id':project,'architect_id':architect['id'],'conversation_id':architect['conversation_id'],
  'message_id':message['id'],'run_id':run,'task_id':task,'run_state':result['run_state'],'task_state':'verifying',
  'python_executable':sys.executable,'module_path':__import__('agent_platform').__file__,'isolated':bool(sys.flags.isolated)}))
'''
    result = subprocess.run([str(python), "-I", "-B", "-c", seed, str(profile)], cwd=fixture, env=env,
                            capture_output=True, text=True, encoding="utf-8", timeout=90)
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "backend.log").write_text(result.stdout + result.stderr, encoding="utf-8")
    if result.returncode:
        raise RuntimeError("Bundled runtime fixture failed; see backend.log")
    data = json.loads(result.stdout.strip())
    report = {"ok": True, "source_bundle": str(bundle), "relocated_bundle": str(copied), "profile": str(profile),
              "manifest_files_verified": len(manifest["files"]), "system_python_absent_from_path": True,
              "source_paths_not_used_by_bundled_python": True, "provider_calls": 0, "backend": data,
              "native_window_verified": False, "native_restart_verified": False}
    if launch:
        report["native_pid"] = launch_app(copied, profile)
    (evidence / "verification.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--launch", action="store_true")
    parser.add_argument("--reopen", action="store_true", help="Reopen the existing evidence profile without reseeding")
    args = parser.parse_args()
    if args.reopen:
        file = args.evidence.resolve() / "verification.json"
        report = json.loads(file.read_text(encoding="utf-8"))
        report["reopened_pid"] = launch_app(Path(report["relocated_bundle"]), Path(report["profile"]))
        file.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(json.dumps({"ok": True, "reopened_pid": report["reopened_pid"]}))
    else:
        verify(args.bundle.resolve(), args.evidence.resolve(), args.launch)
