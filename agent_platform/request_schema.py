"""Authoritative protocol schemas for IPC, the private gateway and workers.

The build generates TypeScript API/DTO types and isolated Preload validation from
this JSON-compatible document. Domain services still enforce state and ownership.
"""

from .tools import FIELDS as TOOL_FIELDS
from .contracts import MATCH_SKILL_LIMIT, MATCH_DIRECTION_LIMIT


def string(maximum, minimum=1, **extra):
    return {"type": "string", "minLength": minimum, "maxLength": maximum, **extra}


def integer(minimum=0, maximum=9007199254740991):
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


def ref(name):
    return {"$ref": "#/$defs/" + name}


def obj(properties, optional=()):
    return {"type": "object", "properties": properties,
            "required": [name for name in properties if name not in optional], "additionalProperties": False}


def array(items, maximum, minimum=1):
    return {"type": "array", "items": items, "minItems": minimum, "maxItems": maximum}


def choice(*values):
    return {"type": "string", "enum": list(values)}


DEFINITIONS = {
    "Identifier": string(200), "Version": integer(1), "ExpectedVersion": integer(), "Cursor": integer(),
    "Skill": obj({"id": string(100), "name": string(200),
        "parent_id": {"oneOf": [string(100), {"type": "null"}]},
        "expected_level": {"oneOf": [choice("basic", "proficient", "advanced"), {"type": "null"}]}},
        ("parent_id", "expected_level")),
    "Profile": obj({"name": string(100), "direction": string(500), "responsibilities": array(string(4000), 30),
        "boundaries": array(string(4000), 30), "skills": array(ref("Skill"), 100)}),
    "TestArgv": array(string(1000, pattern="^[^\\u0000]+$"), 30),
    "WritePaths": array(string(1000, pattern="^[^\\u0000]+$"), 100),
    "Model": string(100, pattern="^[A-Za-z0-9][A-Za-z0-9._:/-]*$"),
    "Key": string(4096, 0), "Reason": string(2000),
    "Hash": string(64, pattern="^[0-9a-f]{64}$"),
    "CredentialRef": string(32, pattern="^[0-9a-f]{32}$"),
}
BUDGET = {"max_steps": integer(1, 100), "max_seconds": {"type": "number", "minimum": 1, "maximum": 3600},
          "max_context_chars": integer(4000, 1000000), "max_output_tokens": integer(1, 32768)}
DEFINITIONS["RunBudget"] = obj(BUDGET)
DEFINITIONS["BudgetOverrides"] = obj(BUDGET, BUDGET)

DELIVERY = {
    "overview": obj({}), "candidate.review": obj({}),
    "candidate.commit": obj({"review_hash": ref("Hash"), "request_id": ref("Identifier")}),
    "integration.review": obj({"target_branch": string(200)}),
    "integration.apply": obj({"review_hash": ref("Hash"), "request_id": ref("Identifier")}),
    "delivery.resume": obj({"delivery_id": ref("Identifier")}),
    "delivery.abandon": obj({"delivery_id": ref("Identifier"), "request_id": ref("Identifier"),
                             "reason": ref("Reason"), "processes_stopped": {"type": "boolean", "const": True}}),
    'queue.overview': obj({}), 'queue.reconcile': obj({}),
    'queue.request': obj({'target_branch':string(200), 'expected_version':ref('Version'), 'request_id':ref('Identifier')}),
    'queue.review': obj({'queue_id':ref('Identifier')}),
    'queue.apply': obj({'queue_id':ref('Identifier'),'review_hash':ref('Hash'),'request_id':ref('Identifier')}),
    'queue.resume': obj({'queue_id':ref('Identifier'),'request_id':ref('Identifier')}),
    'queue.cancel': obj({'queue_id':ref('Identifier'),'reason':ref('Reason'),'request_id':ref('Identifier')}),
}
DEFINITIONS["DeliveryCommand"] = {"oneOf": [obj({"id": ref("Identifier"), "action": choice(action), "params": params})
                                                     for action, params in DELIVERY.items()]}

IPC = {
    **{name: obj({}) for name in ("projects:list", "projects:add", "agents:list", "runtime:defaults", "models:current", "system:info",
                                 "snapshots:create", "snapshots:verify", "snapshots:restore", "snapshots:open")},
    **{name: obj({"id": ref("Identifier")}) for name in ("projects:open", "runtime:status", "runtime:recovery", "delivery:stop")},
    "projects:rename": obj({"name": string(100), "version": ref("Version"), "requestId": ref("Identifier")}),
    "agents:create": obj({"profile": ref("Profile"), "requestId": ref("Identifier")}),
    "agents:revise": obj({"id": ref("Identifier"), "profile": ref("Profile"), "version": ref("Version"), "requestId": ref("Identifier")}),
    "agents:archive": obj({"id": ref("Identifier"), "version": ref("Version"), "requestId": ref("Identifier")}),
    "agents:replace": obj({"previous": ref("Identifier"), "successor": ref("Identifier"), "previousVersion": ref("Version"),
                            "successorVersion": ref("Version"), "requestId": ref("Identifier")}),
    "conversations:history": obj({"id": ref("Identifier"), "after": ref("Cursor")}),
    "conversations:send": obj({"id": ref("Identifier"), "content": string(10000), "requestId": ref("Identifier")}),
    "tasks:list": obj({"agentId": ref("Identifier")}, ("agentId",)),
    "tasks:create": obj({"agentId": ref("Identifier"), "goal": string(10000), "writePaths": ref("WritePaths"),
                          "testArgv": ref("TestArgv"), "requestId": ref("Identifier")}),
    "tasks:decide": obj({"id": ref("Identifier"), "action": choice("retry", "cancel"), "version": ref("Version"), "requestId": ref("Identifier")}),
    "runtime:start": obj({"taskId": ref("Identifier"), "modelVersion": ref("Version"), "budget": ref("RunBudget"), "requestId": ref("Identifier")}),
    **{name: obj({"id": ref("Identifier"), "requestId": ref("Identifier")}) for name in ("runtime:resume", "chat:resume")},
    **{name: obj({"id": ref("Identifier"), "action": choice("pause", "cancel"), "requestId": ref("Identifier")}) for name in ("runtime:control", "chat:stop")},
    "runtime:events": obj({"id": ref("Identifier"), "after": ref("Cursor")}),
    "runtime:resolve": obj({"id": ref("Identifier"), "operationId": ref("Identifier"), "workspaceHash": ref("Hash"),
        "processesStopped": {"type": "boolean", "const": True}, "reason": ref("Reason"), "requestId": ref("Identifier")}),
    "runtime:bind": obj({"id": ref("Identifier"), "modelVersion": ref("Version"), "requestId": ref("Identifier")}),
    "models:save": obj({"model": ref("Model"), "key": ref("Key"), "version": ref("ExpectedVersion"), "requestId": ref("Identifier")}),
    "models:reconnect": obj({"version": ref("Version"), "key": string(4096)}),
    "models:maintain": obj({"version": ref("Version")}),
    "chat:latest": obj({"conversationId": ref("Identifier")}),
    "chat:start": obj({"messageId": ref("Identifier"), "requestId": ref("Identifier")}),
    "delivery:command": ref("DeliveryCommand"),
}


def scoped(fields=None, optional=()):
    return obj({"project_id": ref("Identifier"), **(fields or {})}, optional)


GATEWAY = {
    "projects.list": obj({}), "projects.get": scoped(),
    "projects.register": obj({"repo": string(2000), "name": string(100), "request_id": ref("Identifier")}),
    "projects.rename": scoped({"name": string(100), "expected_version": ref("Version"), "request_id": ref("Identifier")}),
    "agents.list": scoped(), "agents.get": scoped({"agent_id": ref("Identifier")}),
    "agents.create": scoped({"profile": ref("Profile"), "request_id": ref("Identifier")}),
    "agents.revise": scoped({"agent_id": ref("Identifier"), "profile": ref("Profile"), "expected_version": ref("Version"), "request_id": ref("Identifier")}),
    "agents.archive": scoped({"agent_id": ref("Identifier"), "expected_version": ref("Version"), "request_id": ref("Identifier")}),
    "agents.replace_architect": scoped({"previous_id": ref("Identifier"), "successor_id": ref("Identifier"), "previous_version": ref("Version"),
                                          "successor_version": ref("Version"), "request_id": ref("Identifier")}),
    "conversations.history": scoped({"conversation_id": ref("Identifier"), "after": ref("Cursor"), "limit": integer(1, 100)}, ("after", "limit")),
    "conversations.send": scoped({"conversation_id": ref("Identifier"), "content": string(10000), "request_id": ref("Identifier")}),
    "tasks.list": scoped({"agent_id": {"oneOf": [ref("Identifier"), {"type": "null"}]}}, ("agent_id",)),
    "tasks.create": scoped({"agent_id": ref("Identifier"), "goal": string(10000), "write_paths": ref("WritePaths"), "test_argv": ref("TestArgv"), "request_id": ref("Identifier")}),
    "tasks.decide": scoped({"task_id": ref("Identifier"), "action": choice("retry", "cancel"), "expected_version": ref("Version"), "request_id": ref("Identifier")}),
    "runtime.defaults": scoped(),
    **{name: scoped({"run_id": ref("Identifier")}) for name in ("runtime.status", "runtime.config", "runtime.recovery")},
    "runtime.start": scoped({"task_id": ref("Identifier"), "model_version": ref("Version"), "request_id": ref("Identifier"), "budget": ref("BudgetOverrides")}, ("budget",)),
    "runtime.resume": scoped({"run_id": ref("Identifier"), "request_id": ref("Identifier")}),
    "runtime.control": scoped({"run_id": ref("Identifier"), "action": choice("pause", "cancel"), "request_id": ref("Identifier")}),
    "runtime.settle": scoped({"run_id": ref("Identifier"), "reason": ref("Reason")}, ("reason",)),
    "runtime.bind_model": scoped({"run_id": ref("Identifier"), "model_version": ref("Version"), "request_id": ref("Identifier")}),
    "runtime.events": scoped({"run_id": ref("Identifier"), "after": ref("Cursor"), "limit": integer(1, 100)}, ("after", "limit")),
    "runtime.resolve_test": scoped({"run_id": ref("Identifier"), "operation_id": ref("Identifier"), "expected_workspace_hash": ref("Hash"),
        "processes_stopped": {"type": "boolean", "const": True}, "reason": ref("Reason"), "request_id": ref("Identifier")}),
    "models.current": scoped(), "models.get": scoped({"version": ref("Version")}),
    "models.configure": scoped({"model": ref("Model"), "credential_ref": ref("CredentialRef"), "expected_version": ref("ExpectedVersion"), "request_id": ref("Identifier")}),
    "chat.prepare": scoped({"message_id": ref("Identifier"), "request_id": ref("Identifier")}),
    "chat.status": scoped({"turn_id": ref("Identifier")}), "chat.latest": scoped({"conversation_id": ref("Identifier")}),
    "chat.queue": scoped({"turn_id": ref("Identifier"), "request_id": ref("Identifier")}),
    "chat.stop": scoped({"turn_id": ref("Identifier"), "action": choice("pause", "cancel"), "request_id": ref("Identifier")}),
    "chat.settle": scoped({"turn_id": ref("Identifier"), "reason": ref("Reason")}, ("reason",)),
}
DOCUMENT = {"$schema": "https://json-schema.org/draft/2020-12/schema", "$defs": DEFINITIONS,
            "x-requests": {"ipc": IPC, "gateway": GATEWAY, "delivery": DELIVERY}}


def nullable(schema):
    return {"oneOf": [schema, {"type": "null"}]}


def number(minimum=0, maximum=9007199254740991):
    return {"type": "number", "minimum": minimum, "maximum": maximum}


def mapping(items, maximum=10000):
    return {"type": "object", "properties": {}, "required": [], "additionalProperties": items,
            "maxProperties": maximum, "propertyNames": string(1000)}


BOOL = {"type": "boolean"}
NULL = {"type": "null"}
RUN_STATE = choice("created", "running", "recovering", "paused", "completed", "failed", "cancelled")
TASK_STATE = choice("ready", "running", "paused", "blocked", "verifying", "integration", "completed", "failed", "cancelled")
OP_STATE = choice("prepared", "executing", "succeeded", "failed", "denied", "unknown")
STAMP = string(100)
IDENT = ref("Identifier")
GIT_HASH = string(64, 40, pattern="^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
DEFINITIONS.update({
    "ErrorInfo": obj({"code": string(200), "message": string(2000, 0)}),
    "Project": obj({"id": IDENT, "repo_path": string(32768), "created_at": STAMP,
                    "name": string(100), "version": ref("Version"), "agent_count": integer()}),
    "Agent": obj({"id": IDENT, "project_id": IDENT, "kind": choice("architect", "specialist"),
        "version": ref("Version"), "status": choice("active", "archived"), "profile": ref("Profile"), "conversation_id": IDENT}),
    "Message": obj({"id": IDENT, "project_id": IDENT, "conversation_id": IDENT, "sequence": integer(1),
        "sender": choice("user", "assistant", "system"), "content": string(100000), "created_at": STAMP,
        "task_id": nullable(IDENT), "run_id": nullable(IDENT), "source_event_id": nullable(IDENT)}),
    "TaskRun": obj({"id": IDENT, "state": RUN_STATE, "adapter": choice("fake", "deepseek"),
                    "steps": integer(), "elapsed": number(), "created_at": STAMP}),
    "Task": obj({"id": IDENT, "project_id": IDENT, "agent_id": IDENT, "revision_id": IDENT, "goal": string(10000),
        "test_argv": ref("TestArgv"), "write_paths": ref("WritePaths"), "state": TASK_STATE, "version": ref("Version"),
        "created_at": STAMP, "runs": array(ref("TaskRun"), 10000, 0)}),
    "ModelSnapshot": obj({"project_id": IDENT, "version": ref("Version"), "provider": choice("deepseek"),
                          "model": ref("Model"), "credential_ref": ref("CredentialRef")}),
    "ModelConfig": obj({"configured": BOOL, "version": ref("ExpectedVersion"), "provider": nullable(choice("deepseek")),
        "model": nullable(ref("Model")), "credential_available": BOOL, "encryption_available": BOOL}),
    "RunStatus": obj({"run_id": IDENT, "task_id": IDENT, "run_state": RUN_STATE, "task_state": TASK_STATE,
        "workspace": string(32768), "steps": integer(), "provider": choice("fake", "deepseek"),
        "max_context_chars": BUDGET["max_context_chars"], "max_output_tokens": BUDGET["max_output_tokens"],
        "max_steps": BUDGET["max_steps"], "elapsed": number(), "max_seconds": BUDGET["max_seconds"],
        "control": obj({"pending": BOOL, "action": nullable(choice("pause", "cancel")), "through_sequence": integer()}),
        "execution": obj({"request_id": nullable(IDENT), "pending": BOOL}), "context_rebuilds": integer(),
        "real_model_verified": BOOL, "model_version": nullable(ref("Version"))}),
    "RecoveryOperation": obj({"operation_id": IDENT, "tool": string(200), "status": OP_STATE,
        "before_workspace_hash": ref("Hash"), "workspace_hash": ref("Hash"), "workspace_matches": BOOL}),
    "Recovery": obj({"run_id": IDENT, "run_state": RUN_STATE, "workspace_hash": ref("Hash"),
        "recorded_workspace_hash": ref("Hash"), "workspace_matches": BOOL,
        "operations": array(ref("RecoveryOperation"), 10000, 0), "process_status": choice("not_inferred"), "requires": string(2000)}),
    "TestInterrupted": obj({"ok": {"type": "boolean", "const": False}, "code": choice("TEST_INTERRUPTED"),
        "outcome": choice("unknown"), "exit_code": NULL, "timed_out": BOOL, "processes_stopped": {"type": "boolean", "const": True},
        "source": choice("user"), "reason": ref("Reason"), "workspace_hash": ref("Hash")}),
})
DEFINITIONS["UserMessage"] = obj({**DEFINITIONS["Message"]["properties"], "sender": choice("user")})
DEFINITIONS["PrivateModelConfig"] = {"oneOf": [
    obj({"configured": {"type": "boolean", "const": False}, "project_id": IDENT, "version": integer(0, 0)}),
    obj({"configured": {"type": "boolean", "const": True}, **DEFINITIONS["ModelSnapshot"]["properties"], "created_at": STAMP}),
]}
TEST_SUMMARY = {"exit_code": nullable(integer(-9007199254740991)), "timed_out": BOOL, "interrupted": BOOL,
    "processes_stopped": BOOL, "truncated": BOOL, "code": string(200), "outcome": string(100),
    "output": string(2000, 0), "output_clipped": BOOL}
DEFINITIONS["TestSummary"] = obj(TEST_SUMMARY, TEST_SUMMARY)
DEFINITIONS["TestResult"] = obj({"exit_code": nullable(integer(-9007199254740991)), "timed_out": BOOL,
    "output": string(32000, 0), "truncated": BOOL, "interrupted": BOOL, "processes_stopped": BOOL, "output_clipped": BOOL},
    ("truncated", "interrupted", "processes_stopped", "output_clipped"))
DEFINITIONS["Usage"] = mapping({"oneOf": [integer(), ref("Usage"), NULL]}, 1000)

# Only the public event projection crosses this boundary. Original tool/model
# records remain durable evidence and are not rewritten to fit a view DTO.
RUN_EVENT_DATA = {
    "workspace.created": obj({}), "run.started": obj({}), "checkpoint.recovered": obj({}), "context.rebuilt": obj({}),
    "run.paused": obj({"code": string(200), "message": string(1000, 0)}, ("code", "message")),
    "run.cancelled": obj({"code": string(200), "message": string(1000, 0)}, ("code", "message")),
    "run.completed": obj({"task_state": TASK_STATE}),
    "run.control.requested": obj({"action": choice("pause", "cancel"), "request_id": IDENT}),
    "run.control.applied": obj({"action": choice("pause", "cancel")}),
    "run.execution.requested": obj({"request_id": IDENT}),
    "run.execution.started": obj({"execution_id": IDENT}),
    "run.execution.skipped": obj({"execution_id": IDENT, "code": string(200)}),
    "tool.requested": obj({"operation_id": IDENT, "name": string(200)}),
    "tool.completed": obj({"operation_id": IDENT, "status": OP_STATE, "result": ref("TestSummary")}),
    "tool.denied": obj({"code": string(200)}),
    "model.turn.failed": obj({"code": string(200)}),
    "model.turn.completed": obj({"text": string(4000, 0), "usage": mapping(integer(), 1000)}),
    "verification.completed": obj({"test": ref("TestSummary"), "integration": string(200)}),
    "tool.test.resolved": obj({"operation_id": IDENT, "code": string(200)}),
}
DEFINITIONS["RunEventData"] = obj({**{key: value for schema in RUN_EVENT_DATA.values() for key, value in schema["properties"].items()}},
    {key for schema in RUN_EVENT_DATA.values() for key in schema["properties"]})
DEFINITIONS["RunEvent"] = {"oneOf": [obj({"sequence": integer(1), "type": choice(kind), "created_at": STAMP, "data": data})
                                            for kind, data in RUN_EVENT_DATA.items()]}
CHAT_EVENTS = {
    "chat.prepared": obj({"input_hash": ref("Hash"), "retained_message_ids": array(IDENT, 300), "model_version": ref("Version"), "profile_version": ref("Version")}),
    "chat.stop_requested": obj({"action": choice("pause", "cancel")}),
    "chat.worker_lost": obj({"usage_status": choice("unknown"), "automatic_retry": {"type": "boolean", "const": False}}),
    "chat.queued": obj({}),
    "chat.attempt_started": obj({"input_hash": ref("Hash"), "reserved_seconds": number()}),
    "chat.completed": obj({"reply_message_id": IDENT, "usage": nullable(ref("Usage"))}),
    "chat.cancelled": obj({"code": string(200), "usage": NULL, "usage_status": choice("unknown")}),
    "chat.paused": obj({"code": string(200), "usage": NULL, "usage_status": choice("unknown")}),
    "chat.launch_failed": obj({"code": string(200)}),
}
DEFINITIONS["ChatEvent"] = {"oneOf": [obj({"type": choice(kind), "payload": data}) for kind, data in CHAT_EVENTS.items()]}
DEFINITIONS["ChatTurn"] = obj({"id": IDENT, "project_id": IDENT, "conversation_id": IDENT, "user_message_id": IDENT,
    "reply_message_id": nullable(IDENT), "state": choice("queued", "running", "paused", "completed", "cancelled"),
    "attempts": integer(), "max_attempts": integer(1), "elapsed": number(), "max_seconds": number(1),
    "stop_requested": nullable(choice("pause", "cancel")), "created_at": STAMP, "updated_at": STAMP,
    "model_version": ref("Version"), "last_event": nullable(ref("ChatEvent"))})
DEFINITIONS["Manifest"] = obj({"head": GIT_HASH, "files": mapping({"oneOf": [
    obj({"sha256": ref("Hash"), "mode": integer(0, 511)}), obj({"symlink": string(32768)})]}, 1000)})
DEFINITIONS["DeliveryScope"] = obj({"task_id": IDENT, "task_version": ref("Version"), "revision_id": IDENT,
    "goal": string(10000), "write_paths": ref("WritePaths"), "test_argv": ref("TestArgv"),
    "profile_version": ref("Version"), "profile_hash": ref("Hash")})
REVIEW_COMMON = {"action": choice("candidate.commit"), "run_id": IDENT, "hash": ref("Hash"),
                "diff": string(400000, 0), "scope": ref("DeliveryScope"), "changed_files": array(string(1000), 1000, 0)}
DEFINITIONS["CandidateReview"] = obj(REVIEW_COMMON)
DEFINITIONS["IntegrationReview"] = obj({**REVIEW_COMMON, "action": choice("workspace.integrate"),
    "target_branch": string(200), "target_head": GIT_HASH, "candidate_commit": GIT_HASH, "test": ref("TestSummary")})
DEFINITIONS["DeliveryReview"] = {"oneOf": [ref("CandidateReview"), ref("IntegrationReview")]}
DEFINITIONS["DeliveryRecord"] = obj({"id": IDENT, "kind": choice("commit", "integrate"),
    "status": choice("prepared", "executing", "completed", "blocked"), "review_hash": ref("Hash"),
    "commit": GIT_HASH, "created_at": STAMP, "test": nullable(ref("TestSummary")), "reason": string(2000, 0)})
DEFINITIONS["DeliveryOverview"] = obj({"run_id": IDENT, "task_state": TASK_STATE,
    "deliveries": array(ref("DeliveryRecord"), 10000, 0), "branches": array(string(200), 10000, 0),
    "reviews": obj({"candidate": ref("CandidateReview"), "integration": ref("IntegrationReview")}, ("candidate", "integration"))})
DEFINITIONS["CommitResult"] = obj({"delivery_id": IDENT, "run_id": IDENT, "commit": GIT_HASH, "tree": GIT_HASH, "reconciled": BOOL})
DEFINITIONS["IntegrationEvidence"] = obj({"operation_id": IDENT, "snapshot": ref("Manifest"), "result": ref("TestResult")})
DEFINITIONS["IntegrationResult"] = obj({"delivery_id": IDENT, "run_id": IDENT, "commit": GIT_HASH,
    "parents": array(GIT_HASH, 2, 2), "target_branch": string(200), "test": ref("TestResult"), "evidence": ref("IntegrationEvidence"), "reconciled": BOOL})
DEFINITIONS["AbandonResult"] = obj({"delivery_id": IDENT, "status": choice("blocked"), "reason": ref("Reason"),
    "processes_stopped": {"type": "boolean", "const": True}, "outcome": choice("not_inferred"), "action": choice("abandoned_without_git_changes")})
DELIVERY_RESPONSES = {"overview": ref("DeliveryOverview"), "candidate.review": ref("CandidateReview"),
    "candidate.commit": ref("CommitResult"), "integration.review": ref("IntegrationReview"), "integration.apply": ref("IntegrationResult"),
    "delivery.resume": {"oneOf": [ref("CommitResult"), ref("IntegrationResult")]}, "delivery.abandon": ref("AbandonResult")}
DEFINITIONS["DeliveryValue"] = {"oneOf": [ref(name) for name in ("DeliveryOverview", "CandidateReview", "IntegrationReview", "CommitResult", "IntegrationResult", "AbandonResult")]}
DEFINITIONS['QueueItem'] = obj({'id':IDENT,'task_id':IDENT,'run_id':IDENT,'task_version':ref('Version'),'sequence':integer(1),
    'target_branch':string(200),'candidate_commit':GIT_HASH,'manifest_hash':ref('Hash'),
    'status':choice('queued','reviewed','executing','completed','blocked','cancelled'),
    'review_hash':nullable(ref('Hash')),'delivery_id':nullable(IDENT)})
DEFINITIONS['QueueOverview'] = obj({'project_id':IDENT,'run_id':IDENT,'task_version':ref('Version'),'head_id':nullable(IDENT),
    'items':array(ref('QueueItem'),10000,0),'review':nullable(ref('IntegrationReview'))})
DEFINITIONS['QueueRequested'] = obj({'id':IDENT,'run_id':IDENT,'sequence':integer(1),'status':choice('queued')})
DEFINITIONS['QueueReview'] = obj({'queue_id':IDENT,'review':ref('IntegrationReview')})
DELIVERY_RESPONSES.update({**{name:ref('QueueOverview') for name in ('queue.overview','queue.reconcile')},
    'queue.request':ref('QueueRequested'),'queue.review':ref('QueueReview'),
    **{name:ref('QueueItem') for name in ('queue.apply','queue.resume','queue.cancel')}})
DEFINITIONS['DeliveryValue']['oneOf'].extend(ref(name) for name in ('QueueOverview','QueueRequested','QueueItem','QueueReview'))

GATEWAY_RESPONSES = {
    "projects.list": array(ref("Project"), 10000, 0), "projects.get": ref("Project"), "projects.rename": ref("Project"),
    "projects.register": obj({"project_id": IDENT}), "agents.list": array(ref("Agent"), 10000, 0), "agents.get": ref("Agent"),
    "agents.create": obj({"agent_id": IDENT}), "agents.revise": ref("Agent"), "agents.archive": ref("Agent"),
    "agents.replace_architect": obj({"previous": ref("Agent"), "successor": ref("Agent")}),
    "conversations.history": obj({"conversation_id": IDENT, "messages": array(ref("Message"), 100, 0), "has_more": BOOL, "next_after": integer()}),
    "conversations.send": ref("UserMessage"), "tasks.list": array(ref("Task"), 10000, 0),
    **{name: obj({"task_id": IDENT}) for name in ("tasks.create", "tasks.decide")},
    "runtime.defaults": obj({"test_argv": ref("TestArgv"), "budget": ref("RunBudget")}),
    **{name: ref("RunStatus") for name in ("runtime.status", "runtime.start", "runtime.resume", "runtime.control", "runtime.settle", "runtime.bind_model")},
    "runtime.config": nullable(ref("ModelSnapshot")), "runtime.recovery": ref("Recovery"),
    "runtime.events": obj({"events": array(ref("RunEvent"), 100, 0), "has_more": BOOL, "next_after": integer()}),
    "runtime.resolve_test": obj({"run_id": IDENT, "operation_id": IDENT, "status": choice("failed"), "result": ref("TestInterrupted")}),
    **{name: ref("PrivateModelConfig") for name in ("models.current", "models.get", "models.configure")},
    **{name: ref("ChatTurn") for name in ("chat.prepare", "chat.status", "chat.queue", "chat.stop", "chat.settle")},
    "chat.latest": nullable(ref("ChatTurn")),
}
IPC_TO_GATEWAY = {
    "projects:list": "projects.list", "projects:open": "projects.get", "projects:rename": "projects.rename",
    "agents:list": "agents.list", "agents:create": "agents.create", "agents:revise": "agents.revise", "agents:archive": "agents.archive",
    "agents:replace": "agents.replace_architect", "conversations:history": "conversations.history", "conversations:send": "conversations.send",
    "tasks:list": "tasks.list", "tasks:create": "tasks.create", "tasks:decide": "tasks.decide", "runtime:defaults": "runtime.defaults",
    "runtime:start": "runtime.start", "runtime:resume": "runtime.resume", "runtime:control": "runtime.control", "runtime:status": "runtime.status",
    "runtime:events": "runtime.events", "runtime:recovery": "runtime.recovery", "runtime:resolve": "runtime.resolve_test", "runtime:bind": "runtime.bind_model",
    "chat:latest": "chat.latest", "chat:start": "chat.prepare", "chat:resume": "chat.queue", "chat:stop": "chat.stop",
}
IPC_RESPONSES = {name: GATEWAY_RESPONSES[method] for name, method in IPC_TO_GATEWAY.items()}
DEFINITIONS['SnapshotSummary'] = obj({'path': string(32768), 'projects': integer(), 'runs': integer()})
IPC_RESPONSES.update({f'snapshots:{action}': nullable(ref('SnapshotSummary')) for action in ('create', 'verify', 'restore')})
IPC_RESPONSES['snapshots:open'] = {'type': 'null'}
IPC_RESPONSES.update({"projects:add": nullable(obj({"project_id": IDENT})),
    **{name: ref("ModelConfig") for name in ("models:current", "models:save", "models:reconnect")},
    "models:maintain": obj({"version": ref("Version"), "updated": BOOL}),
    "delivery:command": ref("DeliveryValue"), "delivery:stop": NULL,
    "system:info": obj({"version": string(100), "platform": choice("win32", "darwin", "linux"), "data_path": string(32768)})})


def result_envelope(schema, bridge=False):
    header = {"schema_version": integer(1, 1), "id": IDENT} if bridge else {}
    return {"oneOf": [obj({**header, "ok": {"type": "boolean", "const": True}, "value": schema}),
        obj({**({**header, "id": nullable(IDENT)} if bridge else {}), "ok": {"type": "boolean", "const": False}, "error": ref("ErrorInfo")})]}


MESSAGES = {
    "runtime.event": ref("RunEvent"), "chat.event": ref("ChatEvent"),
    "credential": obj({"api_key": ref("Key")}),
    "bridge.request": {"oneOf": [obj({"schema_version": integer(1, 1), "id": IDENT, "method": choice(method), "params": schema}) for method, schema in GATEWAY.items()]},
    "bridge.error": obj({"schema_version": integer(1, 1), "id": nullable(IDENT), "ok": {"type": "boolean", "const": False}, "error": ref("ErrorInfo")}),
    "delivery.request": {"oneOf": [obj({"project_id": IDENT, "run_id": IDENT, "action": choice(action), "params": schema}) for action, schema in DELIVERY.items()]},
    "delivery.response": result_envelope(ref("DeliveryValue")),
}
for name, key, states in (("run.finished", "run_id", RUN_STATE), ("chat.finished", "turn_id", choice("queued", "running", "paused", "completed", "cancelled"))):
    MESSAGES[name] = {"oneOf": [obj({"type": choice("finished"), "ok": {"type": "boolean", "const": True}, key: IDENT, "state": states}),
        obj({"type": choice("finished"), "ok": {"type": "boolean", "const": False}, key: IDENT, "code": string(200)})]}
DOCUMENT.update({"x-responses": {"ipc": IPC_RESPONSES, "gateway": GATEWAY_RESPONSES, "delivery": DELIVERY_RESPONSES},
    "x-envelopes": {"ipc": {name: result_envelope(schema) for name, schema in IPC_RESPONSES.items()},
                    "gateway": {name: result_envelope(schema, True) for name, schema in GATEWAY_RESPONSES.items()}}, "x-messages": MESSAGES})

# Response paths are tied to the explicitly submitted identity, not just a valid
# shape. Missing nullable replies are allowed only by their response schema.
GATEWAY_BINDINGS = {
    **{name: {"id": "project_id"} for name in ("projects.get", "projects.rename")},
    **{name: {"id": "agent_id", "project_id": "project_id"} for name in ("agents.get", "agents.revise", "agents.archive")},
    "agents.list": {"[].project_id": "project_id"},
    "conversations.history": {"conversation_id": "conversation_id", "messages[].conversation_id": "conversation_id", "messages[].project_id": "project_id"},
    "conversations.send": {"conversation_id": "conversation_id", "project_id": "project_id"},
    "tasks.list": {"[].project_id": "project_id", "[].agent_id": "agent_id"}, "tasks.decide": {"task_id": "task_id"},
    "runtime.start": {"task_id": "task_id"},
    **{name: {"run_id": "run_id"} for name in ("runtime.status", "runtime.resume", "runtime.control", "runtime.settle", "runtime.recovery", "runtime.resolve_test", "runtime.bind_model")},
    "runtime.config": {"project_id": "project_id"},
    **{name: {"project_id": "project_id"} for name in ("models.current", "models.configure")},
    "models.get": {"project_id": "project_id", "version": "version"},
    **{name: {"id": "turn_id", "project_id": "project_id"} for name in ("chat.status", "chat.queue", "chat.stop", "chat.settle")},
    "chat.prepare": {"project_id": "project_id", "user_message_id": "message_id"},
    "chat.latest": {"project_id": "project_id", "conversation_id": "conversation_id"},
}
IPC_BINDINGS = {
    "models:maintain": {"version": "version"},
    "projects:open": {"id": "id"},
    **{name: {"id": "id"} for name in ("agents:revise", "agents:archive")},
    **{name: {"conversation_id": "id"} for name in ("conversations:history", "conversations:send")},
    "tasks:list": {"[].agent_id": "agentId"}, "tasks:decide": {"task_id": "id"}, "runtime:start": {"task_id": "taskId"},
    **{name: {"run_id": "id"} for name in ("runtime:status", "runtime:resume", "runtime:control", "runtime:recovery", "runtime:resolve", "runtime:bind", "delivery:command")},
    "chat:latest": {"conversation_id": "conversationId"}, "chat:start": {"user_message_id": "messageId"},
    **{name: {"id": "id"} for name in ("chat:resume", "chat:stop")},
}
# Abandonment has a delivery identity rather than a run_id in its public result.
IPC_BINDINGS.pop('delivery:command')
DELIVERY_BINDINGS = {name: {"run_id": "run_id"} for name in DELIVERY_RESPONSES if name != 'delivery.abandon'}
DELIVERY_BINDINGS['delivery.resume']['delivery_id'] = 'delivery_id'
DELIVERY_BINDINGS['delivery.abandon'] = {'delivery_id': 'delivery_id'}
DELIVERY_BINDINGS['queue.review'] = {'review.run_id':'run_id','queue_id':'queue_id'}
for _name in ('queue.apply','queue.resume','queue.cancel'):
    DELIVERY_BINDINGS[_name]['id'] = 'queue_id'
DOCUMENT['x-bindings'] = {'gateway': GATEWAY_BINDINGS, 'ipc': IPC_BINDINGS, 'delivery': DELIVERY_BINDINGS}

# Public method names/argument order are part of the same contract. The isolated
# Preload retains the implementation; these descriptors generate its interface.
PUBLIC_API = {
    'projects': {'list': ('projects:list', []), 'add': ('projects:add', []), 'open': ('projects:open', ['id']), 'rename': ('projects:rename', ['name', 'version', 'requestId'])},
    'agents': {'list': ('agents:list', []), 'create': ('agents:create', ['profile', 'requestId']),
        'revise': ('agents:revise', ['id', 'profile', 'version', 'requestId']), 'archive': ('agents:archive', ['id', 'version', 'requestId']),
        'replaceArchitect': ('agents:replace', ['previous', 'successor', 'previousVersion', 'successorVersion', 'requestId'])},
    'conversations': {'history': ('conversations:history', ['id', 'after?']), 'send': ('conversations:send', ['id', 'content', 'requestId'])},
    'tasks': {'list': ('tasks:list', ['agentId?']), 'create': ('tasks:create', ['agentId', 'goal', 'writePaths', 'testArgv', 'requestId']),
              'decide': ('tasks:decide', ['id', 'action', 'version', 'requestId'])},
    'runtime': {'defaults': ('runtime:defaults', []), 'start': ('runtime:start', ['taskId', 'modelVersion', 'budget', 'requestId']),
        'resume': ('runtime:resume', ['id', 'requestId']), 'control': ('runtime:control', ['id', 'action', 'requestId']),
        'status': ('runtime:status', ['id']), 'events': ('runtime:events', ['id', 'after']), 'recovery': ('runtime:recovery', ['id']),
        'resolveTest': ('runtime:resolve', ['id', 'operationId', 'workspaceHash', 'processesStopped', 'reason', 'requestId']),
        'bindModel': ('runtime:bind', ['id', 'modelVersion', 'requestId'])},
    'models': {'current': ('models:current', []), 'save': ('models:save', ['model', 'key', 'version', 'requestId']), 'reconnect': ('models:reconnect', ['version', 'key']), 'maintain': ('models:maintain', ['version'])},
    'delivery': {'command': ('delivery:command', ['id', 'action', 'params']), 'stop': ('delivery:stop', ['id'])},
    'chat': {'latest': ('chat:latest', ['conversationId']), 'start': ('chat:start', ['messageId', 'requestId']), 'resume': ('chat:resume', ['id', 'requestId']), 'stop': ('chat:stop', ['id', 'action', 'requestId'])},
    'system': {'info': ('system:info', [])},
    'snapshots': {action: (f'snapshots:{action}', []) for action in ('create', 'verify', 'restore', 'open')},
}
DOCUMENT['x-api'] = PUBLIC_API

# Policy ceilings do not replace per-task path/command approval or delivery review.
DEFINITIONS['ToolPolicy'] = obj({
    'tools': array(choice(*TOOL_FIELDS), len(TOOL_FIELDS), 0),
    'read_paths': array(string(1000), 100, 0), 'write_paths': array(string(1000), 100, 0),
    'test_commands': nullable(array(ref('TestArgv'), 30, 0)),
    'candidate_commit': BOOL, 'workspace_integrate': BOOL,
})
DEFINITIONS['ToolPolicyView'] = obj({
    'project_id': IDENT, 'agent_id': nullable(IDENT),
    'project': obj({'version': ref('ExpectedVersion'), 'policy': ref('ToolPolicy')}),
    'member': obj({'version': ref('ExpectedVersion'), 'policy': nullable(ref('ToolPolicy'))}),
    'effective': ref('ToolPolicy'),
    'environment': obj({'execution': choice('trusted_host'), 'arbitrary_shell': {'type': 'boolean', 'const': False},
        'network_isolated': {'type': 'boolean', 'const': False}, 'task_approval_required': {'type': 'boolean', 'const': True},
        'delivery_review_required': {'type': 'boolean', 'const': True}}),
})
IPC.update({'permissions:current': obj({'agentId': IDENT}, ('agentId',)),
    'permissions:save': obj({'agentId': IDENT, 'policy': nullable(ref('ToolPolicy')), 'version': ref('ExpectedVersion'),
                             'requestId': IDENT}, ('agentId',))})
GATEWAY.update({'permissions.current': scoped({'agent_id': nullable(IDENT)}, ('agent_id',)),
    'permissions.configure': scoped({'agent_id': nullable(IDENT), 'policy': nullable(ref('ToolPolicy')),
        'expected_version': ref('ExpectedVersion'), 'request_id': IDENT}, ('agent_id',))})
for name in ('permissions:current', 'permissions:save'):
    IPC_RESPONSES[name] = ref('ToolPolicyView')
    DOCUMENT['x-envelopes']['ipc'][name] = result_envelope(ref('ToolPolicyView'))
    IPC_BINDINGS[name] = {'agent_id': 'agentId'}
for name in ('permissions.current', 'permissions.configure'):
    GATEWAY_RESPONSES[name] = ref('ToolPolicyView')
    DOCUMENT['x-envelopes']['gateway'][name] = result_envelope(ref('ToolPolicyView'), True)
    GATEWAY_BINDINGS[name] = {'project_id': 'project_id', 'agent_id': 'agent_id'}
MESSAGES['bridge.request'] = {'oneOf': [obj({'schema_version': integer(1, 1), 'id': IDENT, 'method': choice(method), 'params': schema}) for method, schema in GATEWAY.items()]}

# Shared messages and explicit decisions use fixed commands; authorship and
# effective project facts are derived by the service, never supplied by Renderer.
DEFINITIONS['DiscussionThread'] = obj({'id': IDENT, 'project_id': IDENT, 'task_id': nullable(IDENT),
    'title': string(200), 'status': choice('open','closed'), 'version': ref('Version'), 'created_at': STAMP,
    'participants': array(obj({'agent_id': IDENT, 'profile_version': ref('Version')}), 30)})
DEFINITIONS['DiscussionMessage'] = obj({'id': IDENT, 'project_id': IDENT, 'thread_id': IDENT, 'sequence': integer(1),
    'sender_agent_id': nullable(IDENT), 'profile_version': nullable(ref('Version')), 'content': string(100000),
    'source_message_id': nullable(IDENT), 'content_hash': ref('Hash'), 'created_at': STAMP})
DEFINITIONS['DiscussionHistory'] = obj({'thread_id': IDENT, 'task_id': nullable(IDENT), 'version': ref('Version'),
    'messages': array(ref('DiscussionMessage'), 20, 0), 'has_more': BOOL, 'next_after': ref('Cursor'),
    'project_id': IDENT, 'project_version': ref('Version'), 'task_version': nullable(ref('Version')), 'revision_id': nullable(IDENT)})
DEFINITIONS['DecisionScope'] = obj({'project_version': ref('Version'), 'thread_version': ref('Version'),
    'message_sequence': ref('Cursor'), 'task_version': nullable(ref('Version')), 'revision_id': nullable(IDENT)})
DEFINITIONS['DecisionArtifact'] = obj({'id': IDENT, 'project_id': IDENT, 'storage_ref': string(1000),
    'sha256': ref('Hash'), 'size_bytes': integer(0,64000000), 'kind': string(100)})
DEFINITIONS['DecisionRecord'] = obj({'id': IDENT, 'hash': ref('Hash'), 'effective': BOOL,
    'data': obj({'project_id': IDENT, 'thread_id': IDENT, 'task_id': nullable(IDENT), 'revision_id': nullable(IDENT),
        'scope': ref('DecisionScope'), 'content': string(10000), 'supersedes_id': nullable(IDENT),
        'messages': array(obj({'message_id': IDENT, 'hash': ref('Hash')}),100), 'artifacts': array(ref('DecisionArtifact'),30,0)}),
    'resolution': nullable(obj({'project_id': IDENT, 'decision_id': IDENT, 'action': choice('approve','reject'),
        'decision_by': choice('user'), 'project_version_before': ref('Version'), 'project_version_after': ref('Version'),
        'reason': ref('Reason'), 'created_at': STAMP}))})
DEFINITIONS['DecisionProposal'] = obj({'thread_id': IDENT, 'content': string(10000), 'message_ids': array(IDENT,100),
    'artifact_ids': array(IDENT,30,0), 'expected_project_version': ref('Version'), 'expected_thread_version': ref('Version'),
    'expected_task_version': nullable(ref('Version')), 'supersedes_id': nullable(IDENT)})
DEFINITIONS['DecisionReview'] = obj({**DEFINITIONS['DecisionRecord']['properties'],
    'evidence_messages': array(ref('DiscussionMessage'),20,0), 'evidence_next_after': integer(0,100), 'evidence_has_more': BOOL, 'stale': BOOL})
DEFINITIONS['DecisionSummary'] = obj({**{key:DEFINITIONS['DecisionRecord']['properties'][key] for key in ('id','hash','effective','resolution')},
    'data':obj({'project_id':IDENT,'thread_id':IDENT,'task_id':nullable(IDENT),'content':string(1001),'content_truncated':BOOL})})
DEFINITIONS['DecisionPage'] = obj({'project_id':IDENT,'items':array(ref('DecisionSummary'),20,0),'has_more':BOOL,'next_after':ref('Cursor')})
_discussion_proposal = DEFINITIONS['DecisionProposal']['properties']
_discussions = {
    'decision_page': ({'after':ref('Cursor')}, {'after':ref('Cursor')}, ref('DecisionPage'), ['after?'], {}),
    'threads': ({}, {}, array(ref('DiscussionThread'),10000,0), [], {}),
    'create': ({'title': string(200), 'participants': array(IDENT,30), 'taskId': nullable(IDENT), 'requestId': IDENT},
        {'title': string(200), 'participants': array(IDENT,30), 'task_id': nullable(IDENT), 'request_id': IDENT},
        obj({'thread_id': IDENT, 'version': ref('Version')}), ['title','participants','taskId','requestId'], {}),
    'join': ({'threadId': IDENT,'agentId': IDENT,'version': ref('Version'),'requestId': IDENT},
        {'thread_id': IDENT,'agent_id': IDENT,'expected_version': ref('Version'),'request_id': IDENT},
        obj({'thread_id': IDENT,'version': ref('Version'),'status': choice('open')}),
        ['threadId','agentId','version','requestId'], {'thread_id':'threadId'}),
    'close': ({'threadId': IDENT,'version': ref('Version'),'requestId': IDENT},
        {'thread_id': IDENT,'expected_version': ref('Version'),'request_id': IDENT},
        obj({'thread_id': IDENT,'version': ref('Version'),'status': choice('closed')}),
        ['threadId','version','requestId'], {'thread_id':'threadId'}),
    'history': ({'threadId': IDENT, 'after': ref('Cursor')}, {'thread_id': IDENT, 'after': ref('Cursor')},
        ref('DiscussionHistory'), ['threadId','after'], {'thread_id': 'threadId','messages[].thread_id': 'threadId'}),
    'send': ({'threadId': IDENT, 'content': string(10000), 'requestId': IDENT},
        {'thread_id': IDENT, 'content': string(10000), 'request_id': IDENT},
        obj({'message_id': IDENT,'thread_id': IDENT,'sequence': integer(1)}), ['threadId','content','requestId'], {'thread_id':'threadId'}),
    'share': ({'threadId': IDENT, 'messageId': IDENT, 'requestId': IDENT},
        {'thread_id': IDENT, 'message_id': IDENT, 'request_id': IDENT},
        obj({'message_id': IDENT,'thread_id': IDENT,'sequence': integer(1)}), ['threadId','messageId','requestId'], {'thread_id':'threadId'}),
    'propose': ({'proposal': ref('DecisionProposal'), 'requestId': IDENT}, {**_discussion_proposal, 'request_id': IDENT},
        obj({'decision_id': IDENT,'hash': ref('Hash'),'status': choice('proposed')}), ['proposal','requestId'], {}),
    'resolve': ({'decisionId': IDENT,'action': choice('approve','reject'),'targetHash': ref('Hash'),'reason': ref('Reason'),'requestId': IDENT},
        {'decision_id': IDENT,'action': choice('approve','reject'),'target_hash': ref('Hash'),'reason': ref('Reason'),'request_id': IDENT},
        obj({'decision_id': IDENT,'status': choice('approved','rejected'),'project_version': ref('Version')}),
        ['decisionId','action','targetHash','reason','requestId'], {'decision_id':'decisionId'}),
    'decisions': ({}, {}, array(ref('DecisionRecord'),10000,0), [], {}),
    'review': ({'decisionId': IDENT, 'after': integer(0,100)}, {'decision_id': IDENT, 'after': integer(0,100)},
        ref('DecisionReview'), ['decisionId','after?'], {'id':'decisionId'}),
}
PUBLIC_API['discussions'] = {}
for _name, (_ipc, _gateway, _response, _arguments, _bindings) in _discussions.items():
    _channel, _method = 'discussions:' + _name, 'discussions.' + _name
    IPC[_channel], GATEWAY[_method] = obj(_ipc), scoped(_gateway, ('after',) if _name in ('review','decision_page') else ())
    IPC_RESPONSES[_channel] = GATEWAY_RESPONSES[_method] = _response
    DOCUMENT['x-envelopes']['ipc'][_channel] = result_envelope(_response)
    DOCUMENT['x-envelopes']['gateway'][_method] = result_envelope(_response, True)
    IPC_BINDINGS[_channel] = _bindings
    GATEWAY_BINDINGS[_method] = {field: 'thread_id' if key == 'threadId' else 'decision_id' for field,key in _bindings.items()}
    if _name == 'threads':
        GATEWAY_BINDINGS[_method]['[].project_id'] = 'project_id'
    elif _name == 'history':
        GATEWAY_BINDINGS[_method].update({'project_id':'project_id','messages[].project_id':'project_id'})
    elif _name == 'decisions':
        GATEWAY_BINDINGS[_method]['[].data.project_id'] = 'project_id'
    elif _name == 'decision_page':
        GATEWAY_BINDINGS[_method].update({'project_id':'project_id','items[].data.project_id':'project_id'})
    elif _name == 'review':
        GATEWAY_BINDINGS[_method].update({'data.project_id':'project_id','evidence_messages[].project_id':'project_id'})
    PUBLIC_API['discussions'][_name] = (_channel, _arguments)
MESSAGES['bridge.request'] = {'oneOf': [obj({'schema_version': integer(1, 1), 'id': IDENT, 'method': choice(method), 'params': schema}) for method, schema in GATEWAY.items()]}
PUBLIC_API['permissions'] = {'current': ('permissions:current', ['agentId']),
                             'save': ('permissions:save', ['policy', 'version', 'requestId', 'agentId'])}
DEFINITIONS['DeliveryScope']['properties']['policy_hash'] = ref('Hash')
DOCUMENT['x-null-bindings'] = {
    'gateway': {name: ['agent_id'] for name in ('permissions.current', 'permissions.configure')},
    'ipc': {name: ['agent_id'] for name in ('permissions:current', 'permissions:save')}, 'delivery': {},
}

# Planning changes retain exact task versions and existing service authorization.
DEFINITIONS['TaskRequirements'] = obj({'direction': nullable(string(MATCH_DIRECTION_LIMIT)), 'skills': array(string(MATCH_SKILL_LIMIT), 100, 0)})
DEFINITIONS['DispatchCapacity'] = obj({'project_id': IDENT, 'version': ref('ExpectedVersion'), 'max_active': integer(1, 8), 'active': integer()})
DEFINITIONS['TaskPlan'] = obj({'task_id': IDENT, 'task_version': ref('Version'), 'agent_id': IDENT,
    'direction_choices': array(obj({'id': string(MATCH_DIRECTION_LIMIT), 'name': string(MATCH_DIRECTION_LIMIT)}), 10000, 0),
    'skill_choices': array(obj({'id': string(MATCH_SKILL_LIMIT), 'name': string(MATCH_SKILL_LIMIT)}), 10000, 0),
    'requirements': ref('TaskRequirements'), 'capacity': ref('DispatchCapacity'), 'capability_available': BOOL,
    'dependencies': array(obj({'depends_on_task_id': IDENT, 'created_at': string(100)}), 10000, 0),
    'members': array(obj({'agent_id': IDENT, 'profile_version': ref('Version'), 'profile_hash': ref('Hash'), 'eligible': BOOL,
        'gaps': array(choice('AGENT_INACTIVE','DIRECTION_MISMATCH','SKILLS_MISSING','POLICY_DENIED'), 4, 0),
        'missing_skills': array(string(MATCH_SKILL_LIMIT), 100, 0)}), 10000, 0)})
_planning = {
    'dispatch': ({'taskId': IDENT, 'version': ref('Version'), 'profileVersion': ref('Version'), 'modelVersion': ref('Version'),
        'budget': ref('BudgetOverrides'), 'requestId': IDENT},
        {'task_id': IDENT, 'expected_version': ref('Version'), 'profile_version': ref('Version'), 'model_version': ref('Version'),
         'budget': ref('BudgetOverrides'), 'request_id': IDENT}, {'task_id':'taskId'}, ref('RunStatus'),
        ['taskId','version','profileVersion','modelVersion','budget','requestId']),
    'plan': ({'taskId': IDENT}, {'task_id': IDENT}, {'task_id': 'taskId'}, ref('TaskPlan'), ['taskId']),
    'depend': ({'taskId': IDENT, 'dependsOn': IDENT, 'version': ref('Version'), 'requestId': IDENT},
        {'task_id': IDENT, 'depends_on_task_id': IDENT, 'expected_version': ref('Version'), 'request_id': IDENT},
        {'task_id': 'taskId', 'depends_on_task_id': 'dependsOn'}, obj({'task_id': IDENT, 'depends_on_task_id': IDENT, 'version': ref('Version'), 'created': BOOL}), ['taskId','dependsOn','version','requestId']),
    'assign': ({'taskId': IDENT, 'agentId': IDENT, 'version': ref('Version'), 'requestId': IDENT},
        {'task_id': IDENT, 'agent_id': IDENT, 'expected_version': ref('Version'), 'request_id': IDENT},
        {'task_id': 'taskId', 'agent_id': 'agentId'}, obj({'task_id': IDENT, 'agent_id': IDENT, 'version': ref('Version')}), ['taskId','agentId','version','requestId']),
    'requirements': ({'taskId': IDENT, 'requirements': ref('TaskRequirements'), 'version': ref('Version'), 'requestId': IDENT},
        {'task_id': IDENT, 'requirements': ref('TaskRequirements'), 'expected_version': ref('Version'), 'request_id': IDENT},
        {'task_id': 'taskId'}, obj({'task_id': IDENT, 'version': ref('Version'), 'requirements': ref('TaskRequirements')}), ['taskId','requirements','version','requestId']),
    'capacity': ({}, {}, {}, ref('DispatchCapacity'), []),
    'configure_capacity': ({'maxActive': integer(1,8), 'version': ref('ExpectedVersion'), 'requestId': IDENT},
        {'max_active': integer(1,8), 'expected_version': ref('ExpectedVersion'), 'request_id': IDENT}, {}, ref('DispatchCapacity'), ['maxActive','version','requestId']),
}
PUBLIC_API['planning'] = {}
for _name, (_ipc, _gateway, _bindings, _response, _arguments) in _planning.items():
    _channel, _method = 'planning:' + _name, 'planning.' + _name
    IPC[_channel] = obj(_ipc)
    GATEWAY[_method] = scoped(_gateway)
    IPC_RESPONSES[_channel] = GATEWAY_RESPONSES[_method] = _response
    DOCUMENT['x-envelopes']['ipc'][_channel] = result_envelope(_response)
    DOCUMENT['x-envelopes']['gateway'][_method] = result_envelope(_response, True)
    IPC_BINDINGS[_channel] = _bindings
    GATEWAY_BINDINGS[_method] = {field: field for field in _bindings}
    if _name in ('capacity','configure_capacity'):
        GATEWAY_BINDINGS[_method]['project_id'] = 'project_id'
    if _name == 'plan':
        GATEWAY_BINDINGS[_method]['capacity.project_id'] = 'project_id'
    PUBLIC_API['planning'][_name] = (_channel, _arguments)
MESSAGES['bridge.request'] = {'oneOf': [obj({'schema_version': integer(1, 1), 'id': IDENT, 'method': choice(method), 'params': schema}) for method, schema in GATEWAY.items()]}

# Evaluators see only copied evidence. Completion credentials never enter IPC.
EVALUATION_VERDICT = choice('pass', 'fail', 'inconclusive')
DEFINITIONS['EvaluationReport'] = obj({'subject_hash': ref('Hash'), 'rubric_version': choice('p5-v1'),
    'dimensions': array(obj({'name': choice('requirements','correctness','architecture','verification','maintainability'),
        'verdict': EVALUATION_VERDICT, 'score': integer(0,4), 'reason': string(4000),
        'evidence': array(string(200),20), 'uncertainty': string(2000)}),5,5)})
DEFINITIONS['EvaluationRecord'] = obj({'id': IDENT, 'run_id': IDENT, 'subject_hash': ref('Hash'),
    'parent_id': nullable(IDENT), 'rubric_version': choice('p5-v1'),
    'hard_checks': array(obj({'id': string(200), 'verdict': EVALUATION_VERDICT, 'reason': string(2000), 'required': BOOL},('required',)),7),
    'model': nullable(ref('EvaluationReport')), 'error': nullable(string(200)), 'verdict': EVALUATION_VERDICT,
    'evaluator': obj({'context_id': IDENT, 'model_config': {'oneOf': [obj({}), obj({'project_id': IDENT,
        'version': ref('Version'), 'provider': choice('deepseek'), 'model': ref('Model')})]}}),
    'created_at': STAMP, 'valid_at_completion': BOOL})
DEFINITIONS['EvaluationStatus'] = obj({'id': IDENT, 'run_id': IDENT, 'parent_id': nullable(IDENT),
    'subject_hash': ref('Hash'), 'valid': BOOL, 'result': nullable(ref('EvaluationRecord')),
    'effective_verdict': EVALUATION_VERDICT, 'state': choice('pending','unsettled','completed'), 'cursor': ref('Cursor')}, ('cursor',))
EVALUATION_LOCAL_CHECKS = ('build', 'types', 'static')
EVALUATION_CHECKS = array(choice('tests', *EVALUATION_LOCAL_CHECKS),4)
DEFINITIONS['EvaluationCheckCommands'] = obj({name: ref('TestArgv') for name in EVALUATION_LOCAL_CHECKS}, EVALUATION_LOCAL_CHECKS)
# The supervised delivery process can run approved checks. The generic desktop
# delivery API does not expose this action; evaluation:start owns that entry.
DELIVERY['evaluation.checks'] = obj({'request_id':IDENT, 'commands':ref('EvaluationCheckCommands')})
DEFINITIONS['EvaluationChecksReceipt'] = obj({'run_id':IDENT, 'request_id':IDENT})
DELIVERY_RESPONSES['evaluation.checks'] = ref('EvaluationChecksReceipt')
DELIVERY_BINDINGS['evaluation.checks'] = {'run_id':'run_id', 'request_id':'request_id'}
DEFINITIONS['DeliveryValue']['oneOf'].append(ref('EvaluationChecksReceipt'))
MESSAGES['delivery.request']['oneOf'].append(obj({'project_id':IDENT, 'run_id':IDENT,
    'action':choice('evaluation.checks'), 'params':DELIVERY['evaluation.checks']}))
EVALUATION_SECTION = choice('task','identity','snapshot','tests','checks','diff','code','unavailable_code','audit','integration')
DEFINITIONS['EvaluationEvidence'] = obj({'id':IDENT,'section':EVALUATION_SECTION,'subject_hash':ref('Hash'),
    'content':string(2000,0),'next_after':ref('Cursor'),'has_more':BOOL,'total_chars':integer()})
_evaluation = {
    'evidence': ({'id': IDENT, 'section':EVALUATION_SECTION, 'after':ref('Cursor')}, ['id','section','after'], ref('EvaluationEvidence')),
    'start': ({'runId': IDENT, 'modelVersion': ref('Version'), 'checks': EVALUATION_CHECKS,
        'parentId': nullable(IDENT), 'reason': nullable(string(10000)), 'requestId': IDENT, 'commands':ref('EvaluationCheckCommands')},
        ['runId','modelVersion','checks','parentId','reason','requestId','commands?'], ref('EvaluationStatus')),
    'status': ({'id': IDENT}, ['id'], ref('EvaluationStatus')),
    'history': ({'runId': IDENT, 'after': ref('Cursor')}, ['runId','after'], array(ref('EvaluationStatus'),20,0)),
    'settle': ({'id': IDENT, 'processesStopped': {'const': True, 'type':'boolean'}, 'reason': ref('Reason'), 'requestId': IDENT},
        ['id','processesStopped','reason','requestId'], ref('EvaluationRecord')),
}
PUBLIC_API['evaluation'] = {}
for _name, (_ipc, _arguments, _response) in _evaluation.items():
    _channel = 'evaluation:' + _name
    IPC[_channel] = obj(_ipc, ('commands',) if _name == 'start' else ())
    IPC_RESPONSES[_channel] = _response
    DOCUMENT['x-envelopes']['ipc'][_channel] = result_envelope(_response)
    IPC_BINDINGS[_channel] = {'run_id':'runId'} if _name == 'start' else {'id':'id'} if _name != 'history' else {'[].run_id':'runId'}
    if _name == 'evidence':
        IPC_BINDINGS[_channel]['section'] = 'section'
    PUBLIC_API['evaluation'][_name] = (_channel, _arguments)
_evaluation_gateway = {
    'evidence': ({'key':IDENT,'section':EVALUATION_SECTION,'after':ref('Cursor')},ref('EvaluationEvidence'),{'id':'key','section':'section'}),
    'prepare': ({'run_id': IDENT, 'model_version': ref('Version'), 'required_checks': EVALUATION_CHECKS,
        'parent_id': nullable(IDENT), 'appeal_reason': nullable(string(10000)), 'request_id': IDENT, 'check_request_id': IDENT},
        obj({'id':IDENT,'run_id':IDENT,'subject_hash':ref('Hash'),'parent_id':nullable(IDENT)}), {'run_id':'run_id'}),
    'status': ({'key': IDENT}, ref('EvaluationStatus'), {'id':'key'}),
    'history': ({'run_id': IDENT, 'after': ref('Cursor')}, array(ref('EvaluationStatus'),20,0), {'[].run_id':'run_id'}),
    'settle': ({'key': IDENT, 'processes_stopped': {'const':True,'type':'boolean'}, 'reason': ref('Reason'), 'request_id': IDENT}, ref('EvaluationRecord'), {'id':'key'}),
    'config': ({'key': IDENT}, nullable(ref('ModelSnapshot')), {}),
    'claim': ({'key': IDENT}, obj({'id':IDENT,'token':IDENT,'eligible':BOOL,'bundle_json':string(800000)}), {'id':'key'}),
    'complete': ({'key':IDENT,'token':IDENT,'report_json':nullable(string(60000)),
        'error':nullable(choice('MODEL_REVIEW_INCOMPLETE','HARD_GATE_NOT_PASSED'))}, ref('EvaluationRecord'), {'id':'key'}),
}
for _name, (_gateway, _response, _bindings) in _evaluation_gateway.items():
    _method = 'evaluation.' + _name
    GATEWAY[_method] = scoped(_gateway, ('check_request_id',) if _name == 'prepare' else ())
    GATEWAY_RESPONSES[_method] = _response
    DOCUMENT['x-envelopes']['gateway'][_method] = result_envelope(_response, True)
    GATEWAY_BINDINGS[_method] = _bindings
DOCUMENT['x-null-bindings']['gateway']['evaluation.prepare'] = ['parent_id']
MESSAGES['evaluation.response'] = {'oneOf': [obj({'ok': {'const':True,'type':'boolean'},
    'subject_hash':ref('Hash'), 'report':ref('EvaluationReport')}),
    obj({'ok':{'const':False,'type':'boolean'},'code':choice('EVALUATION_WORKER_FAILED')})]}
MESSAGES['bridge.request'] = {'oneOf': [obj({'schema_version': integer(1,1), 'id':IDENT,
    'method':choice(method),'params':schema}) for method,schema in GATEWAY.items()]}

# Experience advice has fixed fields and explicit version/hash approvals.
DEFINITIONS['ExperienceData'] = obj({'title':string(100),'kind':choice('success','defect'),
    'pattern':string(2000),'advice':string(2000),'scope':obj({'direction':string(500),
        'extensions':array(string(20),20),'paths':array(string(1000),30),
        'include_terms':array(string(200),20),'exclude_terms':array(string(200),20,0),
        'version_markers':array(obj({'path':string(1000),'sha256':ref('Hash')}),10,0)})})
DEFINITIONS['ExperienceSource'] = obj({'hash':ref('Hash'),'evaluation_id':IDENT,'run_id':IDENT,'task_id':IDENT,
    'subject_hash':ref('Hash'),'verdict':choice('pass','fail'),'offline':BOOL})
DEFINITIONS['ExperienceMatch'] = obj({'id':IDENT,'task_id':IDENT,'applies':BOOL,'gaps':array(string(100),10,0)})
_example = obj({'task_id':IDENT,'goal':string(10000),'applies':BOOL,'gaps':array(string(100),10,0)})
DEFINITIONS['Experience'] = obj({'id':IDENT,'project_id':IDENT,'source_evaluation_id':IDENT,
    'source':nullable(ref('ExperienceSource')),'source_error':nullable(string(200)),'supersedes_id':nullable(IDENT),
    'revision':ref('Version'),'version':ref('Version'),'hash':ref('Hash'),'data':ref('ExperienceData'),
    'status':choice('candidate','validated','active','degraded','retired','superseded'),
    'effective_status':choice('candidate','validated','active','degraded','retired','superseded'),
    'confidence':choice('candidate','applicability_validated','supported_by_feedback','disputed'),
    'validation':nullable(obj({'hash':ref('Hash'),'positive':array(_example,10),'negative':array(_example,10)})),
    'feedback':array(obj({'run_id':IDENT,'evaluation_id':IDENT,'result_hash':ref('Hash'),
        'outcome':choice('helpful','not_helpful','harmful'),'reason':ref('Reason'),'source_error':nullable(string(200))}),20,0),
    'feedback_total':integer(),'created_at':STAMP,'cursor':ref('Cursor')},('cursor',))
DEFINITIONS['ExperienceSourceChoice'] = obj({'id':IDENT,'run_id':IDENT,'task_id':IDENT,'goal':string(10000),
    'source':nullable(ref('ExperienceSource')),'error':nullable(string(200)),'cursor':ref('Cursor')})
DEFINITIONS['ExperienceUsage'] = obj({'run_id':IDENT,'task_id':IDENT,'goal':string(10000),'cursor':ref('Cursor')})
DEFINITIONS['ExperienceSummary'] = obj({'id':IDENT,'revision':ref('Version'),
    'effective_status':choice('candidate','validated','active','degraded','retired','superseded'),
    'data':obj({'title':string(100)}),'source':nullable(obj({'offline':BOOL})),'cursor':ref('Cursor')})
_learning = {
    'list':({'after':ref('Cursor')},{'after':ref('Cursor')},array(ref('ExperienceSummary'),20,0),{}),
    'get':({'id':IDENT},{'experience_id':IDENT},ref('Experience'),{'id':'id'}),
    'sources':({'after':ref('Cursor')},{'after':ref('Cursor')},array(ref('ExperienceSourceChoice'),20,0),{}),
    'usage':({'id':IDENT,'after':ref('Cursor')},{'experience_id':IDENT,'after':ref('Cursor')},array(ref('ExperienceUsage'),20,0),{}),
    'match':({'id':IDENT,'taskId':IDENT},{'experience_id':IDENT,'task_id':IDENT},ref('ExperienceMatch'),{'id':'id','task_id':'taskId'}),
    'propose':({'evaluationId':IDENT,'data':ref('ExperienceData'),'supersedesId':nullable(IDENT),'requestId':IDENT},
        {'evaluation_id':IDENT,'data':ref('ExperienceData'),'supersedes_id':nullable(IDENT),'request_id':IDENT},
        ref('Experience'),{'source_evaluation_id':'evaluationId','supersedes_id':'supersedesId'}),
    'validate':({'id':IDENT,'positiveTasks':array(IDENT,10),'negativeTasks':array(IDENT,10),'version':ref('Version'),'requestId':IDENT},
        {'experience_id':IDENT,'positive_tasks':array(IDENT,10),'negative_tasks':array(IDENT,10),'expected_version':ref('Version'),'request_id':IDENT},
        ref('Experience'),{'id':'id'}),
    'activate':({'id':IDENT,'validationHash':ref('Hash'),'version':ref('Version'),'reason':ref('Reason'),'requestId':IDENT},
        {'experience_id':IDENT,'validation_hash':ref('Hash'),'expected_version':ref('Version'),'reason':ref('Reason'),'request_id':IDENT},
        ref('Experience'),{'id':'id'}),
    'retire':({'id':IDENT,'version':ref('Version'),'reason':ref('Reason'),'requestId':IDENT},
        {'experience_id':IDENT,'expected_version':ref('Version'),'reason':ref('Reason'),'request_id':IDENT},
        ref('Experience'),{'id':'id'}),
    'feedback':({'id':IDENT,'runId':IDENT,'evaluationId':IDENT,'outcome':choice('helpful','not_helpful','harmful'),
        'reason':ref('Reason'),'version':ref('Version'),'requestId':IDENT},
        {'experience_id':IDENT,'run_id':IDENT,'evaluation_id':IDENT,'outcome':choice('helpful','not_helpful','harmful'),
        'reason':ref('Reason'),'expected_version':ref('Version'),'request_id':IDENT},ref('Experience'),{'id':'id'}),
    'reconcile':({'requestId':IDENT},{'request_id':IDENT},obj({'project_id':IDENT,'degraded':array(IDENT,10000,0)}),{}),
}
PUBLIC_API['learning'] = {}
for _name, (_ipc, _gateway, _response, _bindings) in _learning.items():
    _channel, _method = 'learning:' + _name, 'learning.' + _name
    IPC[_channel], GATEWAY[_method] = obj(_ipc), scoped(_gateway)
    IPC_RESPONSES[_channel] = GATEWAY_RESPONSES[_method] = _response
    DOCUMENT['x-envelopes']['ipc'][_channel] = result_envelope(_response)
    DOCUMENT['x-envelopes']['gateway'][_method] = result_envelope(_response,True)
    IPC_BINDINGS[_channel] = _bindings
    _names = {'id':'experience_id','evaluationId':'evaluation_id','supersedesId':'supersedes_id','taskId':'task_id'}
    GATEWAY_BINDINGS[_method] = {field:_names.get(source,source) for field,source in _bindings.items()}
    if _name in ('get','propose','validate','activate','retire','feedback','reconcile'):
        GATEWAY_BINDINGS[_method]['project_id'] = 'project_id'
    PUBLIC_API['learning'][_name] = (_channel,list(_ipc))
DOCUMENT['x-null-bindings']['ipc']['learning:propose'] = ['supersedes_id']
DOCUMENT['x-null-bindings']['gateway']['learning.propose'] = ['supersedes_id']
# Every request shares this fixed dispatcher; rebuild after extending the surface.
MESSAGES['bridge.request'] = {'oneOf': [obj({'schema_version':integer(1,1),'id':IDENT,
    'method':choice(method),'params':schema}) for method,schema in GATEWAY.items()]}
