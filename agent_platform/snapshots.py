"""Portable state snapshots: SQLite, Git history and exact task file contents."""

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
from types import SimpleNamespace
from pathlib import Path, PurePosixPath

from .contracts import PlatformError, canonical
from .runtime import Harness, project_lock, task_lock
from .integration import DeliveryService
from .native import is_link
from .storage import Store, now
from .workspace import git, inspect_repo, manifest
from .artifacts import ArtifactStore


def fail(message):
    raise PlatformError("SNAPSHOT_INVALID", message)


def component(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{32}", value) is None:
        fail("项目或 Run ID 不合法")
    return value


def inside(root, relative):
    path = PurePosixPath(relative)
    if not relative or path.is_absolute() or ".." in path.parts or "\\" in relative:
        fail("备份包含越界路径")
    result = root.joinpath(*path.parts)
    if not result.resolve().is_relative_to(root.resolve()):
        fail("备份路径逃逸目录")
    return result


def inventory(root, exclude_metadata=True):
    result = {}
    size = 0
    for folder, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(folder) / name
            if is_link(path):
                fail("首版可移植备份不接受符号链接")
        for name in files:
            path = Path(folder) / name
            relative = path.relative_to(root).as_posix()
            if exclude_metadata and relative in {"manifest.json", "manifest.sha256"}:
                continue
            if not stat.S_ISREG(path.stat().st_mode):
                fail("备份包含非普通文件")
            length = path.stat().st_size
            size += length
            if size > 512_000_000 or len(result) >= 10000:
                fail("备份超出首版 512MB/10000 文件上限")
            checksum = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(65536), b""):
                    checksum.update(block)
            result[relative] = {"sha256": checksum.hexdigest(), "size": length,
                                "mode": path.stat().st_mode & 0o777}
    return result


def copy_workspace(source, target):
    # Git metadata is reconstructed from self-contained bundles, never copied as pointers.
    for folder, dirs, files in os.walk(source, followlinks=False):
        for name in dirs + files:
            if is_link(Path(folder) / name):
                fail("工作区含符号链接，停止以免产生不可移植备份")
        dirs[:] = [d for d in dirs if d not in {".git", "__pycache__", "node_modules", ".venv"}]
        destination = target / Path(folder).relative_to(source)
        destination.mkdir(parents=True, exist_ok=True)
        for name in files:
            if Path(folder) == source and name == ".git":
                continue
            path = Path(folder) / name
            if not stat.S_ISREG(path.stat().st_mode):
                fail("工作区含非普通文件")
            shutil.copy2(path, destination / name)


def abandoned_preparation(db, run_id):
    run = db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
    rows = db.execute("SELECT payload FROM events WHERE run_id=? AND type='run.preparation.abandoned'", (run_id,)).fetchall()
    if not rows:
        return False
    if (len(rows) != 1 or run['state'] != 'cancelled' or run['steps'] != 0 or
            run['expected_manifest'] != '{}' or run['transcript'] != '[]' or
            db.execute('SELECT 1 FROM operations WHERE run_id=?', (run_id,)).fetchone() or
            db.execute('SELECT 1 FROM deliveries WHERE run_id=?', (run_id,)).fetchone() or
            db.execute("SELECT 1 FROM events WHERE run_id=? AND type IN ('workspace.created','model.turn.completed','tool.requested')", (run_id,)).fetchone()):
        fail('放弃准备的记录与已执行事实不一致')
    payload = json.loads(rows[0][0])
    if payload.get('run_id') != run_id or payload.get('processes_stopped') is not True:
        fail('放弃准备缺少明确核对记录')
    return True


def reserve(path):
    if path.exists() or path.is_symlink():
        raise PlatformError("TARGET_EXISTS", "目标目录已存在，不覆盖")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.mkdir(mode=0o700)


def remove_reserved_tree(path):
    # Roll back only the new directory reserved by this operation. Windows Git
    # objects may be read-only; never change permissions through a reparse point.
    root = path.resolve(strict=True)
    if is_link(path):
        fail("清理目标已变为链接，不自动删除")
    def retry(function, name, error):
        item = Path(name)
        if (os.name != "nt" or not isinstance(error[1], PermissionError) or is_link(item)
                or not item.resolve().is_relative_to(root)):
            raise error[1]
        item.chmod(item.stat().st_mode | stat.S_IWRITE)
        function(name)
    shutil.rmtree(root, onerror=retry)


class SnapshotService:
    def __init__(self, store):
        self.store = store

    def create(self, destination):
        target = Path(destination).absolute()
        if target.resolve().is_relative_to(self.store.root):
            fail("备份不能放在被备份的 state 目录内")
        # BEGIN IMMEDIATE prevents new writers; nonblocking task locks reject active tools.
        with self.store.transaction(), contextlib.ExitStack() as locks:
            from .chat import conversation_lock
            for conversation in self.store.db.execute("SELECT id FROM conversations ORDER BY id").fetchall():
                locks.enter_context(conversation_lock(self.store, conversation["id"]))
            if self.store.db.execute("SELECT 1 FROM chat_turns WHERE state='running'").fetchone():
                fail("仍有中断后未核对的模型回复，请先核对回复状态")
            for project in self.store.db.execute("SELECT id FROM projects ORDER BY id").fetchall():
                locks.enter_context(project_lock(self.store, project["id"]))
            tasks = self.store.db.execute("SELECT id FROM tasks ORDER BY id").fetchall()
            for task in tasks:
                locks.enter_context(task_lock(self.store, task["id"]))
            unknown = self.store.db.execute("SELECT 1 FROM operations WHERE "
                "(name='test_run' AND status IN ('executing','unknown')) OR "
                "(name='integration_test' AND status IN ('prepared','executing','unknown'))").fetchone()
            if unknown:
                fail("仍有结果未知的测试，先核对残留进程，不生成可继续执行的备份")
            if self.store.db.execute("SELECT 1 FROM deliveries WHERE status IN ('prepared','executing')").fetchone():
                fail("仍有未核对的提交或集成，先 delivery-resume 核对，再创建完整备份")
            from .evaluation import EvaluationService
            evaluations = EvaluationService(self.store)
            for item in self.store.db.execute('SELECT id,project_id,run_id FROM evaluation_requests').fetchall():
                _, result = evaluations._load(item['project_id'], item['id'])
                if result is None and evaluations._event(item['run_id'], 'evaluation.started', item['id']):
                    fail('仍有结果未知的独立评价，请确认进程停止并核对后备份')
            for delivery in self.store.db.execute("SELECT id FROM deliveries").fetchall():
                DeliveryService(self.store)._load(delivery["id"])
            from .integration_queue import IntegrationCoordinator
            coordinator = IntegrationCoordinator(self.store)
            for item in self.store.db.execute('SELECT id,project_id FROM integration_requests').fetchall():
                coordinator._view(coordinator._load(item['project_id'], item['id']))
            projects = self.store.db.execute("SELECT * FROM projects ORDER BY id").fetchall()
            runs = self.store.db.execute("SELECT * FROM runs ORDER BY id").fetchall()
            for run in runs:
                component(run["id"])
                workspace = Path(run["workspace"])
                if target.resolve().is_relative_to(workspace.resolve()):
                    fail("备份目标不能位于任务工作区")
                Harness(self.store)._verify_checkpoint(run["id"])
            self.store.artifacts.verify_business_references()
            reserve(target)
            try:
                pins = self.store.artifacts.pins()
                backups = self.store.artifacts.migration_backups()
                metadata = {"version": 2, "created_at": now(), "source_state": str(self.store.root),
                            "projects": [], "runs": [], "artifacts": self.store.artifacts.references(),
                            "artifact_pins": pins, "migration_backups": backups,
                            "retained_artifacts": self.store.artifacts.retained_references((*pins, *backups))}
                for reference in (*metadata['artifacts'], *metadata['retained_artifacts']):
                    content = self.store.artifacts._read(self.store.artifacts._path(reference['sha256']),
                                                         reference['sha256'], reference['size_bytes'])
                    item = inside(target, reference['storage_ref'])
                    if not item.exists():
                        item.parent.mkdir(parents=True, exist_ok=True)
                        item.write_bytes(content)
                for pin in (*pins, *backups):
                    item = inside(target, pin['path'])
                    item.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(inside(self.store.root, pin['path']), item)
                # A separate reader is essential: backing up a connection holding a write
                # transaction would wait on itself. Our writer lock freezes committed state.
                reader = sqlite3.connect((self.store.root / "state.sqlite").as_uri() + "?mode=ro", uri=True)
                output = sqlite3.connect(target / "state.sqlite")
                try:
                    reader.backup(output)
                finally:
                    output.close()
                    reader.close()
                (target / "git").mkdir()
                for project in projects:
                    key = component(project["id"])
                    repo = Path(project["repo_path"])
                    head = inspect_repo(repo)
                    if any(line.startswith("160000 ") for line in git(repo, "ls-files", "--stage").splitlines()):
                        fail("首版备份不支持带 submodule 的项目")
                    bundle = f"git/project-{key}.bundle"
                    git(repo, "bundle", "create", str(target / bundle), "--all", "HEAD")
                    if inspect_repo(repo) != head:
                        fail("备份期间项目 HEAD 发生变化")
                    metadata["projects"].append({"id": key, "head": head, "bundle": bundle})
                for run in runs:
                    key = component(run["id"])
                    source = Path(run["workspace"])
                    if abandoned_preparation(self.store.db, key):
                        if is_link(source) or source.exists() and not source.is_dir():
                            fail('准备现场不是普通目录')
                        present = source.exists()
                        files = f'files/{key}' if present else None
                        before = inventory(source, exclude_metadata=False) if present else {}
                        if present:
                            shutil.copytree(source, target / files)
                            if before != inventory(source, exclude_metadata=False) or before != inventory(target / files, exclude_metadata=False):
                                fail('复制准备现场期间文件发生变化')
                        metadata['runs'].append({'id': key, 'kind': 'abandoned_preparation', 'present': present,
                                                 'files': files, 'inventory': before})
                        continue
                    before = manifest(source)
                    bundle = f"git/run-{key}.bundle"
                    git(source, "bundle", "create", str(target / bundle), "HEAD")
                    files = f"files/{key}"
                    copy_workspace(source, target / files)
                    after = manifest(source)
                    if before != after:
                        fail("备份期间工作区发生变化，请停止外部修改后重试")
                    copied = {name: {"sha256": value["sha256"], "mode": value["mode"]}
                              for name, value in inventory(target / files, exclude_metadata=False).items()}
                    if copied != before["files"]:
                        fail("复制结果与工作区文件清单不一致")
                    metadata["runs"].append({"id": key, "head": before["head"],
                                             "bundle": bundle, "files": files, "manifest": before})
                metadata["inventory"] = inventory(target)
                data = canonical(metadata).encode()
                (target / "manifest.json").write_bytes(data)
                (target / "manifest.sha256").write_text(hashlib.sha256(data).hexdigest())
                self.verify(target)
            except BaseException:
                remove_reserved_tree(target)
                raise
        return {"snapshot": str(target.resolve()), "projects": len(projects), "runs": len(runs),
                "includes_worktrees": True, "includes_app_credentials": False}

    @staticmethod
    def verify(directory):
        root = Path(directory).resolve(strict=True)
        if (root / "manifest.json").is_symlink() or (root / "manifest.sha256").is_symlink():
            fail("清单不能是符号链接")
        data = (root / "manifest.json").read_bytes()
        if len(data) > 5_000_000:
            fail("清单过大")
        if hashlib.sha256(data).hexdigest() != (root / "manifest.sha256").read_text().strip():
            fail("清单校验和不匹配")
        metadata = json.loads(data)
        if not isinstance(metadata, dict) or metadata.get("version") not in {1, 2} or not isinstance(metadata.get("inventory"), dict):
            fail("备份格式版本不支持")
        for category in ("projects", "runs"):
            if not isinstance(metadata.get(category), list):
                fail("备份项目/Run 清单无效")
            for entry in metadata[category]:
                if not isinstance(entry, dict):
                    fail("备份条目不是对象")
                key = component(entry.get("id"))
                if category == 'runs' and entry.get('kind') == 'abandoned_preparation':
                    if (type(entry.get('present')) is not bool or not isinstance(entry.get('inventory'), dict) or
                            entry.get('files') != (f'files/{key}' if entry['present'] else None)):
                        fail('放弃准备的现场清单无效')
                    if entry['present']:
                        directory = inside(root, entry['files'])
                        if is_link(directory) or not directory.is_dir() or inventory(directory, exclude_metadata=False) != entry['inventory']:
                            fail('准备现场与清单不一致')
                    elif entry['inventory']:
                        fail('缺失的准备目录不能声明文件')
                    continue
                if not isinstance(entry.get("head"), str) or re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", entry["head"]) is None:
                    fail("Git 提交标识无效")
                prefix = "project" if category == "projects" else "run"
                if entry.get("bundle") != f"git/{prefix}-{key}.bundle":
                    fail("Git bundle 路径无效")
                if category == "runs" and (entry.get("files") != f"files/{key}" or not isinstance(entry.get("manifest"), dict)):
                    fail("工作区清单无效")
        for relative in metadata["inventory"]:
            inside(root, relative)
        if inventory(root) != metadata["inventory"]:
            fail("备份文件缺失、内容/权限改变或出现额外文件")
        try:
            SnapshotService._verify_objects(root, metadata)
        except sqlite3.Error:
            fail('备份数据库格式或证据元数据无效')
        return metadata

    @staticmethod
    def _verify_objects(root, metadata):
        # The package database is a closed SQLite backup. Immutable reads avoid
        # creating WAL/SHM sidecars inside the checksum-protected package.
        with contextlib.closing(sqlite3.connect((root / 'state.sqlite').as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
            db.row_factory = sqlite3.Row
            for record in metadata['runs']:
                abandoned = abandoned_preparation(db, record['id'])
                if abandoned != (record.get('kind') == 'abandoned_preparation'):
                    fail('准备现场类型与数据库事实不一致')
            objects = ArtifactStore(SimpleNamespace(root=root, db=db))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='integration_requests'").fetchone():
                from .integration_queue import IntegrationCoordinator
                coordinator = IntegrationCoordinator(SimpleNamespace(root=root, db=db, artifacts=objects))
                for item in db.execute('SELECT id,project_id FROM integration_requests').fetchall():
                    coordinator._load(item['project_id'], item['id'])
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='artifacts'").fetchone()
            references = objects.references() if exists else []
            pins = objects.pins()
            backups = objects.migration_backups()
            retained = objects.retained_references((*pins, *backups)) if exists else []
            if metadata['version'] == 1:
                if references or pins:
                    fail('旧版快照不能包含缺少对象清单的外置引用')
            elif not isinstance(metadata.get('artifacts'), list) or references != metadata['artifacts']:
                fail('备份证据对象清单与数据库不一致')
            if pins != metadata.get('artifact_pins', []) or retained != metadata.get('retained_artifacts', []):
                fail('备份证据保留关系与快照清单不一致')
            if backups != metadata.get('migration_backups', []):
                fail('受管迁移备份与快照清单不一致')
            declared = {name for name in metadata['inventory'] if name.startswith('artifacts/')}
            if declared != ({reference['storage_ref'] for reference in (*references, *retained)} | {pin['path'] for pin in pins}):
                fail('备份证据对象缺失或存在未声明对象')
            for reference in references:
                objects.read(reference['project_id'], reference)
            if exists:
                objects.verify_business_references()
    @classmethod
    def restore(cls, directory, destination):
        source = Path(directory).resolve(strict=True)
        metadata = cls.verify(source)
        target = Path(destination).absolute()
        if target.resolve().is_relative_to(source):
            fail("恢复目录不能位于备份内")
        reserve(target)
        restored = None
        try:
            shutil.copyfile(source / "state.sqlite", target / "state.sqlite")
            for reference in (*metadata.get('artifacts', []), *metadata.get('retained_artifacts', [])):
                item = inside(target, reference['storage_ref'])
                if not item.exists():
                    item.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(inside(source, reference['storage_ref']), item)
            for pin in (*metadata.get('artifact_pins', []), *metadata.get('migration_backups', [])):
                item = inside(target, pin['path'])
                item.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(inside(source, pin['path']), item)
            restored = Store(target)
            for reference in restored.artifacts.references():
                restored.artifacts.read(reference['project_id'], reference)
            if restored.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                fail("备份数据库完整性检查失败")
            projects = {r["id"]: r for r in restored.db.execute("SELECT * FROM projects")}
            runs = {r["id"]: r for r in restored.db.execute("SELECT * FROM runs")}
            if set(projects) != {component(p["id"]) for p in metadata["projects"]} or len(projects) != len(metadata["projects"]):
                fail("项目清单与数据库不一致")
            if set(runs) != {component(r["id"]) for r in metadata["runs"]} or len(runs) != len(metadata["runs"]):
                fail("Run 清单与数据库不一致")
            for key in runs:
                Harness(restored)._verify_checkpoint(key)
            with restored.transaction():
                for project in metadata["projects"]:
                    key = project["id"]
                    repo = target / "repositories" / key
                    repo.parent.mkdir(exist_ok=True)
                    git(target, "clone", "--no-checkout", str(inside(source, project["bundle"])), str(repo))
                    git(repo, "remote", "remove", "origin")
                    git(repo, "checkout", "--detach", project["head"])
                    # Removing origin drops remote branch refs. Restore every named
                    # source branch explicitly so approved integration targets survive.
                    git(repo, "fetch", "--no-tags", str(inside(source, project["bundle"])), "refs/heads/*:refs/heads/*")
                    restored.db.execute("UPDATE projects SET repo_path=? WHERE id=?", (str(repo), key))
                for record in metadata["runs"]:
                    key = record["id"]
                    run = runs[key]
                    task = restored.get("tasks", run["task_id"])
                    repo = Path(restored.get("projects", task["project_id"])["repo_path"])
                    if record.get('kind') == 'abandoned_preparation':
                        workspace = target / 'worktrees' / key
                        if record['present']:
                            workspace.parent.mkdir(exist_ok=True)
                            shutil.copytree(inside(source, record['files']), workspace)
                            if inventory(workspace, exclude_metadata=False) != record['inventory']:
                                fail('恢复的准备现场与清单不一致')
                        restored.db.execute('UPDATE runs SET workspace=? WHERE id=?', (str(workspace), key))
                        restored.event(key, 'workspace.relocated', {'from': run['workspace'], 'to': str(workspace),
                            'snapshot': str(source), 'snapshot_hash': (source / 'manifest.sha256').read_text().strip()})
                        restored.checkpoint(key)
                        continue
                    git(repo, "fetch", "--no-tags", str(inside(source, record["bundle"])), "HEAD")
                    workspace = target / "worktrees" / key
                    workspace.parent.mkdir(exist_ok=True)
                    git(repo, "worktree", "add", "--detach", str(workspace), record["head"])
                    # Start from an empty task tree so deletions/untracked files restore exactly.
                    for child in workspace.iterdir():
                        if child.name == ".git":
                            continue
                        if child.is_dir() and not child.is_symlink():
                            shutil.rmtree(child)
                        else:
                            child.unlink()
                    copy_workspace(inside(source, record["files"]), workspace)
                    if manifest(workspace) != record["manifest"]:
                        fail("恢复后的 HEAD 或文件清单与备份不一致")
                    restored.db.execute("UPDATE runs SET workspace=? WHERE id=?", (str(workspace), key))
                    restored.event(key, "workspace.relocated", {
                        "from": run["workspace"], "to": str(workspace), "snapshot": str(source),
                        "snapshot_hash": (source / "manifest.sha256").read_text().strip()})
                    # Historical checkpoints stay immutable. A new one captures only relocation.
                    restored.checkpoint(key)
            # The backup may have been changed by an external writer during restoration.
            cls.verify(source)
            return {"state": str(target.resolve()), "projects": len(projects), "runs": len(runs),
                    "credentials_restored": False, "automatic_execution": False}
        except sqlite3.Error:
            if restored is not None:
                restored.close()
                restored = None
            remove_reserved_tree(target)
            fail("备份数据库格式或约束无效")
        except BaseException:
            if restored is not None:
                restored.close()
                restored = None
            remove_reserved_tree(target)
            raise
        finally:
            if restored is not None:
                restored.close()
