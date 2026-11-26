"""SQLite owns business state; one transaction per state/event transition."""

import contextlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .contracts import ARCHITECT, PlatformError, canonical, digest, text, validate_profile


def uid() -> str:
    return uuid.uuid4().hex


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, checksum TEXT NOT NULL);
CREATE TABLE projects(id TEXT PRIMARY KEY, repo_path TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL);
CREATE TABLE agents(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 kind TEXT NOT NULL CHECK(kind IN ('architect','specialist')),
 version INTEGER NOT NULL CHECK(version>0), UNIQUE(project_id,id));
CREATE UNIQUE INDEX one_architect ON agents(project_id) WHERE kind='architect';
CREATE TABLE profiles(
 agent_id TEXT NOT NULL REFERENCES agents(id), version INTEGER NOT NULL,
 data TEXT NOT NULL CHECK(json_valid(data)), PRIMARY KEY(agent_id,version));
CREATE TABLE revisions(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 spec TEXT NOT NULL, approved_at TEXT NOT NULL, UNIQUE(project_id,id));
CREATE TABLE tasks(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), agent_id TEXT NOT NULL,
 revision_id TEXT NOT NULL, goal TEXT NOT NULL, test_argv TEXT NOT NULL, write_paths TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('ready','running','paused','blocked','verifying','failed','cancelled')),
 version INTEGER NOT NULL DEFAULT 1 CHECK(version>0), created_at TEXT NOT NULL,
 FOREIGN KEY(project_id,agent_id) REFERENCES agents(project_id,id),
 FOREIGN KEY(project_id,revision_id) REFERENCES revisions(project_id,id));
CREATE TABLE runs(
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
 profile_version INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN
 ('created','running','recovering','paused','completed','failed','cancelled')),
 adapter TEXT NOT NULL, workspace TEXT NOT NULL UNIQUE, base_head TEXT NOT NULL,
 expected_manifest TEXT NOT NULL, transcript TEXT NOT NULL,
 steps INTEGER NOT NULL DEFAULT 0, max_steps INTEGER NOT NULL CHECK(max_steps>0),
 elapsed REAL NOT NULL DEFAULT 0, max_seconds REAL NOT NULL CHECK(max_seconds>0),
 epoch INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE UNIQUE INDEX one_writer ON runs(task_id)
 WHERE state IN ('created','running','recovering','paused');
CREATE TABLE events(
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), sequence INTEGER NOT NULL,
 type TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(run_id,sequence));
CREATE TABLE checkpoints(
 run_id TEXT NOT NULL REFERENCES runs(id), sequence INTEGER NOT NULL,
 event_sequence INTEGER NOT NULL, data TEXT NOT NULL, hash TEXT NOT NULL,
 PRIMARY KEY(run_id,sequence));
CREATE TABLE operations(
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), call_id TEXT NOT NULL,
 name TEXT NOT NULL, args TEXT NOT NULL, args_hash TEXT NOT NULL, epoch INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('prepared','executing','succeeded','failed','denied','unknown')),
 pre_manifest TEXT NOT NULL, result TEXT, UNIQUE(run_id,call_id));
CREATE TABLE receipts(
 request_id TEXT PRIMARY KEY, input_hash TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE task_events(
 task_id TEXT NOT NULL REFERENCES tasks(id), version INTEGER NOT NULL,
 from_state TEXT NOT NULL, to_state TEXT NOT NULL, reason TEXT NOT NULL,
 PRIMARY KEY(task_id,version));
"""

for _table in ("events", "checkpoints", "task_events", "profiles", "revisions"):
    for _action in ("UPDATE", "DELETE"):
        SCHEMA += f"""
CREATE TRIGGER immutable_{_table}_{_action.lower()} BEFORE {_action} ON {_table}
BEGIN SELECT RAISE(ABORT, 'append-only audit record'); END;
"""


MIGRATION_2 = """
CREATE TABLE tasks_v2(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), agent_id TEXT NOT NULL,
 revision_id TEXT NOT NULL, goal TEXT NOT NULL, test_argv TEXT NOT NULL, write_paths TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('ready','running','paused','blocked','verifying','integration','completed','failed','cancelled')),
 version INTEGER NOT NULL DEFAULT 1 CHECK(version>0), created_at TEXT NOT NULL,
 FOREIGN KEY(project_id,agent_id) REFERENCES agents(project_id,id),
 FOREIGN KEY(project_id,revision_id) REFERENCES revisions(project_id,id));
INSERT INTO tasks_v2 SELECT * FROM tasks;
DROP TABLE tasks;
ALTER TABLE tasks_v2 RENAME TO tasks;
CREATE TABLE deliveries(
 id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), project_id TEXT NOT NULL REFERENCES projects(id),
 kind TEXT NOT NULL CHECK(kind IN ('commit','integrate')),
 status TEXT NOT NULL CHECK(status IN ('prepared','executing','completed','blocked')),
 args TEXT NOT NULL CHECK(json_valid(args)), args_hash TEXT NOT NULL,
 result TEXT CHECK(result IS NULL OR json_valid(result)), created_at TEXT NOT NULL);
CREATE UNIQUE INDEX one_pending_delivery ON deliveries(run_id,kind) WHERE status IN ('prepared','executing');
CREATE UNIQUE INDEX one_project_integration ON deliveries(project_id) WHERE kind='integrate' AND status IN ('prepared','executing');
"""


MIGRATION_3 = """
ALTER TABLE projects ADD COLUMN name TEXT NOT NULL DEFAULT '';
ALTER TABLE projects ADD COLUMN version INTEGER NOT NULL DEFAULT 1 CHECK(version>0);
ALTER TABLE agents ADD COLUMN status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','archived'));
CREATE TABLE agent_events(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, agent_id TEXT NOT NULL,
 sequence INTEGER NOT NULL CHECK(sequence>0), type TEXT NOT NULL,
 payload TEXT NOT NULL CHECK(json_valid(payload)), created_at TEXT NOT NULL,
 UNIQUE(agent_id,sequence), FOREIGN KEY(project_id,agent_id) REFERENCES agents(project_id,id));
CREATE TABLE conversations(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, agent_id TEXT NOT NULL UNIQUE,
 created_at TEXT NOT NULL, UNIQUE(project_id,id),
 FOREIGN KEY(project_id,agent_id) REFERENCES agents(project_id,id));
CREATE TABLE messages(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
 sequence INTEGER NOT NULL CHECK(sequence>0), sender TEXT NOT NULL CHECK(sender IN ('user','assistant','system')),
 content TEXT NOT NULL CHECK(length(content)>0), task_id TEXT REFERENCES tasks(id),
 run_id TEXT REFERENCES runs(id), source_event_id TEXT UNIQUE REFERENCES events(id), created_at TEXT NOT NULL,
 UNIQUE(conversation_id,sequence), FOREIGN KEY(project_id,conversation_id) REFERENCES conversations(project_id,id));
CREATE UNIQUE INDEX one_task_message ON messages(task_id) WHERE sender='user' AND task_id IS NOT NULL;
INSERT INTO conversations SELECT lower(hex(randomblob(16))),project_id,id,
 strftime('%Y-%m-%dT%H:%M:%fZ','now') FROM agents;
INSERT INTO agent_events SELECT lower(hex(randomblob(16))),project_id,id,1,'agent.imported',
 json_object('version',version,'kind',kind,'status',status),strftime('%Y-%m-%dT%H:%M:%fZ','now') FROM agents;
INSERT INTO messages
SELECT lower(hex(randomblob(16))),project_id,conversation_id,
 row_number() OVER(PARTITION BY conversation_id ORDER BY created_at,sort_sequence,sort_id),
 sender,content,task_id,run_id,source_event_id,created_at FROM (
 SELECT t.project_id,c.id AS conversation_id,'user' AS sender,t.goal AS content,
 t.id AS task_id,NULL AS run_id,NULL AS source_event_id,t.created_at,0 AS sort_sequence,t.id AS sort_id
 FROM tasks t JOIN conversations c ON c.agent_id=t.agent_id
 UNION ALL
 SELECT t.project_id,c.id,'assistant',json_extract(e.payload,'$.message.content'),
 t.id,r.id,e.id,e.created_at,e.sequence,e.id
 FROM events e JOIN runs r ON r.id=e.run_id JOIN tasks t ON t.id=r.task_id
 JOIN conversations c ON c.agent_id=t.agent_id WHERE e.type='model.turn.completed'
 AND json_type(e.payload,'$.message.content')='text' AND length(json_extract(e.payload,'$.message.content'))>0
);
"""
for _table in ("agent_events", "messages"):
    for _action in ("UPDATE", "DELETE"):
        MIGRATION_3 += f"""
CREATE TRIGGER immutable_{_table}_{_action.lower()} BEFORE {_action} ON {_table}
BEGIN SELECT RAISE(ABORT, 'append-only audit record'); END;
"""


MIGRATION_4 = """
CREATE TABLE model_configs(
 project_id TEXT NOT NULL REFERENCES projects(id), version INTEGER NOT NULL CHECK(version>0),
 provider TEXT NOT NULL CHECK(provider='deepseek'), model TEXT NOT NULL CHECK(length(model)>0),
 credential_ref TEXT NOT NULL CHECK(length(credential_ref)=32 AND credential_ref NOT GLOB '*[^0-9a-f]*'),
 created_at TEXT NOT NULL, PRIMARY KEY(project_id,version));
CREATE TRIGGER immutable_model_configs_update BEFORE UPDATE ON model_configs
BEGIN SELECT RAISE(ABORT, 'append-only model configuration'); END;
CREATE TRIGGER immutable_model_configs_delete BEFORE DELETE ON model_configs
BEGIN SELECT RAISE(ABORT, 'append-only model configuration'); END;
"""


MIGRATION_5 = """
CREATE TABLE chat_turns(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 conversation_id TEXT NOT NULL, agent_id TEXT NOT NULL,
 user_message_id TEXT NOT NULL UNIQUE REFERENCES messages(id), reply_message_id TEXT UNIQUE REFERENCES messages(id),
 profile_version INTEGER NOT NULL, model_config TEXT NOT NULL CHECK(json_valid(model_config)),
 input TEXT NOT NULL CHECK(json_valid(input)), input_hash TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('queued','running','paused','completed','cancelled')),
 attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0), max_attempts INTEGER NOT NULL DEFAULT 3 CHECK(max_attempts>0),
 elapsed REAL NOT NULL DEFAULT 0 CHECK(elapsed>=0), max_seconds REAL NOT NULL DEFAULT 120 CHECK(max_seconds>0),
 stop_requested TEXT CHECK(stop_requested IN ('pause','cancel')),
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 FOREIGN KEY(project_id,conversation_id) REFERENCES conversations(project_id,id),
 FOREIGN KEY(project_id,agent_id) REFERENCES agents(project_id,id),
 FOREIGN KEY(agent_id,profile_version) REFERENCES profiles(agent_id,version),
 CHECK((state='completed')=(reply_message_id IS NOT NULL)));
CREATE UNIQUE INDEX one_active_chat ON chat_turns(conversation_id) WHERE state IN ('queued','running','paused');
CREATE TRIGGER immutable_chat_input BEFORE UPDATE OF project_id,conversation_id,agent_id,user_message_id,
 profile_version,model_config,input,input_hash,max_attempts,max_seconds ON chat_turns
BEGIN SELECT RAISE(ABORT, 'immutable chat request'); END;
CREATE TABLE chat_events(
 id TEXT PRIMARY KEY, turn_id TEXT NOT NULL REFERENCES chat_turns(id), sequence INTEGER NOT NULL,
 type TEXT NOT NULL, payload TEXT NOT NULL CHECK(json_valid(payload)), created_at TEXT NOT NULL,
 UNIQUE(turn_id,sequence));
CREATE TRIGGER immutable_chat_events_update BEFORE UPDATE ON chat_events
BEGIN SELECT RAISE(ABORT, 'append-only chat audit'); END;
CREATE TRIGGER immutable_chat_events_delete BEFORE DELETE ON chat_events
BEGIN SELECT RAISE(ABORT, 'append-only chat audit'); END;
"""


MIGRATION_6 = """
CREATE TABLE project_tool_policies(
 project_id TEXT NOT NULL REFERENCES projects(id), version INTEGER NOT NULL CHECK(version>0),
 data TEXT NOT NULL CHECK(json_valid(data)), created_at TEXT NOT NULL, PRIMARY KEY(project_id,version));
CREATE TABLE agent_tool_policies(
 project_id TEXT NOT NULL, agent_id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0),
 data TEXT NOT NULL CHECK(json_valid(data)), created_at TEXT NOT NULL, PRIMARY KEY(agent_id,version),
 FOREIGN KEY(project_id,agent_id) REFERENCES agents(project_id,id));
CREATE TRIGGER immutable_project_tool_policy_update BEFORE UPDATE ON project_tool_policies
BEGIN SELECT RAISE(ABORT, 'append-only project tool policy'); END;
CREATE TRIGGER immutable_project_tool_policy_delete BEFORE DELETE ON project_tool_policies
BEGIN SELECT RAISE(ABORT, 'append-only project tool policy'); END;
CREATE TRIGGER immutable_agent_tool_policy_update BEFORE UPDATE ON agent_tool_policies
BEGIN SELECT RAISE(ABORT, 'append-only agent tool policy'); END;
CREATE TRIGGER immutable_agent_tool_policy_delete BEFORE DELETE ON agent_tool_policies
BEGIN SELECT RAISE(ABORT, 'append-only agent tool policy'); END;
"""


MIGRATION_7 = """
ALTER TABLE schema_migrations ADD COLUMN applied_at TEXT;
"""


MIGRATION_8 = """
CREATE TABLE artifacts(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), storage_ref TEXT NOT NULL,
 sha256 TEXT NOT NULL CHECK(length(sha256)=64), size_bytes INTEGER NOT NULL CHECK(size_bytes>=0),
 kind TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(project_id,sha256,kind));
CREATE TRIGGER immutable_artifacts_update BEFORE UPDATE ON artifacts
BEGIN SELECT RAISE(ABORT, 'append-only artifact metadata'); END;
CREATE TRIGGER immutable_artifacts_delete BEFORE DELETE ON artifacts
BEGIN SELECT RAISE(ABORT, 'append-only artifact metadata'); END;
"""


MIGRATION_9 = """
CREATE UNIQUE INDEX task_project_identity ON tasks(project_id,id);
CREATE TABLE task_dependencies(
 project_id TEXT NOT NULL, task_id TEXT NOT NULL, depends_on_task_id TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(task_id,depends_on_task_id), CHECK(task_id<>depends_on_task_id),
 FOREIGN KEY(project_id,task_id) REFERENCES tasks(project_id,id),
 FOREIGN KEY(project_id,depends_on_task_id) REFERENCES tasks(project_id,id));
"""


MIGRATION_10 = """
CREATE TABLE task_requirements(
 task_id TEXT PRIMARY KEY REFERENCES tasks(id), data TEXT NOT NULL);
CREATE TABLE dispatch_limits(
 project_id TEXT NOT NULL REFERENCES projects(id), version INTEGER NOT NULL CHECK(version>0),
 max_active INTEGER NOT NULL CHECK(max_active BETWEEN 1 AND 8), created_at TEXT NOT NULL,
 PRIMARY KEY(project_id,version));
CREATE TRIGGER immutable_dispatch_limits_update BEFORE UPDATE ON dispatch_limits
BEGIN SELECT RAISE(ABORT, 'append-only dispatch configuration'); END;
CREATE TRIGGER immutable_dispatch_limits_delete BEFORE DELETE ON dispatch_limits
BEGIN SELECT RAISE(ABORT, 'append-only dispatch configuration'); END;
"""


MIGRATION_11 = """
CREATE UNIQUE INDEX message_project_identity ON messages(project_id,id);
CREATE TABLE discussion_threads(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), task_id TEXT,
 title TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('open','closed')),
 version INTEGER NOT NULL CHECK(version>0), created_at TEXT NOT NULL, UNIQUE(project_id,id),
 FOREIGN KEY(project_id,task_id) REFERENCES tasks(project_id,id));
CREATE TABLE discussion_participants(
 project_id TEXT NOT NULL, thread_id TEXT NOT NULL, agent_id TEXT NOT NULL, profile_version INTEGER NOT NULL,
 PRIMARY KEY(thread_id,agent_id),
 FOREIGN KEY(project_id,thread_id) REFERENCES discussion_threads(project_id,id),
 FOREIGN KEY(project_id,agent_id) REFERENCES agents(project_id,id),
 FOREIGN KEY(agent_id,profile_version) REFERENCES profiles(agent_id,version));
CREATE INDEX discussions_by_member ON discussion_participants(project_id,agent_id,thread_id);
CREATE TABLE discussion_messages(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, thread_id TEXT NOT NULL, sequence INTEGER NOT NULL CHECK(sequence>0),
 sender_agent_id TEXT, profile_version INTEGER, content TEXT, source_message_id TEXT,
 content_hash TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(thread_id,sequence), UNIQUE(thread_id,source_message_id), UNIQUE(project_id,id),
 CHECK((content IS NOT NULL AND source_message_id IS NULL AND sender_agent_id IS NULL AND profile_version IS NULL) OR
       (content IS NULL AND source_message_id IS NOT NULL AND sender_agent_id IS NOT NULL AND profile_version IS NOT NULL)),
 FOREIGN KEY(project_id,thread_id) REFERENCES discussion_threads(project_id,id),
 FOREIGN KEY(thread_id,sender_agent_id) REFERENCES discussion_participants(thread_id,agent_id),
 FOREIGN KEY(sender_agent_id,profile_version) REFERENCES profiles(agent_id,version),
 FOREIGN KEY(project_id,source_message_id) REFERENCES messages(project_id,id));
CREATE TABLE decision_records(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, thread_id TEXT NOT NULL, task_id TEXT, revision_id TEXT,
 supersedes_id TEXT, data TEXT NOT NULL, target_hash TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(project_id,id),
 FOREIGN KEY(project_id,thread_id) REFERENCES discussion_threads(project_id,id),
 FOREIGN KEY(project_id,task_id) REFERENCES tasks(project_id,id),
 FOREIGN KEY(project_id,revision_id) REFERENCES revisions(project_id,id),
 FOREIGN KEY(project_id,supersedes_id) REFERENCES decision_records(project_id,id));
CREATE TABLE decision_resolutions(
 project_id TEXT NOT NULL, decision_id TEXT NOT NULL UNIQUE, action TEXT NOT NULL CHECK(action IN ('approve','reject')),
 decision_by TEXT NOT NULL CHECK(decision_by='user'), project_version_before INTEGER NOT NULL,
 project_version_after INTEGER NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL,
 FOREIGN KEY(project_id,decision_id) REFERENCES decision_records(project_id,id));
CREATE INDEX decisions_by_project ON decision_records(project_id,created_at,id);
"""
for _table in ('discussion_participants', 'discussion_messages', 'decision_records', 'decision_resolutions'):
    for _action in ('UPDATE', 'DELETE'):
        MIGRATION_11 += f"""
CREATE TRIGGER immutable_{_table}_{_action.lower()} BEFORE {_action} ON {_table}
BEGIN SELECT RAISE(ABORT, 'append-only collaboration record'); END;
"""


MIGRATION_12 = """
CREATE UNIQUE INDEX run_task_identity ON runs(task_id,id);
CREATE TABLE integration_requests(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), task_id TEXT NOT NULL, run_id TEXT NOT NULL,
 sequence INTEGER NOT NULL CHECK(sequence>0), target_branch TEXT NOT NULL, candidate_commit TEXT NOT NULL,
 manifest_hash TEXT NOT NULL, task_version INTEGER NOT NULL CHECK(task_version>0), request_hash TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('queued','reviewed','executing','completed','blocked','cancelled')),
 review_hash TEXT, delivery_id TEXT REFERENCES deliveries(id), delivery_request_id TEXT, created_at TEXT NOT NULL,
 UNIQUE(project_id,sequence), UNIQUE(project_id,id),
 FOREIGN KEY(project_id,task_id) REFERENCES tasks(project_id,id),
 FOREIGN KEY(task_id,run_id) REFERENCES runs(task_id,id));
CREATE UNIQUE INDEX one_active_integration_request ON integration_requests(run_id)
 WHERE status IN ('queued','reviewed','executing');
CREATE TABLE integration_queue_events(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, request_id TEXT NOT NULL, sequence INTEGER NOT NULL CHECK(sequence>0),
 payload TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(request_id,sequence),
 FOREIGN KEY(project_id,request_id) REFERENCES integration_requests(project_id,id));
CREATE TRIGGER immutable_integration_request_input BEFORE UPDATE OF project_id,task_id,run_id,sequence,target_branch,
 candidate_commit,manifest_hash,task_version,request_hash,created_at ON integration_requests
BEGIN SELECT RAISE(ABORT, 'immutable integration request'); END;
CREATE TRIGGER immutable_integration_queue_events_update BEFORE UPDATE ON integration_queue_events
BEGIN SELECT RAISE(ABORT, 'append-only integration queue event'); END;
CREATE TRIGGER immutable_integration_queue_events_delete BEFORE DELETE ON integration_queue_events
BEGIN SELECT RAISE(ABORT, 'append-only integration queue event'); END;
"""


MIGRATION_13 = """
CREATE TABLE evaluation_requests(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), run_id TEXT NOT NULL REFERENCES runs(id),
 parent_id TEXT REFERENCES evaluation_records(id), subject_hash TEXT NOT NULL, request_hash TEXT NOT NULL,
 data TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE evaluation_records(
 id TEXT PRIMARY KEY REFERENCES evaluation_requests(id), project_id TEXT NOT NULL REFERENCES projects(id),
 data TEXT NOT NULL, result_hash TEXT NOT NULL, created_at TEXT NOT NULL);
"""
for _table in ('evaluation_requests', 'evaluation_records'):
    for _action in ('UPDATE', 'DELETE'):
        MIGRATION_13 += f"""
CREATE TRIGGER immutable_{_table}_{_action.lower()} BEFORE {_action} ON {_table}
BEGIN SELECT RAISE(ABORT, 'append-only evaluation record'); END;
"""


MIGRATION_14 = """
CREATE TRIGGER immutable_evaluation_requests_insert BEFORE INSERT ON evaluation_requests
WHEN EXISTS(SELECT 1 FROM evaluation_requests WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT, 'append-only evaluation request'); END;
CREATE TRIGGER immutable_evaluation_records_insert BEFORE INSERT ON evaluation_records
WHEN EXISTS(SELECT 1 FROM evaluation_records WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT, 'append-only evaluation record'); END;
"""


MIGRATION_15 = """
CREATE UNIQUE INDEX evaluation_record_project ON evaluation_records(project_id,id);
CREATE TABLE experiences(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), source_evaluation_id TEXT NOT NULL,
 supersedes_id TEXT, revision INTEGER NOT NULL CHECK(revision>0), data TEXT NOT NULL, data_hash TEXT NOT NULL,
 source_hash TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(project_id,id),
 FOREIGN KEY(project_id,source_evaluation_id) REFERENCES evaluation_records(project_id,id),
 FOREIGN KEY(project_id,supersedes_id) REFERENCES experiences(project_id,id));
CREATE TABLE experience_events(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL, experience_id TEXT NOT NULL, sequence INTEGER NOT NULL CHECK(sequence>0),
 kind TEXT NOT NULL, payload TEXT NOT NULL, previous_hash TEXT, hash TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(experience_id,sequence), FOREIGN KEY(project_id,experience_id) REFERENCES experiences(project_id,id));
CREATE TRIGGER immutable_experience_insert BEFORE INSERT ON experiences
WHEN EXISTS(SELECT 1 FROM experiences WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT, 'append-only experience'); END;
CREATE TRIGGER immutable_experience_event_insert BEFORE INSERT ON experience_events
WHEN EXISTS(SELECT 1 FROM experience_events WHERE id=NEW.id OR (experience_id=NEW.experience_id AND sequence=NEW.sequence))
BEGIN SELECT RAISE(ABORT, 'append-only experience event'); END;
"""
for _table in ('experiences', 'experience_events'):
    for _action in ('UPDATE', 'DELETE'):
        MIGRATION_15 += f"""
CREATE TRIGGER immutable_{_table}_{_action.lower()} BEFORE {_action} ON {_table}
BEGIN SELECT RAISE(ABORT, 'append-only learning record'); END;
"""


class Store:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "state.sqlite", isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        try:
            if self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise PlatformError("DATABASE_ERROR", "当前存储无法启用 WAL，请将应用数据放在支持的本机磁盘")
            self.db.execute("PRAGMA synchronous=FULL")
            # Use F_FULLFSYNC where supported (macOS); other VFSes retain their
            # normal FULL synchronization. This does not prove hardware flushes.
            self.db.execute("PRAGMA fullfsync=ON")
            # SQLite requires FK enforcement off outside a transaction when rebuilding
            # a referenced table. The writer lock and explicit FK check cover the swap.
            self.db.execute("PRAGMA foreign_keys=OFF")
            with self.transaction():
                applied = {}
                existing = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='schema_migrations'").fetchone()
                if not existing:
                    self._script(SCHEMA)
                    applied[1] = now()
                    self.db.execute("INSERT INTO schema_migrations(version,checksum) VALUES(1,?)", (digest(SCHEMA),))
                migrations = {1: SCHEMA, 2: MIGRATION_2, 3: MIGRATION_3, 4: MIGRATION_4, 5: MIGRATION_5, 6: MIGRATION_6,
                              7: MIGRATION_7, 8: MIGRATION_8, 9: MIGRATION_9, 10: MIGRATION_10, 11: MIGRATION_11, 12: MIGRATION_12,
                              13: MIGRATION_13, 14: MIGRATION_14, 15: MIGRATION_15}
                rows = self.db.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()
                if ([row["version"] for row in rows] != list(range(1, len(rows) + 1)) or
                        any(row["version"] not in migrations or row["checksum"] != digest(migrations[row["version"]]) for row in rows)):
                    raise PlatformError("MIGRATION_CONFLICT", "数据库迁移版本或校验和不匹配")
                if len(rows) < len(migrations):
                    if existing:
                        self._migration_backup(len(migrations))
                    for version in range(len(rows) + 1, len(migrations) + 1):
                        self._script(migrations[version])
                        applied[version] = now()
                        self.db.execute("INSERT INTO schema_migrations(version,checksum) VALUES(?,?)", (version, digest(migrations[version])))
                # Only this transaction's executions have a known completion time.
                # Existing history stays NULL; no reopen or upgrade fabricates it.
                for version, applied_at in applied.items():
                    self.db.execute("UPDATE schema_migrations SET applied_at=? WHERE version=?", (applied_at, version))
                if self.db.execute("PRAGMA foreign_key_check").fetchone():
                    raise PlatformError("DATABASE_ERROR", "外键检查失败")
            self.db.execute("PRAGMA foreign_keys=ON")
            from .artifacts import ArtifactStore
            self.artifacts = ArtifactStore(self)
        except BaseException:
            self.db.close()
            raise

    def _script(self, source):
        # executescript implicitly commits; execute statements individually instead.
        statement = ""
        for line in source.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                self.db.execute(statement)
                statement = ""
        if statement.strip():
            raise sqlite3.OperationalError("incomplete migration statement")

    def _migration_backup(self, target_version):
        directory = self.root / "migration-backups"
        directory.mkdir(exist_ok=True)
        from .artifacts import ArtifactStore
        ArtifactStore(self).protect_backup()
        reader = sqlite3.connect((self.root / "state.sqlite").as_uri() + "?mode=ro", uri=True)
        backup = sqlite3.connect(directory / f"pre-v{target_version}-{uid()}.sqlite")
        try:
            reader.backup(backup)
        finally:
            backup.close()
            reader.close()

    def close(self):
        self.db.close()

    def save_json(self, run_id, value, kind):
        run = self.get('runs', run_id)
        project = self.get('tasks', run['task_id'])['project_id']
        return self.artifacts.pack(project, kind, value)

    def load_json(self, run_id, content):
        run = self.get('runs', run_id)
        project = self.get('tasks', run['task_id'])['project_id']
        return self.artifacts.unpack(project, content)

    @contextlib.contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def get(self, table: str, key: str):
        if table not in {"projects", "agents", "revisions", "tasks", "runs", "operations"}:
            raise ValueError(table)
        row = self.db.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
        if row is None:
            raise PlatformError("NOT_FOUND", f"{table} 记录不存在")
        return row

    def receipt(self, request_id, value):
        row = self.db.execute("SELECT * FROM receipts WHERE request_id=?", (text(request_id, "request_id"),)).fetchone()
        if row:
            if row["input_hash"] != digest(value):
                raise PlatformError("REQUEST_CONFLICT", "同一 requestId 的参数已改变")
            return row["result"]

    def remember(self, request_id, value, result):
        self.db.execute("INSERT INTO receipts VALUES(?,?,?)", (request_id, digest(value), result))

    def project(self, repo: Path, name=None, request_id=None):
        repo = str(repo.resolve())
        name = text(name if name is not None else Path(repo).name, "name", 100)
        value = {"command": "project.register", "repo": repo, "name": name}
        if request_id is not None:
            request_id = text(request_id, "request_id", 200)
        with self.transaction():
            if request_id is not None:
                previous = self.receipt(request_id, value)
                if previous:
                    return previous
            row = self.db.execute("SELECT id FROM projects WHERE repo_path=?", (repo,)).fetchone()
            if row:
                if request_id is not None:
                    self.remember(request_id, value, row["id"])
                return row["id"]
            key = uid()
            self.db.execute("INSERT INTO projects(id,repo_path,created_at,name) VALUES(?,?,?,?)", (key, repo, now(), name))
            self._agent(key, "architect", validate_profile(ARCHITECT))
            if request_id is not None:
                self.remember(request_id, value, key)
            return key

    def _agent(self, project, kind, profile):
        key = uid()
        self.db.execute("INSERT INTO agents(id,project_id,kind,version) VALUES(?,?,?,1)", (key, project, kind))
        self.db.execute("INSERT INTO profiles VALUES(?,1,?)", (key, canonical(profile)))
        self.db.execute("INSERT INTO conversations VALUES(?,?,?,?)", (uid(), project, key, now()))
        self.agent_event(key, "agent.created", {"version": 1, "kind": kind, "status": "active"})
        return key

    def agent_event(self, agent_id, kind, payload):
        agent = self.get("agents", agent_id)
        sequence = self.db.execute("SELECT coalesce(max(sequence),0)+1 FROM agent_events WHERE agent_id=?", (agent_id,)).fetchone()[0]
        self.db.execute("INSERT INTO agent_events VALUES(?,?,?,?,?,?,?)",
                        (uid(), agent["project_id"], agent_id, sequence, kind, canonical(payload), now()))

    def message(self, project_id, conversation_id, sender, content, *, task_id=None, run_id=None, source_event_id=None):
        key = uid()
        sequence = self.db.execute("SELECT coalesce(max(sequence),0)+1 FROM messages WHERE conversation_id=?", (conversation_id,)).fetchone()[0]
        self.db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (key, project_id, conversation_id, sequence, sender, content, task_id, run_id, source_event_id, now()))
        return key

    def task_message(self, task_id):
        task = self.get("tasks", task_id)
        conversation = self.db.execute("SELECT id FROM conversations WHERE agent_id=?", (task["agent_id"],)).fetchone()[0]
        return self.message(task["project_id"], conversation, "user", task["goal"], task_id=task_id)

    def create_agent(self, project, profile, request_id):
        profile = validate_profile(profile)
        value = {"command": "agent.create", "project": project, "profile": profile}
        with self.transaction():
            self.get("projects", project)
            previous = self.receipt(request_id, value)
            if previous:
                return previous
            key = self._agent(project, "specialist", profile)
            self.remember(request_id, value, key)
            return key

    def transition(self, task_id, state, reason):
        # Caller holds a transaction; only Harness can make these transitions.
        task = self.get("tasks", task_id)
        allowed = {
            "ready": {"running", "cancelled"},
            "running": {"paused", "blocked", "verifying", "failed", "cancelled"},
            "paused": {"ready", "running", "blocked", "cancelled"},
            "blocked": {"ready", "running", "paused", "cancelled"},
            "verifying": {"integration", "ready", "failed", "cancelled"},
            "integration": {"completed", "ready", "failed", "cancelled"},
            "completed": set(), "failed": {"ready", "cancelled"}, "cancelled": set(),
        }
        if state == task["state"]:
            return
        if state not in allowed[task["state"]]:
            raise PlatformError("INVALID_TRANSITION", f"{task['state']} -> {state}")
        version = task["version"] + 1
        cursor = self.db.execute("UPDATE tasks SET state=?,version=? WHERE id=? AND version=?",
                                 (state, version, task_id, task["version"]))
        if cursor.rowcount != 1:
            raise PlatformError("VERSION_CONFLICT", "任务已被其他请求修改")
        self.db.execute("INSERT INTO task_events VALUES(?,?,?,?,?)",
                        (task_id, version, task["state"], state, reason))

    def event(self, run, kind, payload):
        sequence = self.db.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM events WHERE run_id=?", (run,)).fetchone()[0]
        event_id = uid()
        self.db.execute("INSERT INTO events VALUES(?,?,?,?,?,?)",
                        (event_id, run, sequence, kind, self.save_json(run, payload, 'event'), now()))
        if kind == "model.turn.completed":
            from .run_identity import identity
            content = payload["message"].get("content")
            if isinstance(content, str) and content:
                task = self.get("tasks", self.get("runs", run)["task_id"])
                agent_id = identity(self, self.get('runs', run))['agent_id']
                conversation = self.db.execute("SELECT id FROM conversations WHERE agent_id=?", (agent_id,)).fetchone()[0]
                self.message(task["project_id"], conversation, "assistant", content,
                             task_id=task["id"], run_id=run, source_event_id=event_id)
        return sequence

    def checkpoint(self, run):
        data = dict(self.get("runs", run))
        sequence = self.db.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM checkpoints WHERE run_id=?", (run,)).fetchone()[0]
        previous = self.db.execute(
            "SELECT sequence,payload FROM events WHERE run_id=? AND type='run.state.saved' ORDER BY sequence DESC LIMIT 1",
            (run,)).fetchone()
        state = {"schema_version": 1, "data": data, "hash": digest(data),
                 "previous_sequence": previous["sequence"] if previous else None,
                 "previous_hash": digest(self.load_json(run, previous["payload"])) if previous else None}
        state_sequence = self.event(run, "run.state.saved", state)
        water = self.event(run, "checkpoint.created", {
            "sequence": sequence, "state_event_sequence": state_sequence, "state_hash": digest(state)})
        self.db.execute("INSERT INTO checkpoints VALUES(?,?,?,?,?)",
                        (run, sequence, water, self.save_json(run, data, 'checkpoint'), digest(data)))

    def backup(self, target: Path):
        if target.exists():
            raise PlatformError("VALIDATION_ERROR", "备份目标已存在")
        with self.transaction():
            self.artifacts.protect_backup()
            reader = sqlite3.connect((self.root / 'state.sqlite').as_uri() + '?mode=ro', uri=True)
            other = sqlite3.connect(target)
            try:
                reader.backup(other)
            finally:
                other.close()
                reader.close()
