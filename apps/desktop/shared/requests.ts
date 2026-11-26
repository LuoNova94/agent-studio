// Generated request types. Contract SHA-256: a76d2ba6d18212637502bbe42a3f5404a1ed32cf8c1b6958d46a27f2f1576dd4
export type Identifier = string
export type Version = number
export type ExpectedVersion = number
export type Cursor = number
export type Skill = { "id": string; "name": string; "parent_id"?: (string | null); "expected_level"?: ("basic" | "proficient" | "advanced" | null) }
export type Profile = { "name": string; "direction": string; "responsibilities": Array<string>; "boundaries": Array<string>; "skills": Array<Skill> }
export type TestArgv = Array<string>
export type WritePaths = Array<string>
export type Model = string
export type Key = string
export type Reason = string
export type Hash = string
export type CredentialRef = string
export type RunBudget = { "max_steps": number; "max_seconds": number; "max_context_chars": number; "max_output_tokens": number }
export type BudgetOverrides = { "max_steps"?: number; "max_seconds"?: number; "max_context_chars"?: number; "max_output_tokens"?: number }
export type DeliveryCommand = ({ "id": Identifier; "action": "overview"; "params": Record<string, never> } | { "id": Identifier; "action": "candidate.review"; "params": Record<string, never> } | { "id": Identifier; "action": "candidate.commit"; "params": { "review_hash": Hash; "request_id": Identifier } } | { "id": Identifier; "action": "integration.review"; "params": { "target_branch": string } } | { "id": Identifier; "action": "integration.apply"; "params": { "review_hash": Hash; "request_id": Identifier } } | { "id": Identifier; "action": "delivery.resume"; "params": { "delivery_id": Identifier } } | { "id": Identifier; "action": "delivery.abandon"; "params": { "delivery_id": Identifier; "request_id": Identifier; "reason": Reason; "processes_stopped": true } } | { "id": Identifier; "action": "queue.overview"; "params": Record<string, never> } | { "id": Identifier; "action": "queue.reconcile"; "params": Record<string, never> } | { "id": Identifier; "action": "queue.request"; "params": { "target_branch": string; "expected_version": Version; "request_id": Identifier } } | { "id": Identifier; "action": "queue.review"; "params": { "queue_id": Identifier } } | { "id": Identifier; "action": "queue.apply"; "params": { "queue_id": Identifier; "review_hash": Hash; "request_id": Identifier } } | { "id": Identifier; "action": "queue.resume"; "params": { "queue_id": Identifier; "request_id": Identifier } } | { "id": Identifier; "action": "queue.cancel"; "params": { "queue_id": Identifier; "reason": Reason; "request_id": Identifier } })
export type ErrorInfo = { "code": string; "message": string }
export type Project = { "id": Identifier; "repo_path": string; "created_at": string; "name": string; "version": Version; "agent_count": number }
export type Agent = { "id": Identifier; "project_id": Identifier; "kind": "architect" | "specialist"; "version": Version; "status": "active" | "archived"; "profile": Profile; "conversation_id": Identifier }
export type Message = { "id": Identifier; "project_id": Identifier; "conversation_id": Identifier; "sequence": number; "sender": "user" | "assistant" | "system"; "content": string; "created_at": string; "task_id": (Identifier | null); "run_id": (Identifier | null); "source_event_id": (Identifier | null) }
export type TaskRun = { "id": Identifier; "state": "created" | "running" | "recovering" | "paused" | "completed" | "failed" | "cancelled"; "adapter": "fake" | "deepseek"; "steps": number; "elapsed": number; "created_at": string }
export type Task = { "id": Identifier; "project_id": Identifier; "agent_id": Identifier; "revision_id": Identifier; "goal": string; "test_argv": TestArgv; "write_paths": WritePaths; "state": "ready" | "running" | "paused" | "blocked" | "verifying" | "integration" | "completed" | "failed" | "cancelled"; "version": Version; "created_at": string; "runs": Array<TaskRun> }
export type ModelSnapshot = { "project_id": Identifier; "version": Version; "provider": "deepseek"; "model": Model; "credential_ref": CredentialRef }
export type ModelConfig = { "configured": boolean; "version": ExpectedVersion; "provider": ("deepseek" | null); "model": (Model | null); "credential_available": boolean; "encryption_available": boolean }
export type RunStatus = { "run_id": Identifier; "task_id": Identifier; "run_state": "created" | "running" | "recovering" | "paused" | "completed" | "failed" | "cancelled"; "task_state": "ready" | "running" | "paused" | "blocked" | "verifying" | "integration" | "completed" | "failed" | "cancelled"; "workspace": string; "steps": number; "provider": "fake" | "deepseek"; "max_context_chars": number; "max_output_tokens": number; "max_steps": number; "elapsed": number; "max_seconds": number; "control": { "pending": boolean; "action": ("pause" | "cancel" | null); "through_sequence": number }; "execution": { "request_id": (Identifier | null); "pending": boolean }; "context_rebuilds": number; "real_model_verified": boolean; "model_version": (Version | null) }
export type RecoveryOperation = { "operation_id": Identifier; "tool": string; "status": "prepared" | "executing" | "succeeded" | "failed" | "denied" | "unknown"; "before_workspace_hash": Hash; "workspace_hash": Hash; "workspace_matches": boolean }
export type Recovery = { "run_id": Identifier; "run_state": "created" | "running" | "recovering" | "paused" | "completed" | "failed" | "cancelled"; "workspace_hash": Hash; "recorded_workspace_hash": Hash; "workspace_matches": boolean; "operations": Array<RecoveryOperation>; "process_status": "not_inferred"; "requires": string }
export type TestInterrupted = { "ok": false; "code": "TEST_INTERRUPTED"; "outcome": "unknown"; "exit_code": null; "timed_out": boolean; "processes_stopped": true; "source": "user"; "reason": Reason; "workspace_hash": Hash }
export type UserMessage = { "id": Identifier; "project_id": Identifier; "conversation_id": Identifier; "sequence": number; "sender": "user"; "content": string; "created_at": string; "task_id": (Identifier | null); "run_id": (Identifier | null); "source_event_id": (Identifier | null) }
export type PrivateModelConfig = ({ "configured": false; "project_id": Identifier; "version": number } | { "configured": true; "project_id": Identifier; "version": Version; "provider": "deepseek"; "model": Model; "credential_ref": CredentialRef; "created_at": string })
export type TestSummary = { "exit_code"?: (number | null); "timed_out"?: boolean; "interrupted"?: boolean; "processes_stopped"?: boolean; "truncated"?: boolean; "code"?: string; "outcome"?: string; "output"?: string; "output_clipped"?: boolean }
export type TestResult = { "exit_code": (number | null); "timed_out": boolean; "output": string; "truncated"?: boolean; "interrupted"?: boolean; "processes_stopped"?: boolean; "output_clipped"?: boolean }
export type Usage = { [key: string]: (number | Usage | null) }
export type RunEventData = { "code"?: string; "message"?: string; "task_state"?: "ready" | "running" | "paused" | "blocked" | "verifying" | "integration" | "completed" | "failed" | "cancelled"; "action"?: "pause" | "cancel"; "request_id"?: Identifier; "execution_id"?: Identifier; "operation_id"?: Identifier; "name"?: string; "status"?: "prepared" | "executing" | "succeeded" | "failed" | "denied" | "unknown"; "result"?: TestSummary; "text"?: string; "usage"?: { [key: string]: number }; "test"?: TestSummary; "integration"?: string }
export type RunEvent = ({ "sequence": number; "type": "workspace.created"; "created_at": string; "data": Record<string, never> } | { "sequence": number; "type": "run.started"; "created_at": string; "data": Record<string, never> } | { "sequence": number; "type": "checkpoint.recovered"; "created_at": string; "data": Record<string, never> } | { "sequence": number; "type": "context.rebuilt"; "created_at": string; "data": Record<string, never> } | { "sequence": number; "type": "run.paused"; "created_at": string; "data": { "code"?: string; "message"?: string } } | { "sequence": number; "type": "run.cancelled"; "created_at": string; "data": { "code"?: string; "message"?: string } } | { "sequence": number; "type": "run.completed"; "created_at": string; "data": { "task_state": "ready" | "running" | "paused" | "blocked" | "verifying" | "integration" | "completed" | "failed" | "cancelled" } } | { "sequence": number; "type": "run.control.requested"; "created_at": string; "data": { "action": "pause" | "cancel"; "request_id": Identifier } } | { "sequence": number; "type": "run.control.applied"; "created_at": string; "data": { "action": "pause" | "cancel" } } | { "sequence": number; "type": "run.execution.requested"; "created_at": string; "data": { "request_id": Identifier } } | { "sequence": number; "type": "run.execution.started"; "created_at": string; "data": { "execution_id": Identifier } } | { "sequence": number; "type": "run.execution.skipped"; "created_at": string; "data": { "execution_id": Identifier; "code": string } } | { "sequence": number; "type": "tool.requested"; "created_at": string; "data": { "operation_id": Identifier; "name": string } } | { "sequence": number; "type": "tool.completed"; "created_at": string; "data": { "operation_id": Identifier; "status": "prepared" | "executing" | "succeeded" | "failed" | "denied" | "unknown"; "result": TestSummary } } | { "sequence": number; "type": "tool.denied"; "created_at": string; "data": { "code": string } } | { "sequence": number; "type": "model.turn.failed"; "created_at": string; "data": { "code": string } } | { "sequence": number; "type": "model.turn.completed"; "created_at": string; "data": { "text": string; "usage": { [key: string]: number } } } | { "sequence": number; "type": "verification.completed"; "created_at": string; "data": { "test": TestSummary; "integration": string } } | { "sequence": number; "type": "tool.test.resolved"; "created_at": string; "data": { "operation_id": Identifier; "code": string } })
export type ChatEvent = ({ "type": "chat.prepared"; "payload": { "input_hash": Hash; "retained_message_ids": Array<Identifier>; "model_version": Version; "profile_version": Version } } | { "type": "chat.stop_requested"; "payload": { "action": "pause" | "cancel" } } | { "type": "chat.worker_lost"; "payload": { "usage_status": "unknown"; "automatic_retry": false } } | { "type": "chat.queued"; "payload": Record<string, never> } | { "type": "chat.attempt_started"; "payload": { "input_hash": Hash; "reserved_seconds": number } } | { "type": "chat.completed"; "payload": { "reply_message_id": Identifier; "usage": (Usage | null) } } | { "type": "chat.cancelled"; "payload": { "code": string; "usage": null; "usage_status": "unknown" } } | { "type": "chat.paused"; "payload": { "code": string; "usage": null; "usage_status": "unknown" } } | { "type": "chat.launch_failed"; "payload": { "code": string } })
export type ChatTurn = { "id": Identifier; "project_id": Identifier; "conversation_id": Identifier; "user_message_id": Identifier; "reply_message_id": (Identifier | null); "state": "queued" | "running" | "paused" | "completed" | "cancelled"; "attempts": number; "max_attempts": number; "elapsed": number; "max_seconds": number; "stop_requested": ("pause" | "cancel" | null); "created_at": string; "updated_at": string; "model_version": Version; "last_event": (ChatEvent | null) }
export type Manifest = { "head": string; "files": { [key: string]: ({ "sha256": Hash; "mode": number } | { "symlink": string }) } }
export type DeliveryScope = { "task_id": Identifier; "task_version": Version; "revision_id": Identifier; "goal": string; "write_paths": WritePaths; "test_argv": TestArgv; "profile_version": Version; "profile_hash": Hash; "policy_hash"?: Hash }
export type CandidateReview = { "action": "candidate.commit"; "run_id": Identifier; "hash": Hash; "diff": string; "scope": DeliveryScope; "changed_files": Array<string> }
export type IntegrationReview = { "action": "workspace.integrate"; "run_id": Identifier; "hash": Hash; "diff": string; "scope": DeliveryScope; "changed_files": Array<string>; "target_branch": string; "target_head": string; "candidate_commit": string; "test": TestSummary }
export type DeliveryReview = (CandidateReview | IntegrationReview)
export type DeliveryRecord = { "id": Identifier; "kind": "commit" | "integrate"; "status": "prepared" | "executing" | "completed" | "blocked"; "review_hash": Hash; "commit": string; "created_at": string; "test": (TestSummary | null); "reason": string }
export type DeliveryOverview = { "run_id": Identifier; "task_state": "ready" | "running" | "paused" | "blocked" | "verifying" | "integration" | "completed" | "failed" | "cancelled"; "deliveries": Array<DeliveryRecord>; "branches": Array<string>; "reviews": { "candidate"?: CandidateReview; "integration"?: IntegrationReview } }
export type CommitResult = { "delivery_id": Identifier; "run_id": Identifier; "commit": string; "tree": string; "reconciled": boolean }
export type IntegrationEvidence = { "operation_id": Identifier; "snapshot": Manifest; "result": TestResult }
export type IntegrationResult = { "delivery_id": Identifier; "run_id": Identifier; "commit": string; "parents": Array<string>; "target_branch": string; "test": TestResult; "evidence": IntegrationEvidence; "reconciled": boolean }
export type AbandonResult = { "delivery_id": Identifier; "status": "blocked"; "reason": Reason; "processes_stopped": true; "outcome": "not_inferred"; "action": "abandoned_without_git_changes" }
export type DeliveryValue = (DeliveryOverview | CandidateReview | IntegrationReview | CommitResult | IntegrationResult | AbandonResult | QueueOverview | QueueRequested | QueueItem | QueueReview | EvaluationChecksReceipt)
export type QueueItem = { "id": Identifier; "task_id": Identifier; "run_id": Identifier; "task_version": Version; "sequence": number; "target_branch": string; "candidate_commit": string; "manifest_hash": Hash; "status": "queued" | "reviewed" | "executing" | "completed" | "blocked" | "cancelled"; "review_hash": (Hash | null); "delivery_id": (Identifier | null) }
export type QueueOverview = { "project_id": Identifier; "run_id": Identifier; "task_version": Version; "head_id": (Identifier | null); "items": Array<QueueItem>; "review": (IntegrationReview | null) }
export type QueueRequested = { "id": Identifier; "run_id": Identifier; "sequence": number; "status": "queued" }
export type QueueReview = { "queue_id": Identifier; "review": IntegrationReview }
export type SnapshotSummary = { "path": string; "projects": number; "runs": number }
export type ToolPolicy = { "tools": Array<"file_read" | "file_search" | "file_patch" | "file_edit" | "git_status" | "git_diff" | "test_run" | "tool_history" | "tool_result_read" | "discussion_threads" | "discussion_read" | "discussion_post">; "read_paths": Array<string>; "write_paths": Array<string>; "test_commands": (Array<TestArgv> | null); "candidate_commit": boolean; "workspace_integrate": boolean }
export type ToolPolicyView = { "project_id": Identifier; "agent_id": (Identifier | null); "project": { "version": ExpectedVersion; "policy": ToolPolicy }; "member": { "version": ExpectedVersion; "policy": (ToolPolicy | null) }; "effective": ToolPolicy; "environment": { "execution": "trusted_host"; "arbitrary_shell": false; "network_isolated": false; "task_approval_required": true; "delivery_review_required": true } }
export type DiscussionThread = { "id": Identifier; "project_id": Identifier; "task_id": (Identifier | null); "title": string; "status": "open" | "closed"; "version": Version; "created_at": string; "participants": Array<{ "agent_id": Identifier; "profile_version": Version }> }
export type DiscussionMessage = { "id": Identifier; "project_id": Identifier; "thread_id": Identifier; "sequence": number; "sender_agent_id": (Identifier | null); "profile_version": (Version | null); "content": string; "source_message_id": (Identifier | null); "content_hash": Hash; "created_at": string }
export type DiscussionHistory = { "thread_id": Identifier; "task_id": (Identifier | null); "version": Version; "messages": Array<DiscussionMessage>; "has_more": boolean; "next_after": Cursor; "project_id": Identifier; "project_version": Version; "task_version": (Version | null); "revision_id": (Identifier | null) }
export type DecisionScope = { "project_version": Version; "thread_version": Version; "message_sequence": Cursor; "task_version": (Version | null); "revision_id": (Identifier | null) }
export type DecisionArtifact = { "id": Identifier; "project_id": Identifier; "storage_ref": string; "sha256": Hash; "size_bytes": number; "kind": string }
export type DecisionRecord = { "id": Identifier; "hash": Hash; "effective": boolean; "data": { "project_id": Identifier; "thread_id": Identifier; "task_id": (Identifier | null); "revision_id": (Identifier | null); "scope": DecisionScope; "content": string; "supersedes_id": (Identifier | null); "messages": Array<{ "message_id": Identifier; "hash": Hash }>; "artifacts": Array<DecisionArtifact> }; "resolution": ({ "project_id": Identifier; "decision_id": Identifier; "action": "approve" | "reject"; "decision_by": "user"; "project_version_before": Version; "project_version_after": Version; "reason": Reason; "created_at": string } | null) }
export type DecisionProposal = { "thread_id": Identifier; "content": string; "message_ids": Array<Identifier>; "artifact_ids": Array<Identifier>; "expected_project_version": Version; "expected_thread_version": Version; "expected_task_version": (Version | null); "supersedes_id": (Identifier | null) }
export type DecisionReview = { "id": Identifier; "hash": Hash; "effective": boolean; "data": { "project_id": Identifier; "thread_id": Identifier; "task_id": (Identifier | null); "revision_id": (Identifier | null); "scope": DecisionScope; "content": string; "supersedes_id": (Identifier | null); "messages": Array<{ "message_id": Identifier; "hash": Hash }>; "artifacts": Array<DecisionArtifact> }; "resolution": ({ "project_id": Identifier; "decision_id": Identifier; "action": "approve" | "reject"; "decision_by": "user"; "project_version_before": Version; "project_version_after": Version; "reason": Reason; "created_at": string } | null); "evidence_messages": Array<DiscussionMessage>; "evidence_next_after": number; "evidence_has_more": boolean; "stale": boolean }
export type DecisionSummary = { "id": Identifier; "hash": Hash; "effective": boolean; "resolution": ({ "project_id": Identifier; "decision_id": Identifier; "action": "approve" | "reject"; "decision_by": "user"; "project_version_before": Version; "project_version_after": Version; "reason": Reason; "created_at": string } | null); "data": { "project_id": Identifier; "thread_id": Identifier; "task_id": (Identifier | null); "content": string; "content_truncated": boolean } }
export type DecisionPage = { "project_id": Identifier; "items": Array<DecisionSummary>; "has_more": boolean; "next_after": Cursor }
export type TaskRequirements = { "direction": (string | null); "skills": Array<string> }
export type DispatchCapacity = { "project_id": Identifier; "version": ExpectedVersion; "max_active": number; "active": number }
export type TaskPlan = { "task_id": Identifier; "task_version": Version; "agent_id": Identifier; "direction_choices": Array<{ "id": string; "name": string }>; "skill_choices": Array<{ "id": string; "name": string }>; "requirements": TaskRequirements; "capacity": DispatchCapacity; "capability_available": boolean; "dependencies": Array<{ "depends_on_task_id": Identifier; "created_at": string }>; "members": Array<{ "agent_id": Identifier; "profile_version": Version; "profile_hash": Hash; "eligible": boolean; "gaps": Array<"AGENT_INACTIVE" | "DIRECTION_MISMATCH" | "SKILLS_MISSING" | "POLICY_DENIED">; "missing_skills": Array<string> }> }
export type EvaluationReport = { "subject_hash": Hash; "rubric_version": "p5-v1"; "dimensions": Array<{ "name": "requirements" | "correctness" | "architecture" | "verification" | "maintainability"; "verdict": "pass" | "fail" | "inconclusive"; "score": number; "reason": string; "evidence": Array<string>; "uncertainty": string }> }
export type EvaluationRecord = { "id": Identifier; "run_id": Identifier; "subject_hash": Hash; "parent_id": (Identifier | null); "rubric_version": "p5-v1"; "hard_checks": Array<{ "id": string; "verdict": "pass" | "fail" | "inconclusive"; "reason": string; "required"?: boolean }>; "model": (EvaluationReport | null); "error": (string | null); "verdict": "pass" | "fail" | "inconclusive"; "evaluator": { "context_id": Identifier; "model_config": (Record<string, never> | { "project_id": Identifier; "version": Version; "provider": "deepseek"; "model": Model }) }; "created_at": string; "valid_at_completion": boolean }
export type EvaluationStatus = { "id": Identifier; "run_id": Identifier; "parent_id": (Identifier | null); "subject_hash": Hash; "valid": boolean; "result": (EvaluationRecord | null); "effective_verdict": "pass" | "fail" | "inconclusive"; "state": "pending" | "unsettled" | "completed"; "cursor"?: Cursor }
export type EvaluationCheckCommands = { "build"?: TestArgv; "types"?: TestArgv; "static"?: TestArgv }
export type EvaluationChecksReceipt = { "run_id": Identifier; "request_id": Identifier }
export type EvaluationEvidence = { "id": Identifier; "section": "task" | "identity" | "snapshot" | "tests" | "checks" | "diff" | "code" | "unavailable_code" | "audit" | "integration"; "subject_hash": Hash; "content": string; "next_after": Cursor; "has_more": boolean; "total_chars": number }
export type ExperienceData = { "title": string; "kind": "success" | "defect"; "pattern": string; "advice": string; "scope": { "direction": string; "extensions": Array<string>; "paths": Array<string>; "include_terms": Array<string>; "exclude_terms": Array<string>; "version_markers": Array<{ "path": string; "sha256": Hash }> } }
export type ExperienceSource = { "hash": Hash; "evaluation_id": Identifier; "run_id": Identifier; "task_id": Identifier; "subject_hash": Hash; "verdict": "pass" | "fail"; "offline": boolean }
export type ExperienceMatch = { "id": Identifier; "task_id": Identifier; "applies": boolean; "gaps": Array<string> }
export type Experience = { "id": Identifier; "project_id": Identifier; "source_evaluation_id": Identifier; "source": (ExperienceSource | null); "source_error": (string | null); "supersedes_id": (Identifier | null); "revision": Version; "version": Version; "hash": Hash; "data": ExperienceData; "status": "candidate" | "validated" | "active" | "degraded" | "retired" | "superseded"; "effective_status": "candidate" | "validated" | "active" | "degraded" | "retired" | "superseded"; "confidence": "candidate" | "applicability_validated" | "supported_by_feedback" | "disputed"; "validation": ({ "hash": Hash; "positive": Array<{ "task_id": Identifier; "goal": string; "applies": boolean; "gaps": Array<string> }>; "negative": Array<{ "task_id": Identifier; "goal": string; "applies": boolean; "gaps": Array<string> }> } | null); "feedback": Array<{ "run_id": Identifier; "evaluation_id": Identifier; "result_hash": Hash; "outcome": "helpful" | "not_helpful" | "harmful"; "reason": Reason; "source_error": (string | null) }>; "feedback_total": number; "created_at": string; "cursor"?: Cursor }
export type ExperienceSourceChoice = { "id": Identifier; "run_id": Identifier; "task_id": Identifier; "goal": string; "source": (ExperienceSource | null); "error": (string | null); "cursor": Cursor }
export type ExperienceUsage = { "run_id": Identifier; "task_id": Identifier; "goal": string; "cursor": Cursor }
export type ExperienceSummary = { "id": Identifier; "revision": Version; "effective_status": "candidate" | "validated" | "active" | "degraded" | "retired" | "superseded"; "data": { "title": string }; "source": ({ "offline": boolean } | null); "cursor": Cursor }
export interface IpcRequests {
  "projects:list": Record<string, never>
  "projects:add": Record<string, never>
  "agents:list": Record<string, never>
  "runtime:defaults": Record<string, never>
  "models:current": Record<string, never>
  "system:info": Record<string, never>
  "snapshots:create": Record<string, never>
  "snapshots:verify": Record<string, never>
  "snapshots:restore": Record<string, never>
  "snapshots:open": Record<string, never>
  "projects:open": { "id": Identifier }
  "runtime:status": { "id": Identifier }
  "runtime:recovery": { "id": Identifier }
  "delivery:stop": { "id": Identifier }
  "projects:rename": { "name": string; "version": Version; "requestId": Identifier }
  "agents:create": { "profile": Profile; "requestId": Identifier }
  "agents:revise": { "id": Identifier; "profile": Profile; "version": Version; "requestId": Identifier }
  "agents:archive": { "id": Identifier; "version": Version; "requestId": Identifier }
  "agents:replace": { "previous": Identifier; "successor": Identifier; "previousVersion": Version; "successorVersion": Version; "requestId": Identifier }
  "conversations:history": { "id": Identifier; "after": Cursor }
  "conversations:send": { "id": Identifier; "content": string; "requestId": Identifier }
  "tasks:list": { "agentId"?: Identifier }
  "tasks:create": { "agentId": Identifier; "goal": string; "writePaths": WritePaths; "testArgv": TestArgv; "requestId": Identifier }
  "tasks:decide": { "id": Identifier; "action": "retry" | "cancel"; "version": Version; "requestId": Identifier }
  "runtime:start": { "taskId": Identifier; "modelVersion": Version; "budget": RunBudget; "requestId": Identifier }
  "runtime:resume": { "id": Identifier; "requestId": Identifier }
  "chat:resume": { "id": Identifier; "requestId": Identifier }
  "runtime:control": { "id": Identifier; "action": "pause" | "cancel"; "requestId": Identifier }
  "chat:stop": { "id": Identifier; "action": "pause" | "cancel"; "requestId": Identifier }
  "runtime:events": { "id": Identifier; "after": Cursor }
  "runtime:resolve": { "id": Identifier; "operationId": Identifier; "workspaceHash": Hash; "processesStopped": true; "reason": Reason; "requestId": Identifier }
  "runtime:bind": { "id": Identifier; "modelVersion": Version; "requestId": Identifier }
  "models:save": { "model": Model; "key": Key; "version": ExpectedVersion; "requestId": Identifier }
  "models:reconnect": { "version": Version; "key": string }
  "models:maintain": { "version": Version }
  "chat:latest": { "conversationId": Identifier }
  "chat:start": { "messageId": Identifier; "requestId": Identifier }
  "delivery:command": DeliveryCommand
  "permissions:current": { "agentId"?: Identifier }
  "permissions:save": { "agentId"?: Identifier; "policy": (ToolPolicy | null); "version": ExpectedVersion; "requestId": Identifier }
  "discussions:decision_page": { "after": Cursor }
  "discussions:threads": Record<string, never>
  "discussions:create": { "title": string; "participants": Array<Identifier>; "taskId": (Identifier | null); "requestId": Identifier }
  "discussions:join": { "threadId": Identifier; "agentId": Identifier; "version": Version; "requestId": Identifier }
  "discussions:close": { "threadId": Identifier; "version": Version; "requestId": Identifier }
  "discussions:history": { "threadId": Identifier; "after": Cursor }
  "discussions:send": { "threadId": Identifier; "content": string; "requestId": Identifier }
  "discussions:share": { "threadId": Identifier; "messageId": Identifier; "requestId": Identifier }
  "discussions:propose": { "proposal": DecisionProposal; "requestId": Identifier }
  "discussions:resolve": { "decisionId": Identifier; "action": "approve" | "reject"; "targetHash": Hash; "reason": Reason; "requestId": Identifier }
  "discussions:decisions": Record<string, never>
  "discussions:review": { "decisionId": Identifier; "after": number }
  "planning:dispatch": { "taskId": Identifier; "version": Version; "profileVersion": Version; "modelVersion": Version; "budget": BudgetOverrides; "requestId": Identifier }
  "planning:plan": { "taskId": Identifier }
  "planning:depend": { "taskId": Identifier; "dependsOn": Identifier; "version": Version; "requestId": Identifier }
  "planning:assign": { "taskId": Identifier; "agentId": Identifier; "version": Version; "requestId": Identifier }
  "planning:requirements": { "taskId": Identifier; "requirements": TaskRequirements; "version": Version; "requestId": Identifier }
  "planning:capacity": Record<string, never>
  "planning:configure_capacity": { "maxActive": number; "version": ExpectedVersion; "requestId": Identifier }
  "evaluation:evidence": { "id": Identifier; "section": "task" | "identity" | "snapshot" | "tests" | "checks" | "diff" | "code" | "unavailable_code" | "audit" | "integration"; "after": Cursor }
  "evaluation:start": { "runId": Identifier; "modelVersion": Version; "checks": Array<"tests" | "build" | "types" | "static">; "parentId": (Identifier | null); "reason": (string | null); "requestId": Identifier; "commands"?: EvaluationCheckCommands }
  "evaluation:status": { "id": Identifier }
  "evaluation:history": { "runId": Identifier; "after": Cursor }
  "evaluation:settle": { "id": Identifier; "processesStopped": true; "reason": Reason; "requestId": Identifier }
  "learning:list": { "after": Cursor }
  "learning:get": { "id": Identifier }
  "learning:sources": { "after": Cursor }
  "learning:usage": { "id": Identifier; "after": Cursor }
  "learning:match": { "id": Identifier; "taskId": Identifier }
  "learning:propose": { "evaluationId": Identifier; "data": ExperienceData; "supersedesId": (Identifier | null); "requestId": Identifier }
  "learning:validate": { "id": Identifier; "positiveTasks": Array<Identifier>; "negativeTasks": Array<Identifier>; "version": Version; "requestId": Identifier }
  "learning:activate": { "id": Identifier; "validationHash": Hash; "version": Version; "reason": Reason; "requestId": Identifier }
  "learning:retire": { "id": Identifier; "version": Version; "reason": Reason; "requestId": Identifier }
  "learning:feedback": { "id": Identifier; "runId": Identifier; "evaluationId": Identifier; "outcome": "helpful" | "not_helpful" | "harmful"; "reason": Reason; "version": Version; "requestId": Identifier }
  "learning:reconcile": { "requestId": Identifier }
}
export interface GatewayRequests {
  "projects.list": Record<string, never>
  "projects.get": { "project_id": Identifier }
  "projects.register": { "repo": string; "name": string; "request_id": Identifier }
  "projects.rename": { "project_id": Identifier; "name": string; "expected_version": Version; "request_id": Identifier }
  "agents.list": { "project_id": Identifier }
  "agents.get": { "project_id": Identifier; "agent_id": Identifier }
  "agents.create": { "project_id": Identifier; "profile": Profile; "request_id": Identifier }
  "agents.revise": { "project_id": Identifier; "agent_id": Identifier; "profile": Profile; "expected_version": Version; "request_id": Identifier }
  "agents.archive": { "project_id": Identifier; "agent_id": Identifier; "expected_version": Version; "request_id": Identifier }
  "agents.replace_architect": { "project_id": Identifier; "previous_id": Identifier; "successor_id": Identifier; "previous_version": Version; "successor_version": Version; "request_id": Identifier }
  "conversations.history": { "project_id": Identifier; "conversation_id": Identifier; "after"?: Cursor; "limit"?: number }
  "conversations.send": { "project_id": Identifier; "conversation_id": Identifier; "content": string; "request_id": Identifier }
  "tasks.list": { "project_id": Identifier; "agent_id"?: (Identifier | null) }
  "tasks.create": { "project_id": Identifier; "agent_id": Identifier; "goal": string; "write_paths": WritePaths; "test_argv": TestArgv; "request_id": Identifier }
  "tasks.decide": { "project_id": Identifier; "task_id": Identifier; "action": "retry" | "cancel"; "expected_version": Version; "request_id": Identifier }
  "runtime.defaults": { "project_id": Identifier }
  "runtime.status": { "project_id": Identifier; "run_id": Identifier }
  "runtime.config": { "project_id": Identifier; "run_id": Identifier }
  "runtime.recovery": { "project_id": Identifier; "run_id": Identifier }
  "runtime.start": { "project_id": Identifier; "task_id": Identifier; "model_version": Version; "request_id": Identifier; "budget"?: BudgetOverrides }
  "runtime.resume": { "project_id": Identifier; "run_id": Identifier; "request_id": Identifier }
  "runtime.control": { "project_id": Identifier; "run_id": Identifier; "action": "pause" | "cancel"; "request_id": Identifier }
  "runtime.settle": { "project_id": Identifier; "run_id": Identifier; "reason"?: Reason }
  "runtime.bind_model": { "project_id": Identifier; "run_id": Identifier; "model_version": Version; "request_id": Identifier }
  "runtime.events": { "project_id": Identifier; "run_id": Identifier; "after"?: Cursor; "limit"?: number }
  "runtime.resolve_test": { "project_id": Identifier; "run_id": Identifier; "operation_id": Identifier; "expected_workspace_hash": Hash; "processes_stopped": true; "reason": Reason; "request_id": Identifier }
  "models.current": { "project_id": Identifier }
  "models.get": { "project_id": Identifier; "version": Version }
  "models.configure": { "project_id": Identifier; "model": Model; "credential_ref": CredentialRef; "expected_version": ExpectedVersion; "request_id": Identifier }
  "chat.prepare": { "project_id": Identifier; "message_id": Identifier; "request_id": Identifier }
  "chat.status": { "project_id": Identifier; "turn_id": Identifier }
  "chat.latest": { "project_id": Identifier; "conversation_id": Identifier }
  "chat.queue": { "project_id": Identifier; "turn_id": Identifier; "request_id": Identifier }
  "chat.stop": { "project_id": Identifier; "turn_id": Identifier; "action": "pause" | "cancel"; "request_id": Identifier }
  "chat.settle": { "project_id": Identifier; "turn_id": Identifier; "reason"?: Reason }
  "permissions.current": { "project_id": Identifier; "agent_id"?: (Identifier | null) }
  "permissions.configure": { "project_id": Identifier; "agent_id"?: (Identifier | null); "policy": (ToolPolicy | null); "expected_version": ExpectedVersion; "request_id": Identifier }
  "discussions.decision_page": { "project_id": Identifier; "after"?: Cursor }
  "discussions.threads": { "project_id": Identifier }
  "discussions.create": { "project_id": Identifier; "title": string; "participants": Array<Identifier>; "task_id": (Identifier | null); "request_id": Identifier }
  "discussions.join": { "project_id": Identifier; "thread_id": Identifier; "agent_id": Identifier; "expected_version": Version; "request_id": Identifier }
  "discussions.close": { "project_id": Identifier; "thread_id": Identifier; "expected_version": Version; "request_id": Identifier }
  "discussions.history": { "project_id": Identifier; "thread_id": Identifier; "after": Cursor }
  "discussions.send": { "project_id": Identifier; "thread_id": Identifier; "content": string; "request_id": Identifier }
  "discussions.share": { "project_id": Identifier; "thread_id": Identifier; "message_id": Identifier; "request_id": Identifier }
  "discussions.propose": { "project_id": Identifier; "thread_id": Identifier; "content": string; "message_ids": Array<Identifier>; "artifact_ids": Array<Identifier>; "expected_project_version": Version; "expected_thread_version": Version; "expected_task_version": (Version | null); "supersedes_id": (Identifier | null); "request_id": Identifier }
  "discussions.resolve": { "project_id": Identifier; "decision_id": Identifier; "action": "approve" | "reject"; "target_hash": Hash; "reason": Reason; "request_id": Identifier }
  "discussions.decisions": { "project_id": Identifier }
  "discussions.review": { "project_id": Identifier; "decision_id": Identifier; "after"?: number }
  "planning.dispatch": { "project_id": Identifier; "task_id": Identifier; "expected_version": Version; "profile_version": Version; "model_version": Version; "budget": BudgetOverrides; "request_id": Identifier }
  "planning.plan": { "project_id": Identifier; "task_id": Identifier }
  "planning.depend": { "project_id": Identifier; "task_id": Identifier; "depends_on_task_id": Identifier; "expected_version": Version; "request_id": Identifier }
  "planning.assign": { "project_id": Identifier; "task_id": Identifier; "agent_id": Identifier; "expected_version": Version; "request_id": Identifier }
  "planning.requirements": { "project_id": Identifier; "task_id": Identifier; "requirements": TaskRequirements; "expected_version": Version; "request_id": Identifier }
  "planning.capacity": { "project_id": Identifier }
  "planning.configure_capacity": { "project_id": Identifier; "max_active": number; "expected_version": ExpectedVersion; "request_id": Identifier }
  "evaluation.evidence": { "project_id": Identifier; "key": Identifier; "section": "task" | "identity" | "snapshot" | "tests" | "checks" | "diff" | "code" | "unavailable_code" | "audit" | "integration"; "after": Cursor }
  "evaluation.prepare": { "project_id": Identifier; "run_id": Identifier; "model_version": Version; "required_checks": Array<"tests" | "build" | "types" | "static">; "parent_id": (Identifier | null); "appeal_reason": (string | null); "request_id": Identifier; "check_request_id"?: Identifier }
  "evaluation.status": { "project_id": Identifier; "key": Identifier }
  "evaluation.history": { "project_id": Identifier; "run_id": Identifier; "after": Cursor }
  "evaluation.settle": { "project_id": Identifier; "key": Identifier; "processes_stopped": true; "reason": Reason; "request_id": Identifier }
  "evaluation.config": { "project_id": Identifier; "key": Identifier }
  "evaluation.claim": { "project_id": Identifier; "key": Identifier }
  "evaluation.complete": { "project_id": Identifier; "key": Identifier; "token": Identifier; "report_json": (string | null); "error": ("MODEL_REVIEW_INCOMPLETE" | "HARD_GATE_NOT_PASSED" | null) }
  "learning.list": { "project_id": Identifier; "after": Cursor }
  "learning.get": { "project_id": Identifier; "experience_id": Identifier }
  "learning.sources": { "project_id": Identifier; "after": Cursor }
  "learning.usage": { "project_id": Identifier; "experience_id": Identifier; "after": Cursor }
  "learning.match": { "project_id": Identifier; "experience_id": Identifier; "task_id": Identifier }
  "learning.propose": { "project_id": Identifier; "evaluation_id": Identifier; "data": ExperienceData; "supersedes_id": (Identifier | null); "request_id": Identifier }
  "learning.validate": { "project_id": Identifier; "experience_id": Identifier; "positive_tasks": Array<Identifier>; "negative_tasks": Array<Identifier>; "expected_version": Version; "request_id": Identifier }
  "learning.activate": { "project_id": Identifier; "experience_id": Identifier; "validation_hash": Hash; "expected_version": Version; "reason": Reason; "request_id": Identifier }
  "learning.retire": { "project_id": Identifier; "experience_id": Identifier; "expected_version": Version; "reason": Reason; "request_id": Identifier }
  "learning.feedback": { "project_id": Identifier; "experience_id": Identifier; "run_id": Identifier; "evaluation_id": Identifier; "outcome": "helpful" | "not_helpful" | "harmful"; "reason": Reason; "expected_version": Version; "request_id": Identifier }
  "learning.reconcile": { "project_id": Identifier; "request_id": Identifier }
}
export interface DeliveryRequests {
  "overview": Record<string, never>
  "candidate.review": Record<string, never>
  "candidate.commit": { "review_hash": Hash; "request_id": Identifier }
  "integration.review": { "target_branch": string }
  "integration.apply": { "review_hash": Hash; "request_id": Identifier }
  "delivery.resume": { "delivery_id": Identifier }
  "delivery.abandon": { "delivery_id": Identifier; "request_id": Identifier; "reason": Reason; "processes_stopped": true }
  "queue.overview": Record<string, never>
  "queue.reconcile": Record<string, never>
  "queue.request": { "target_branch": string; "expected_version": Version; "request_id": Identifier }
  "queue.review": { "queue_id": Identifier }
  "queue.apply": { "queue_id": Identifier; "review_hash": Hash; "request_id": Identifier }
  "queue.resume": { "queue_id": Identifier; "request_id": Identifier }
  "queue.cancel": { "queue_id": Identifier; "reason": Reason; "request_id": Identifier }
  "evaluation.checks": { "request_id": Identifier; "commands": EvaluationCheckCommands }
}
export interface IpcResponses {
  "projects:list": Array<Project>
  "projects:open": Project
  "projects:rename": Project
  "agents:list": Array<Agent>
  "agents:create": { "agent_id": Identifier }
  "agents:revise": Agent
  "agents:archive": Agent
  "agents:replace": { "previous": Agent; "successor": Agent }
  "conversations:history": { "conversation_id": Identifier; "messages": Array<Message>; "has_more": boolean; "next_after": number }
  "conversations:send": UserMessage
  "tasks:list": Array<Task>
  "tasks:create": { "task_id": Identifier }
  "tasks:decide": { "task_id": Identifier }
  "runtime:defaults": { "test_argv": TestArgv; "budget": RunBudget }
  "runtime:start": RunStatus
  "runtime:resume": RunStatus
  "runtime:control": RunStatus
  "runtime:status": RunStatus
  "runtime:events": { "events": Array<RunEvent>; "has_more": boolean; "next_after": number }
  "runtime:recovery": Recovery
  "runtime:resolve": { "run_id": Identifier; "operation_id": Identifier; "status": "failed"; "result": TestInterrupted }
  "runtime:bind": RunStatus
  "chat:latest": (ChatTurn | null)
  "chat:start": ChatTurn
  "chat:resume": ChatTurn
  "chat:stop": ChatTurn
  "snapshots:create": (SnapshotSummary | null)
  "snapshots:verify": (SnapshotSummary | null)
  "snapshots:restore": (SnapshotSummary | null)
  "snapshots:open": null
  "projects:add": ({ "project_id": Identifier } | null)
  "models:current": ModelConfig
  "models:save": ModelConfig
  "models:reconnect": ModelConfig
  "models:maintain": { "version": Version; "updated": boolean }
  "delivery:command": DeliveryValue
  "delivery:stop": null
  "system:info": { "version": string; "platform": "win32" | "darwin" | "linux"; "data_path": string }
  "permissions:current": ToolPolicyView
  "permissions:save": ToolPolicyView
  "discussions:decision_page": DecisionPage
  "discussions:threads": Array<DiscussionThread>
  "discussions:create": { "thread_id": Identifier; "version": Version }
  "discussions:join": { "thread_id": Identifier; "version": Version; "status": "open" }
  "discussions:close": { "thread_id": Identifier; "version": Version; "status": "closed" }
  "discussions:history": DiscussionHistory
  "discussions:send": { "message_id": Identifier; "thread_id": Identifier; "sequence": number }
  "discussions:share": { "message_id": Identifier; "thread_id": Identifier; "sequence": number }
  "discussions:propose": { "decision_id": Identifier; "hash": Hash; "status": "proposed" }
  "discussions:resolve": { "decision_id": Identifier; "status": "approved" | "rejected"; "project_version": Version }
  "discussions:decisions": Array<DecisionRecord>
  "discussions:review": DecisionReview
  "planning:dispatch": RunStatus
  "planning:plan": TaskPlan
  "planning:depend": { "task_id": Identifier; "depends_on_task_id": Identifier; "version": Version; "created": boolean }
  "planning:assign": { "task_id": Identifier; "agent_id": Identifier; "version": Version }
  "planning:requirements": { "task_id": Identifier; "version": Version; "requirements": TaskRequirements }
  "planning:capacity": DispatchCapacity
  "planning:configure_capacity": DispatchCapacity
  "evaluation:evidence": EvaluationEvidence
  "evaluation:start": EvaluationStatus
  "evaluation:status": EvaluationStatus
  "evaluation:history": Array<EvaluationStatus>
  "evaluation:settle": EvaluationRecord
  "learning:list": Array<ExperienceSummary>
  "learning:get": Experience
  "learning:sources": Array<ExperienceSourceChoice>
  "learning:usage": Array<ExperienceUsage>
  "learning:match": ExperienceMatch
  "learning:propose": Experience
  "learning:validate": Experience
  "learning:activate": Experience
  "learning:retire": Experience
  "learning:feedback": Experience
  "learning:reconcile": { "project_id": Identifier; "degraded": Array<Identifier> }
}
export interface GatewayResponses {
  "projects.list": Array<Project>
  "projects.get": Project
  "projects.rename": Project
  "projects.register": { "project_id": Identifier }
  "agents.list": Array<Agent>
  "agents.get": Agent
  "agents.create": { "agent_id": Identifier }
  "agents.revise": Agent
  "agents.archive": Agent
  "agents.replace_architect": { "previous": Agent; "successor": Agent }
  "conversations.history": { "conversation_id": Identifier; "messages": Array<Message>; "has_more": boolean; "next_after": number }
  "conversations.send": UserMessage
  "tasks.list": Array<Task>
  "tasks.create": { "task_id": Identifier }
  "tasks.decide": { "task_id": Identifier }
  "runtime.defaults": { "test_argv": TestArgv; "budget": RunBudget }
  "runtime.status": RunStatus
  "runtime.start": RunStatus
  "runtime.resume": RunStatus
  "runtime.control": RunStatus
  "runtime.settle": RunStatus
  "runtime.bind_model": RunStatus
  "runtime.config": (ModelSnapshot | null)
  "runtime.recovery": Recovery
  "runtime.events": { "events": Array<RunEvent>; "has_more": boolean; "next_after": number }
  "runtime.resolve_test": { "run_id": Identifier; "operation_id": Identifier; "status": "failed"; "result": TestInterrupted }
  "models.current": PrivateModelConfig
  "models.get": PrivateModelConfig
  "models.configure": PrivateModelConfig
  "chat.prepare": ChatTurn
  "chat.status": ChatTurn
  "chat.queue": ChatTurn
  "chat.stop": ChatTurn
  "chat.settle": ChatTurn
  "chat.latest": (ChatTurn | null)
  "permissions.current": ToolPolicyView
  "permissions.configure": ToolPolicyView
  "discussions.decision_page": DecisionPage
  "discussions.threads": Array<DiscussionThread>
  "discussions.create": { "thread_id": Identifier; "version": Version }
  "discussions.join": { "thread_id": Identifier; "version": Version; "status": "open" }
  "discussions.close": { "thread_id": Identifier; "version": Version; "status": "closed" }
  "discussions.history": DiscussionHistory
  "discussions.send": { "message_id": Identifier; "thread_id": Identifier; "sequence": number }
  "discussions.share": { "message_id": Identifier; "thread_id": Identifier; "sequence": number }
  "discussions.propose": { "decision_id": Identifier; "hash": Hash; "status": "proposed" }
  "discussions.resolve": { "decision_id": Identifier; "status": "approved" | "rejected"; "project_version": Version }
  "discussions.decisions": Array<DecisionRecord>
  "discussions.review": DecisionReview
  "planning.dispatch": RunStatus
  "planning.plan": TaskPlan
  "planning.depend": { "task_id": Identifier; "depends_on_task_id": Identifier; "version": Version; "created": boolean }
  "planning.assign": { "task_id": Identifier; "agent_id": Identifier; "version": Version }
  "planning.requirements": { "task_id": Identifier; "version": Version; "requirements": TaskRequirements }
  "planning.capacity": DispatchCapacity
  "planning.configure_capacity": DispatchCapacity
  "evaluation.evidence": EvaluationEvidence
  "evaluation.prepare": { "id": Identifier; "run_id": Identifier; "subject_hash": Hash; "parent_id": (Identifier | null) }
  "evaluation.status": EvaluationStatus
  "evaluation.history": Array<EvaluationStatus>
  "evaluation.settle": EvaluationRecord
  "evaluation.config": (ModelSnapshot | null)
  "evaluation.claim": { "id": Identifier; "token": Identifier; "eligible": boolean; "bundle_json": string }
  "evaluation.complete": EvaluationRecord
  "learning.list": Array<ExperienceSummary>
  "learning.get": Experience
  "learning.sources": Array<ExperienceSourceChoice>
  "learning.usage": Array<ExperienceUsage>
  "learning.match": ExperienceMatch
  "learning.propose": Experience
  "learning.validate": Experience
  "learning.activate": Experience
  "learning.retire": Experience
  "learning.feedback": Experience
  "learning.reconcile": { "project_id": Identifier; "degraded": Array<Identifier> }
}
export interface DeliveryResponses {
  "overview": DeliveryOverview
  "candidate.review": CandidateReview
  "candidate.commit": CommitResult
  "integration.review": IntegrationReview
  "integration.apply": IntegrationResult
  "delivery.resume": (CommitResult | IntegrationResult)
  "delivery.abandon": AbandonResult
  "queue.overview": QueueOverview
  "queue.reconcile": QueueOverview
  "queue.request": QueueRequested
  "queue.review": QueueReview
  "queue.apply": QueueItem
  "queue.resume": QueueItem
  "queue.cancel": QueueItem
  "evaluation.checks": EvaluationChecksReceipt
}
export interface ProtocolMessages {
  "runtime.event": RunEvent
  "chat.event": ChatEvent
  "credential": { "api_key": Key }
  "bridge.request": ({ "schema_version": number; "id": Identifier; "method": "projects.list"; "params": Record<string, never> } | { "schema_version": number; "id": Identifier; "method": "projects.get"; "params": { "project_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "projects.register"; "params": { "repo": string; "name": string; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "projects.rename"; "params": { "project_id": Identifier; "name": string; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "agents.list"; "params": { "project_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "agents.get"; "params": { "project_id": Identifier; "agent_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "agents.create"; "params": { "project_id": Identifier; "profile": Profile; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "agents.revise"; "params": { "project_id": Identifier; "agent_id": Identifier; "profile": Profile; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "agents.archive"; "params": { "project_id": Identifier; "agent_id": Identifier; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "agents.replace_architect"; "params": { "project_id": Identifier; "previous_id": Identifier; "successor_id": Identifier; "previous_version": Version; "successor_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "conversations.history"; "params": { "project_id": Identifier; "conversation_id": Identifier; "after"?: Cursor; "limit"?: number } } | { "schema_version": number; "id": Identifier; "method": "conversations.send"; "params": { "project_id": Identifier; "conversation_id": Identifier; "content": string; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "tasks.list"; "params": { "project_id": Identifier; "agent_id"?: (Identifier | null) } } | { "schema_version": number; "id": Identifier; "method": "tasks.create"; "params": { "project_id": Identifier; "agent_id": Identifier; "goal": string; "write_paths": WritePaths; "test_argv": TestArgv; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "tasks.decide"; "params": { "project_id": Identifier; "task_id": Identifier; "action": "retry" | "cancel"; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "runtime.defaults"; "params": { "project_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "runtime.status"; "params": { "project_id": Identifier; "run_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "runtime.config"; "params": { "project_id": Identifier; "run_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "runtime.recovery"; "params": { "project_id": Identifier; "run_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "runtime.start"; "params": { "project_id": Identifier; "task_id": Identifier; "model_version": Version; "request_id": Identifier; "budget"?: BudgetOverrides } } | { "schema_version": number; "id": Identifier; "method": "runtime.resume"; "params": { "project_id": Identifier; "run_id": Identifier; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "runtime.control"; "params": { "project_id": Identifier; "run_id": Identifier; "action": "pause" | "cancel"; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "runtime.settle"; "params": { "project_id": Identifier; "run_id": Identifier; "reason"?: Reason } } | { "schema_version": number; "id": Identifier; "method": "runtime.bind_model"; "params": { "project_id": Identifier; "run_id": Identifier; "model_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "runtime.events"; "params": { "project_id": Identifier; "run_id": Identifier; "after"?: Cursor; "limit"?: number } } | { "schema_version": number; "id": Identifier; "method": "runtime.resolve_test"; "params": { "project_id": Identifier; "run_id": Identifier; "operation_id": Identifier; "expected_workspace_hash": Hash; "processes_stopped": true; "reason": Reason; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "models.current"; "params": { "project_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "models.get"; "params": { "project_id": Identifier; "version": Version } } | { "schema_version": number; "id": Identifier; "method": "models.configure"; "params": { "project_id": Identifier; "model": Model; "credential_ref": CredentialRef; "expected_version": ExpectedVersion; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "chat.prepare"; "params": { "project_id": Identifier; "message_id": Identifier; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "chat.status"; "params": { "project_id": Identifier; "turn_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "chat.latest"; "params": { "project_id": Identifier; "conversation_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "chat.queue"; "params": { "project_id": Identifier; "turn_id": Identifier; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "chat.stop"; "params": { "project_id": Identifier; "turn_id": Identifier; "action": "pause" | "cancel"; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "chat.settle"; "params": { "project_id": Identifier; "turn_id": Identifier; "reason"?: Reason } } | { "schema_version": number; "id": Identifier; "method": "permissions.current"; "params": { "project_id": Identifier; "agent_id"?: (Identifier | null) } } | { "schema_version": number; "id": Identifier; "method": "permissions.configure"; "params": { "project_id": Identifier; "agent_id"?: (Identifier | null); "policy": (ToolPolicy | null); "expected_version": ExpectedVersion; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "discussions.decision_page"; "params": { "project_id": Identifier; "after"?: Cursor } } | { "schema_version": number; "id": Identifier; "method": "discussions.threads"; "params": { "project_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "discussions.create"; "params": { "project_id": Identifier; "title": string; "participants": Array<Identifier>; "task_id": (Identifier | null); "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "discussions.join"; "params": { "project_id": Identifier; "thread_id": Identifier; "agent_id": Identifier; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "discussions.close"; "params": { "project_id": Identifier; "thread_id": Identifier; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "discussions.history"; "params": { "project_id": Identifier; "thread_id": Identifier; "after": Cursor } } | { "schema_version": number; "id": Identifier; "method": "discussions.send"; "params": { "project_id": Identifier; "thread_id": Identifier; "content": string; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "discussions.share"; "params": { "project_id": Identifier; "thread_id": Identifier; "message_id": Identifier; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "discussions.propose"; "params": { "project_id": Identifier; "thread_id": Identifier; "content": string; "message_ids": Array<Identifier>; "artifact_ids": Array<Identifier>; "expected_project_version": Version; "expected_thread_version": Version; "expected_task_version": (Version | null); "supersedes_id": (Identifier | null); "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "discussions.resolve"; "params": { "project_id": Identifier; "decision_id": Identifier; "action": "approve" | "reject"; "target_hash": Hash; "reason": Reason; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "discussions.decisions"; "params": { "project_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "discussions.review"; "params": { "project_id": Identifier; "decision_id": Identifier; "after"?: number } } | { "schema_version": number; "id": Identifier; "method": "planning.dispatch"; "params": { "project_id": Identifier; "task_id": Identifier; "expected_version": Version; "profile_version": Version; "model_version": Version; "budget": BudgetOverrides; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "planning.plan"; "params": { "project_id": Identifier; "task_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "planning.depend"; "params": { "project_id": Identifier; "task_id": Identifier; "depends_on_task_id": Identifier; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "planning.assign"; "params": { "project_id": Identifier; "task_id": Identifier; "agent_id": Identifier; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "planning.requirements"; "params": { "project_id": Identifier; "task_id": Identifier; "requirements": TaskRequirements; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "planning.capacity"; "params": { "project_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "planning.configure_capacity"; "params": { "project_id": Identifier; "max_active": number; "expected_version": ExpectedVersion; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "evaluation.evidence"; "params": { "project_id": Identifier; "key": Identifier; "section": "task" | "identity" | "snapshot" | "tests" | "checks" | "diff" | "code" | "unavailable_code" | "audit" | "integration"; "after": Cursor } } | { "schema_version": number; "id": Identifier; "method": "evaluation.prepare"; "params": { "project_id": Identifier; "run_id": Identifier; "model_version": Version; "required_checks": Array<"tests" | "build" | "types" | "static">; "parent_id": (Identifier | null); "appeal_reason": (string | null); "request_id": Identifier; "check_request_id"?: Identifier } } | { "schema_version": number; "id": Identifier; "method": "evaluation.status"; "params": { "project_id": Identifier; "key": Identifier } } | { "schema_version": number; "id": Identifier; "method": "evaluation.history"; "params": { "project_id": Identifier; "run_id": Identifier; "after": Cursor } } | { "schema_version": number; "id": Identifier; "method": "evaluation.settle"; "params": { "project_id": Identifier; "key": Identifier; "processes_stopped": true; "reason": Reason; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "evaluation.config"; "params": { "project_id": Identifier; "key": Identifier } } | { "schema_version": number; "id": Identifier; "method": "evaluation.claim"; "params": { "project_id": Identifier; "key": Identifier } } | { "schema_version": number; "id": Identifier; "method": "evaluation.complete"; "params": { "project_id": Identifier; "key": Identifier; "token": Identifier; "report_json": (string | null); "error": ("MODEL_REVIEW_INCOMPLETE" | "HARD_GATE_NOT_PASSED" | null) } } | { "schema_version": number; "id": Identifier; "method": "learning.list"; "params": { "project_id": Identifier; "after": Cursor } } | { "schema_version": number; "id": Identifier; "method": "learning.get"; "params": { "project_id": Identifier; "experience_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "learning.sources"; "params": { "project_id": Identifier; "after": Cursor } } | { "schema_version": number; "id": Identifier; "method": "learning.usage"; "params": { "project_id": Identifier; "experience_id": Identifier; "after": Cursor } } | { "schema_version": number; "id": Identifier; "method": "learning.match"; "params": { "project_id": Identifier; "experience_id": Identifier; "task_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "learning.propose"; "params": { "project_id": Identifier; "evaluation_id": Identifier; "data": ExperienceData; "supersedes_id": (Identifier | null); "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "learning.validate"; "params": { "project_id": Identifier; "experience_id": Identifier; "positive_tasks": Array<Identifier>; "negative_tasks": Array<Identifier>; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "learning.activate"; "params": { "project_id": Identifier; "experience_id": Identifier; "validation_hash": Hash; "expected_version": Version; "reason": Reason; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "learning.retire"; "params": { "project_id": Identifier; "experience_id": Identifier; "expected_version": Version; "reason": Reason; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "learning.feedback"; "params": { "project_id": Identifier; "experience_id": Identifier; "run_id": Identifier; "evaluation_id": Identifier; "outcome": "helpful" | "not_helpful" | "harmful"; "reason": Reason; "expected_version": Version; "request_id": Identifier } } | { "schema_version": number; "id": Identifier; "method": "learning.reconcile"; "params": { "project_id": Identifier; "request_id": Identifier } })
  "bridge.error": { "schema_version": number; "id": (Identifier | null); "ok": false; "error": ErrorInfo }
  "delivery.request": ({ "project_id": Identifier; "run_id": Identifier; "action": "overview"; "params": Record<string, never> } | { "project_id": Identifier; "run_id": Identifier; "action": "candidate.review"; "params": Record<string, never> } | { "project_id": Identifier; "run_id": Identifier; "action": "candidate.commit"; "params": { "review_hash": Hash; "request_id": Identifier } } | { "project_id": Identifier; "run_id": Identifier; "action": "integration.review"; "params": { "target_branch": string } } | { "project_id": Identifier; "run_id": Identifier; "action": "integration.apply"; "params": { "review_hash": Hash; "request_id": Identifier } } | { "project_id": Identifier; "run_id": Identifier; "action": "delivery.resume"; "params": { "delivery_id": Identifier } } | { "project_id": Identifier; "run_id": Identifier; "action": "delivery.abandon"; "params": { "delivery_id": Identifier; "request_id": Identifier; "reason": Reason; "processes_stopped": true } } | { "project_id": Identifier; "run_id": Identifier; "action": "queue.overview"; "params": Record<string, never> } | { "project_id": Identifier; "run_id": Identifier; "action": "queue.reconcile"; "params": Record<string, never> } | { "project_id": Identifier; "run_id": Identifier; "action": "queue.request"; "params": { "target_branch": string; "expected_version": Version; "request_id": Identifier } } | { "project_id": Identifier; "run_id": Identifier; "action": "queue.review"; "params": { "queue_id": Identifier } } | { "project_id": Identifier; "run_id": Identifier; "action": "queue.apply"; "params": { "queue_id": Identifier; "review_hash": Hash; "request_id": Identifier } } | { "project_id": Identifier; "run_id": Identifier; "action": "queue.resume"; "params": { "queue_id": Identifier; "request_id": Identifier } } | { "project_id": Identifier; "run_id": Identifier; "action": "queue.cancel"; "params": { "queue_id": Identifier; "reason": Reason; "request_id": Identifier } } | { "project_id": Identifier; "run_id": Identifier; "action": "evaluation.checks"; "params": { "request_id": Identifier; "commands": EvaluationCheckCommands } })
  "delivery.response": ({ "ok": true; "value": DeliveryValue } | { "ok": false; "error": ErrorInfo })
  "run.finished": ({ "type": "finished"; "ok": true; "run_id": Identifier; "state": "created" | "running" | "recovering" | "paused" | "completed" | "failed" | "cancelled" } | { "type": "finished"; "ok": false; "run_id": Identifier; "code": string })
  "chat.finished": ({ "type": "finished"; "ok": true; "turn_id": Identifier; "state": "queued" | "running" | "paused" | "completed" | "cancelled" } | { "type": "finished"; "ok": false; "turn_id": Identifier; "code": string })
  "evaluation.response": ({ "ok": true; "subject_hash": Hash; "report": EvaluationReport } | { "ok": false; "code": "EVALUATION_WORKER_FAILED" })
}

export type DeliveryAction = keyof DeliveryRequests

export type Result<T> = { ok: true; value: T } | { ok: false; error: ErrorInfo }
export interface StudioApi {
  projects: {
    list(): Promise<Result<IpcResponses["projects:list"]>>
    add(): Promise<Result<IpcResponses["projects:add"]>>
    open(id: IpcRequests["projects:open"]["id"]): Promise<Result<IpcResponses["projects:open"]>>
    rename(name: IpcRequests["projects:rename"]["name"], version: IpcRequests["projects:rename"]["version"], requestId: IpcRequests["projects:rename"]["requestId"]): Promise<Result<IpcResponses["projects:rename"]>>
  }
  agents: {
    list(): Promise<Result<IpcResponses["agents:list"]>>
    create(profile: IpcRequests["agents:create"]["profile"], requestId: IpcRequests["agents:create"]["requestId"]): Promise<Result<IpcResponses["agents:create"]>>
    revise(id: IpcRequests["agents:revise"]["id"], profile: IpcRequests["agents:revise"]["profile"], version: IpcRequests["agents:revise"]["version"], requestId: IpcRequests["agents:revise"]["requestId"]): Promise<Result<IpcResponses["agents:revise"]>>
    archive(id: IpcRequests["agents:archive"]["id"], version: IpcRequests["agents:archive"]["version"], requestId: IpcRequests["agents:archive"]["requestId"]): Promise<Result<IpcResponses["agents:archive"]>>
    replaceArchitect(previous: IpcRequests["agents:replace"]["previous"], successor: IpcRequests["agents:replace"]["successor"], previousVersion: IpcRequests["agents:replace"]["previousVersion"], successorVersion: IpcRequests["agents:replace"]["successorVersion"], requestId: IpcRequests["agents:replace"]["requestId"]): Promise<Result<IpcResponses["agents:replace"]>>
  }
  conversations: {
    history(id: IpcRequests["conversations:history"]["id"], after?: IpcRequests["conversations:history"]["after"]): Promise<Result<IpcResponses["conversations:history"]>>
    send(id: IpcRequests["conversations:send"]["id"], content: IpcRequests["conversations:send"]["content"], requestId: IpcRequests["conversations:send"]["requestId"]): Promise<Result<IpcResponses["conversations:send"]>>
  }
  tasks: {
    list(agentId?: IpcRequests["tasks:list"]["agentId"]): Promise<Result<IpcResponses["tasks:list"]>>
    create(agentId: IpcRequests["tasks:create"]["agentId"], goal: IpcRequests["tasks:create"]["goal"], writePaths: IpcRequests["tasks:create"]["writePaths"], testArgv: IpcRequests["tasks:create"]["testArgv"], requestId: IpcRequests["tasks:create"]["requestId"]): Promise<Result<IpcResponses["tasks:create"]>>
    decide(id: IpcRequests["tasks:decide"]["id"], action: IpcRequests["tasks:decide"]["action"], version: IpcRequests["tasks:decide"]["version"], requestId: IpcRequests["tasks:decide"]["requestId"]): Promise<Result<IpcResponses["tasks:decide"]>>
  }
  runtime: {
    defaults(): Promise<Result<IpcResponses["runtime:defaults"]>>
    start(taskId: IpcRequests["runtime:start"]["taskId"], modelVersion: IpcRequests["runtime:start"]["modelVersion"], budget: IpcRequests["runtime:start"]["budget"], requestId: IpcRequests["runtime:start"]["requestId"]): Promise<Result<IpcResponses["runtime:start"]>>
    resume(id: IpcRequests["runtime:resume"]["id"], requestId: IpcRequests["runtime:resume"]["requestId"]): Promise<Result<IpcResponses["runtime:resume"]>>
    control(id: IpcRequests["runtime:control"]["id"], action: IpcRequests["runtime:control"]["action"], requestId: IpcRequests["runtime:control"]["requestId"]): Promise<Result<IpcResponses["runtime:control"]>>
    status(id: IpcRequests["runtime:status"]["id"]): Promise<Result<IpcResponses["runtime:status"]>>
    events(id: IpcRequests["runtime:events"]["id"], after: IpcRequests["runtime:events"]["after"]): Promise<Result<IpcResponses["runtime:events"]>>
    recovery(id: IpcRequests["runtime:recovery"]["id"]): Promise<Result<IpcResponses["runtime:recovery"]>>
    resolveTest(id: IpcRequests["runtime:resolve"]["id"], operationId: IpcRequests["runtime:resolve"]["operationId"], workspaceHash: IpcRequests["runtime:resolve"]["workspaceHash"], processesStopped: IpcRequests["runtime:resolve"]["processesStopped"], reason: IpcRequests["runtime:resolve"]["reason"], requestId: IpcRequests["runtime:resolve"]["requestId"]): Promise<Result<IpcResponses["runtime:resolve"]>>
    bindModel(id: IpcRequests["runtime:bind"]["id"], modelVersion: IpcRequests["runtime:bind"]["modelVersion"], requestId: IpcRequests["runtime:bind"]["requestId"]): Promise<Result<IpcResponses["runtime:bind"]>>
  }
  models: {
    current(): Promise<Result<IpcResponses["models:current"]>>
    save(model: IpcRequests["models:save"]["model"], key: IpcRequests["models:save"]["key"], version: IpcRequests["models:save"]["version"], requestId: IpcRequests["models:save"]["requestId"]): Promise<Result<IpcResponses["models:save"]>>
    reconnect(version: IpcRequests["models:reconnect"]["version"], key: IpcRequests["models:reconnect"]["key"]): Promise<Result<IpcResponses["models:reconnect"]>>
    maintain(version: IpcRequests["models:maintain"]["version"]): Promise<Result<IpcResponses["models:maintain"]>>
  }
  delivery: {
    command<A extends DeliveryAction>(id: string, action: A, params: DeliveryRequests[A]): Promise<Result<DeliveryResponses[A]>>
    stop(id: IpcRequests["delivery:stop"]["id"]): Promise<Result<IpcResponses["delivery:stop"]>>
  }
  chat: {
    latest(conversationId: IpcRequests["chat:latest"]["conversationId"]): Promise<Result<IpcResponses["chat:latest"]>>
    start(messageId: IpcRequests["chat:start"]["messageId"], requestId: IpcRequests["chat:start"]["requestId"]): Promise<Result<IpcResponses["chat:start"]>>
    resume(id: IpcRequests["chat:resume"]["id"], requestId: IpcRequests["chat:resume"]["requestId"]): Promise<Result<IpcResponses["chat:resume"]>>
    stop(id: IpcRequests["chat:stop"]["id"], action: IpcRequests["chat:stop"]["action"], requestId: IpcRequests["chat:stop"]["requestId"]): Promise<Result<IpcResponses["chat:stop"]>>
  }
  system: {
    info(): Promise<Result<IpcResponses["system:info"]>>
  }
  snapshots: {
    create(): Promise<Result<IpcResponses["snapshots:create"]>>
    verify(): Promise<Result<IpcResponses["snapshots:verify"]>>
    restore(): Promise<Result<IpcResponses["snapshots:restore"]>>
    open(): Promise<Result<IpcResponses["snapshots:open"]>>
  }
  discussions: {
    decision_page(after?: IpcRequests["discussions:decision_page"]["after"]): Promise<Result<IpcResponses["discussions:decision_page"]>>
    threads(): Promise<Result<IpcResponses["discussions:threads"]>>
    create(title: IpcRequests["discussions:create"]["title"], participants: IpcRequests["discussions:create"]["participants"], taskId: IpcRequests["discussions:create"]["taskId"], requestId: IpcRequests["discussions:create"]["requestId"]): Promise<Result<IpcResponses["discussions:create"]>>
    join(threadId: IpcRequests["discussions:join"]["threadId"], agentId: IpcRequests["discussions:join"]["agentId"], version: IpcRequests["discussions:join"]["version"], requestId: IpcRequests["discussions:join"]["requestId"]): Promise<Result<IpcResponses["discussions:join"]>>
    close(threadId: IpcRequests["discussions:close"]["threadId"], version: IpcRequests["discussions:close"]["version"], requestId: IpcRequests["discussions:close"]["requestId"]): Promise<Result<IpcResponses["discussions:close"]>>
    history(threadId: IpcRequests["discussions:history"]["threadId"], after: IpcRequests["discussions:history"]["after"]): Promise<Result<IpcResponses["discussions:history"]>>
    send(threadId: IpcRequests["discussions:send"]["threadId"], content: IpcRequests["discussions:send"]["content"], requestId: IpcRequests["discussions:send"]["requestId"]): Promise<Result<IpcResponses["discussions:send"]>>
    share(threadId: IpcRequests["discussions:share"]["threadId"], messageId: IpcRequests["discussions:share"]["messageId"], requestId: IpcRequests["discussions:share"]["requestId"]): Promise<Result<IpcResponses["discussions:share"]>>
    propose(proposal: IpcRequests["discussions:propose"]["proposal"], requestId: IpcRequests["discussions:propose"]["requestId"]): Promise<Result<IpcResponses["discussions:propose"]>>
    resolve(decisionId: IpcRequests["discussions:resolve"]["decisionId"], action: IpcRequests["discussions:resolve"]["action"], targetHash: IpcRequests["discussions:resolve"]["targetHash"], reason: IpcRequests["discussions:resolve"]["reason"], requestId: IpcRequests["discussions:resolve"]["requestId"]): Promise<Result<IpcResponses["discussions:resolve"]>>
    decisions(): Promise<Result<IpcResponses["discussions:decisions"]>>
    review(decisionId: IpcRequests["discussions:review"]["decisionId"], after?: IpcRequests["discussions:review"]["after"]): Promise<Result<IpcResponses["discussions:review"]>>
  }
  permissions: {
    current(agentId: IpcRequests["permissions:current"]["agentId"]): Promise<Result<IpcResponses["permissions:current"]>>
    save(policy: IpcRequests["permissions:save"]["policy"], version: IpcRequests["permissions:save"]["version"], requestId: IpcRequests["permissions:save"]["requestId"], agentId: IpcRequests["permissions:save"]["agentId"]): Promise<Result<IpcResponses["permissions:save"]>>
  }
  planning: {
    dispatch(taskId: IpcRequests["planning:dispatch"]["taskId"], version: IpcRequests["planning:dispatch"]["version"], profileVersion: IpcRequests["planning:dispatch"]["profileVersion"], modelVersion: IpcRequests["planning:dispatch"]["modelVersion"], budget: IpcRequests["planning:dispatch"]["budget"], requestId: IpcRequests["planning:dispatch"]["requestId"]): Promise<Result<IpcResponses["planning:dispatch"]>>
    plan(taskId: IpcRequests["planning:plan"]["taskId"]): Promise<Result<IpcResponses["planning:plan"]>>
    depend(taskId: IpcRequests["planning:depend"]["taskId"], dependsOn: IpcRequests["planning:depend"]["dependsOn"], version: IpcRequests["planning:depend"]["version"], requestId: IpcRequests["planning:depend"]["requestId"]): Promise<Result<IpcResponses["planning:depend"]>>
    assign(taskId: IpcRequests["planning:assign"]["taskId"], agentId: IpcRequests["planning:assign"]["agentId"], version: IpcRequests["planning:assign"]["version"], requestId: IpcRequests["planning:assign"]["requestId"]): Promise<Result<IpcResponses["planning:assign"]>>
    requirements(taskId: IpcRequests["planning:requirements"]["taskId"], requirements: IpcRequests["planning:requirements"]["requirements"], version: IpcRequests["planning:requirements"]["version"], requestId: IpcRequests["planning:requirements"]["requestId"]): Promise<Result<IpcResponses["planning:requirements"]>>
    capacity(): Promise<Result<IpcResponses["planning:capacity"]>>
    configure_capacity(maxActive: IpcRequests["planning:configure_capacity"]["maxActive"], version: IpcRequests["planning:configure_capacity"]["version"], requestId: IpcRequests["planning:configure_capacity"]["requestId"]): Promise<Result<IpcResponses["planning:configure_capacity"]>>
  }
  evaluation: {
    evidence(id: IpcRequests["evaluation:evidence"]["id"], section: IpcRequests["evaluation:evidence"]["section"], after: IpcRequests["evaluation:evidence"]["after"]): Promise<Result<IpcResponses["evaluation:evidence"]>>
    start(runId: IpcRequests["evaluation:start"]["runId"], modelVersion: IpcRequests["evaluation:start"]["modelVersion"], checks: IpcRequests["evaluation:start"]["checks"], parentId: IpcRequests["evaluation:start"]["parentId"], reason: IpcRequests["evaluation:start"]["reason"], requestId: IpcRequests["evaluation:start"]["requestId"], commands?: IpcRequests["evaluation:start"]["commands"]): Promise<Result<IpcResponses["evaluation:start"]>>
    status(id: IpcRequests["evaluation:status"]["id"]): Promise<Result<IpcResponses["evaluation:status"]>>
    history(runId: IpcRequests["evaluation:history"]["runId"], after: IpcRequests["evaluation:history"]["after"]): Promise<Result<IpcResponses["evaluation:history"]>>
    settle(id: IpcRequests["evaluation:settle"]["id"], processesStopped: IpcRequests["evaluation:settle"]["processesStopped"], reason: IpcRequests["evaluation:settle"]["reason"], requestId: IpcRequests["evaluation:settle"]["requestId"]): Promise<Result<IpcResponses["evaluation:settle"]>>
  }
  learning: {
    list(after: IpcRequests["learning:list"]["after"]): Promise<Result<IpcResponses["learning:list"]>>
    get(id: IpcRequests["learning:get"]["id"]): Promise<Result<IpcResponses["learning:get"]>>
    sources(after: IpcRequests["learning:sources"]["after"]): Promise<Result<IpcResponses["learning:sources"]>>
    usage(id: IpcRequests["learning:usage"]["id"], after: IpcRequests["learning:usage"]["after"]): Promise<Result<IpcResponses["learning:usage"]>>
    match(id: IpcRequests["learning:match"]["id"], taskId: IpcRequests["learning:match"]["taskId"]): Promise<Result<IpcResponses["learning:match"]>>
    propose(evaluationId: IpcRequests["learning:propose"]["evaluationId"], data: IpcRequests["learning:propose"]["data"], supersedesId: IpcRequests["learning:propose"]["supersedesId"], requestId: IpcRequests["learning:propose"]["requestId"]): Promise<Result<IpcResponses["learning:propose"]>>
    validate(id: IpcRequests["learning:validate"]["id"], positiveTasks: IpcRequests["learning:validate"]["positiveTasks"], negativeTasks: IpcRequests["learning:validate"]["negativeTasks"], version: IpcRequests["learning:validate"]["version"], requestId: IpcRequests["learning:validate"]["requestId"]): Promise<Result<IpcResponses["learning:validate"]>>
    activate(id: IpcRequests["learning:activate"]["id"], validationHash: IpcRequests["learning:activate"]["validationHash"], version: IpcRequests["learning:activate"]["version"], reason: IpcRequests["learning:activate"]["reason"], requestId: IpcRequests["learning:activate"]["requestId"]): Promise<Result<IpcResponses["learning:activate"]>>
    retire(id: IpcRequests["learning:retire"]["id"], version: IpcRequests["learning:retire"]["version"], reason: IpcRequests["learning:retire"]["reason"], requestId: IpcRequests["learning:retire"]["requestId"]): Promise<Result<IpcResponses["learning:retire"]>>
    feedback(id: IpcRequests["learning:feedback"]["id"], runId: IpcRequests["learning:feedback"]["runId"], evaluationId: IpcRequests["learning:feedback"]["evaluationId"], outcome: IpcRequests["learning:feedback"]["outcome"], reason: IpcRequests["learning:feedback"]["reason"], version: IpcRequests["learning:feedback"]["version"], requestId: IpcRequests["learning:feedback"]["requestId"]): Promise<Result<IpcResponses["learning:feedback"]>>
    reconcile(requestId: IpcRequests["learning:reconcile"]["requestId"]): Promise<Result<IpcResponses["learning:reconcile"]>>
  }
}
