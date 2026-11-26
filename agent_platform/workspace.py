"""Git isolates changes. It is deliberately not presented as an OS sandbox."""

import hashlib
import os
import subprocess
import tempfile
import time
from pathlib import Path

from .contracts import PlatformError
from .native import is_link, test_process
from .paths import permitted


def git(repo: Path, *args: str) -> str:
    argv = ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.autocrlf=false", "-C", str(repo), *args]
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        try:
            with test_process(argv, stdout=output, stderr=errors) as process:
                process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            raise PlatformError("GIT_TIMEOUT", "Git 操作超时，所属进程树已停止") from None
        output.seek(0); errors.seek(0)
        if process.returncode:
            raise PlatformError("GIT_ERROR", errors.read(8000).decode("utf-8", errors="replace")[:2000])
        content = output.read(64_000_001)
        if len(content) > 64_000_000:
            raise PlatformError("GIT_OUTPUT_LIMIT", "Git 输出超过上限")
        return content.decode("utf-8").strip()


def inspect_repo(repo: Path) -> str:
    repo = repo.resolve(strict=True)
    top = Path(git(repo, "rev-parse", "--show-toplevel")).resolve()
    if repo != top:
        raise PlatformError("VALIDATION_ERROR", "请选择 Git 仓库根目录")
    return git(repo, "rev-parse", "HEAD")


def create_worktree(repo: Path, target: Path, key: str, base_head=None) -> str:
    current = inspect_repo(repo)
    head = current if base_head is None else base_head
    target.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-b", f"agent/{key}", str(target), head)
    return head


def file_inventory(root: Path) -> dict:
    files = {}
    total = 0
    for folder, dirs, names in os.walk(root, followlinks=False):
        for directory in dirs:
            path = Path(folder) / directory
            if is_link(path):
                files[path.relative_to(root).as_posix()] = {"symlink": os.readlink(path)}
        dirs[:] = sorted(d for d in dirs if d not in {".git", "__pycache__", "node_modules", ".venv"}
                         and not is_link(Path(folder) / d))
        for name in sorted(names):
            path = Path(folder) / name
            rel = path.relative_to(root).as_posix()
            if rel == ".git":
                continue
            if is_link(path):
                files[rel] = {"symlink": os.readlink(path)}
                continue
            if path.stat().st_size > 2_000_000:
                raise PlatformError("WORKSPACE_LIMIT", "最小 Harness 不处理超过 2MB 的文件")
            data = path.read_bytes()
            total += len(data)
            if total > 20_000_000 or len(files) >= 1000:
                raise PlatformError("WORKSPACE_LIMIT", "工作区超过最小 Harness 文件预算")
            files[rel] = {"sha256": hashlib.sha256(data).hexdigest(),
                          "mode": path.stat().st_mode & 0o777}
    return files


def manifest(root: Path) -> dict:
    files = file_inventory(root)
    return {"head": git(root, "rev-parse", "HEAD"), "files": files}


def run_tests(root: Path, argv: list[str], timeout: float = 30, *, stop_check=None) -> dict:
    # Only a user-approved argv is accepted, never a model-provided command string.
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "PYTHONIOENCODING": "utf-8"})
    with tempfile.TemporaryFile() as output:
        with test_process(argv, cwd=root, env=env, stdout=output, stderr=subprocess.STDOUT) as proc:
            deadline = time.monotonic() + timeout
            timed_out = False
            truncated = False
            interrupted = False
            while proc.poll() is None:
                if stop_check:
                    try:
                        stop_check()
                    except PlatformError as error:
                        if error.code not in {"RUN_PAUSED", "RUN_CANCELLED"}:
                            raise
                        interrupted = True
                        break
                timed_out = time.monotonic() >= deadline
                truncated = output.tell() > 1_000_000
                if timed_out or truncated:
                    break
                try:
                    proc.wait(timeout=0.02)
                except subprocess.TimeoutExpired:
                    pass
        # The process tree is stopped before collecting output or permitting recovery.
        output.seek(0)
        captured = output.read(1_000_001)
    result = {"exit_code": proc.returncode, "output": captured[:1_000_000].decode(errors="replace"),
              "timed_out": timed_out, "truncated": truncated or len(captured) > 1_000_000}
    if interrupted:
        result.update(interrupted=True, processes_stopped=True)
    return result
