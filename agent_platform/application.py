"""Project-scoped desktop application services, independent of any transport/UI."""

import json
from pathlib import Path

from .contracts import ARCHITECT, PlatformError, canonical, text, validate_profile
from .runtime import Harness, project_lock
from .workspace import inspect_repo


def page(after, limit):
    if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise PlatformError("VALIDATION_ERROR", "分页游标必须非负，每页 1—100 条")


def version(value):
    if type(value) is not int or value < 1:
        raise PlatformError("VALIDATION_ERROR", "需要明确的正整数配置版本")


def architect_profile(profile):
    result = {**profile}
    for field in ("responsibilities", "boundaries"):
        result[field] = list(profile[field])
        for required in ARCHITECT[field]:
            if required not in result[field]:
                result[field].append(required)
    return validate_profile(result)


class ApplicationService:
    def __init__(self, store):
        self.store = store

    def projects(self):
        return [self.project(row["id"]) for row in self.store.db.execute("SELECT id FROM projects ORDER BY created_at,id")]

    def project(self, project_id):
        row = dict(self.store.get("projects", project_id))
        row["name"] = row["name"] or Path(row["repo_path"]).name
        row["agent_count"] = self.store.db.execute("SELECT count(*) FROM agents WHERE project_id=? AND status='active'", (project_id,)).fetchone()[0]
        return row

    def register_project(self, repo, name, request_id):
        repo = Path(repo).resolve()
        inspect_repo(repo)
        key = self.store.project(repo, name=name, request_id=request_id)
        return {"project_id": key}

    def _mutate(self, project_id, request_id, value, action):
        request_id = text(request_id, "request_id", 200)
        with project_lock(self.store, project_id), self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            result = action()
            self.store.remember(request_id, value, canonical(result))
            return result

    def rename_project(self, project_id, name, expected_version, request_id):
        name = text(name, "name", 100)
        version(expected_version)
        value = {"command": "project.rename", "project_id": project_id, "name": name, "expected_version": expected_version}
        def update():
            cursor = self.store.db.execute("UPDATE projects SET name=?,version=version+1 WHERE id=? AND version=?", (name, project_id, expected_version))
            if cursor.rowcount != 1:
                raise PlatformError("VERSION_CONFLICT", "项目已被修改，请刷新后重试")
            return self.project(project_id)
        return self._mutate(project_id, request_id, value, update)

    def _agent(self, project_id, agent_id):
        self.store.get("projects", project_id)
        agent = self.store.get("agents", agent_id)
        if agent["project_id"] != project_id:
            raise PlatformError("FORBIDDEN", "Agent 不属于当前项目")
        return agent

    def agent(self, project_id, agent_id):
        result = dict(self._agent(project_id, agent_id))
        profile = self.store.db.execute("SELECT data FROM profiles WHERE agent_id=? AND version=?", (agent_id, result["version"])).fetchone()
        result["profile"] = json.loads(profile[0])
        result["conversation_id"] = self.store.db.execute("SELECT id FROM conversations WHERE agent_id=?", (agent_id,)).fetchone()[0]
        return result

    def agents(self, project_id):
        self.store.get("projects", project_id)
        rows = self.store.db.execute("SELECT id FROM agents WHERE project_id=? ORDER BY kind,id", (project_id,)).fetchall()
        return [self.agent(project_id, row["id"]) for row in rows]

    def create_agent(self, project_id, profile, request_id):
        with project_lock(self.store, project_id):
            return {"agent_id": self.store.create_agent(project_id, profile, text(request_id, "request_id", 200))}

    def revise_agent(self, project_id, agent_id, profile, expected_version, request_id):
        self._agent(project_id, agent_id)
        profile = validate_profile(profile)
        version(expected_version)
        value = {"command": "agent.revise", "project_id": project_id, "agent_id": agent_id,
                 "profile": profile, "expected_version": expected_version}
        def revise():
            agent = self._agent(project_id, agent_id)
            if agent["status"] != "active":
                raise PlatformError("INVALID_TRANSITION", "已归档 Agent 的配置为只读")
            if agent["version"] != expected_version:
                raise PlatformError("VERSION_CONFLICT", "Agent 配置已改变，请刷新")
            applied = architect_profile(profile) if agent["kind"] == "architect" else profile
            updated = expected_version + 1
            self.store.db.execute("INSERT INTO profiles VALUES(?,?,?)", (agent_id, updated, canonical(applied)))
            self.store.db.execute("UPDATE agents SET version=? WHERE id=? AND version=?", (updated, agent_id, expected_version))
            self.store.agent_event(agent_id, "agent.revised", {"version": updated, "previous_version": expected_version})
            return self.agent(project_id, agent_id)
        return self._mutate(project_id, request_id, value, revise)

    def archive_agent(self, project_id, agent_id, expected_version, request_id):
        self._agent(project_id, agent_id)
        version(expected_version)
        value = {"command": "agent.archive", "project_id": project_id, "agent_id": agent_id, "expected_version": expected_version}
        def archive():
            agent = self._agent(project_id, agent_id)
            if agent["kind"] == "architect":
                raise PlatformError("INVALID_TRANSITION", "先交接主架构师职责，不能归档唯一主架构师")
            if agent["status"] != "active":
                raise PlatformError("INVALID_TRANSITION", "Agent 已归档")
            if agent["version"] != expected_version:
                raise PlatformError("VERSION_CONFLICT", "Agent 配置已改变")
            unfinished = self.store.db.execute("SELECT 1 FROM tasks WHERE agent_id=? AND state NOT IN ('completed','failed','cancelled')", (agent_id,)).fetchone()
            active = self.store.db.execute("SELECT 1 FROM runs r JOIN tasks t ON t.id=r.task_id WHERE t.agent_id=? AND r.state IN ('created','running','recovering','paused')", (agent_id,)).fetchone()
            chat = self.store.db.execute("SELECT 1 FROM chat_turns WHERE agent_id=? AND state IN ('queued','running','paused')", (agent_id,)).fetchone()
            if unfinished or active or chat:
                raise PlatformError("AGENT_BUSY", "Agent 仍有未完成任务或未终结运行，先停止或交接")
            self.store.db.execute("UPDATE agents SET status='archived' WHERE id=? AND version=?", (agent_id, expected_version))
            self.store.agent_event(agent_id, "agent.archived", {"version": expected_version})
            return self.agent(project_id, agent_id)
        return self._mutate(project_id, request_id, value, archive)

    def replace_architect(self, project_id, previous_id, successor_id, previous_version, successor_version, request_id):
        self._agent(project_id, previous_id)
        self._agent(project_id, successor_id)
        version(previous_version)
        version(successor_version)
        value = {"command": "agent.replace_architect", "project_id": project_id, "previous_id": previous_id,
                 "successor_id": successor_id, "previous_version": previous_version, "successor_version": successor_version}
        def replace():
            previous = self._agent(project_id, previous_id)
            successor = self._agent(project_id, successor_id)
            if previous["kind"] != "architect" or successor["kind"] != "specialist" or successor["status"] != "active":
                raise PlatformError("INVALID_TRANSITION", "需要当前主架构师和一个活动的专业 Agent 接任")
            if previous["version"] != previous_version or successor["version"] != successor_version:
                raise PlatformError("VERSION_CONFLICT", "交接双方的配置版本已经改变")
            for agent, kind in ((previous, "specialist"), (successor, "architect")):
                profile = self.agent(project_id, agent["id"])["profile"]
                profile = architect_profile(profile) if kind == "architect" else profile
                updated = agent["version"] + 1
                self.store.db.execute("INSERT INTO profiles VALUES(?,?,?)", (agent["id"], updated, canonical(profile)))
                self.store.db.execute("UPDATE agents SET kind=?,version=? WHERE id=? AND version=?", (kind, updated, agent["id"], agent["version"]))
                self.store.agent_event(agent["id"], "agent.role_changed", {"kind": kind, "version": updated,
                    "previous_architect_id": previous_id, "successor_id": successor_id})
            return {"previous": self.agent(project_id, previous_id), "successor": self.agent(project_id, successor_id)}
        return self._mutate(project_id, request_id, value, replace)

    def _conversation(self, project_id, conversation_id):
        self.store.get("projects", project_id)
        row = self.store.db.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        if row is None:
            raise PlatformError("NOT_FOUND", "会话不存在")
        if row["project_id"] != project_id:
            raise PlatformError("FORBIDDEN", "会话不属于当前项目")
        return row

    def history(self, project_id, conversation_id, after=0, limit=50):
        self._conversation(project_id, conversation_id)
        page(after, limit)
        rows = self.store.db.execute("SELECT * FROM messages WHERE conversation_id=? AND sequence>? ORDER BY sequence LIMIT ?",
                                     (conversation_id, after, limit + 1)).fetchall()
        messages = [dict(row) for row in rows[:limit]]
        return {"conversation_id": conversation_id, "messages": messages, "has_more": len(rows) > limit,
                "next_after": messages[-1]["sequence"] if messages else after}

    def send(self, project_id, conversation_id, content, request_id):
        text(content, "content", 10000)  # Preserve user code indentation, while rejecting blank/oversized input.
        request_id = text(request_id, "request_id", 200)
        value = {"command": "conversation.send", "project_id": project_id, "conversation_id": conversation_id, "content": content}
        with self.store.transaction():
            conversation = self._conversation(project_id, conversation_id)
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            if self._agent(project_id, conversation["agent_id"])["status"] != "active":
                raise PlatformError("INVALID_TRANSITION", "已归档 Agent 的会话保留为只读")
            if self.store.db.execute("SELECT 1 FROM chat_turns WHERE conversation_id=? AND state IN ('queued','running','paused')", (conversation_id,)).fetchone():
                raise PlatformError("CHAT_BUSY", "请先继续或取消尚未结束的回复")
            key = self.store.message(project_id, conversation_id, "user", content)
            result = dict(self.store.db.execute("SELECT * FROM messages WHERE id=?", (key,)).fetchone())
            self.store.remember(request_id, value, canonical(result))
            return result

    def tasks(self, project_id, agent_id=None):
        self.store.get("projects", project_id)
        if agent_id is not None:
            self._agent(project_id, agent_id)
        rows = self.store.db.execute("SELECT * FROM tasks WHERE project_id=? AND (? IS NULL OR agent_id=?) ORDER BY created_at,id",
                                     (project_id, agent_id, agent_id)).fetchall()
        result = []
        for row in rows:
            task = dict(row)
            task["test_argv"] = json.loads(task["test_argv"])
            task["write_paths"] = json.loads(task["write_paths"])
            task["runs"] = [dict(run) for run in self.store.db.execute(
                "SELECT id,state,adapter,steps,elapsed,created_at FROM runs WHERE task_id=? ORDER BY created_at,id", (task["id"],))]
            result.append(task)
        return result

    def run(self, project_id, run_id):
        row = self.store.get("runs", run_id)
        if self.store.get("tasks", row["task_id"])["project_id"] != project_id:
            raise PlatformError("FORBIDDEN", "运行不属于当前项目")
        return Harness(self.store).status(run_id)
