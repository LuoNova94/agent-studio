"""The initial product surface: JSON commands and a reproducible offline demo."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from .contracts import BACKEND_EXAMPLE, PlatformError, canonical
from .context import DEFAULT_CONTEXT_CHARS
from .models import DEFAULT_MAX_OUTPUT_TOKENS, DeepSeekAdapter, ScriptedAdapter, validate_output_budget
from .integration import DeliveryService
from .runtime import Harness
from .storage import Store
from .snapshots import SnapshotService
from .planning import TaskPlanning
from .orchestration import Orchestrator
from .discussions import DiscussionService
from .integration_queue import IntegrationCoordinator
from .workspace import git, inspect_repo


def fixture(target: Path, context_pressure=False):
    target.mkdir(parents=True, exist_ok=False)
    (target / "calculator.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (target / "test_calculator.py").write_text(
        "import unittest\nfrom calculator import add\n\nclass CalculatorTest(unittest.TestCase):\n"
        "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
        "    def test_negative(self):\n        self.assertEqual(add(-2, 3), 1)\n", encoding="utf-8")
    if context_pressure:
        test = target / "test_calculator.py"
        test.write_text(test.read_text() + "\nprint('context-fixture-' * 800)\n", encoding="utf-8")
    git(target, "init", "-b", "fixture-base")
    git(target, "add", "calculator.py", "test_calculator.py")
    git(target, "-c", "user.name=Harness Fixture", "-c", "user.email=fixture@localhost",
        "commit", "-m", "fixture: reproduce addition bug")


def adapter(name):
    if name == "fake":
        return ScriptedAdapter()
    return DeepSeekAdapter()


def output_budget(value):
    """Argparse type: keep invalid budgets as parse errors instead of silent coercion."""
    try:
        return validate_output_budget(int(value))
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("模型输出预算必须是 1—32768 的整数") from None
    except PlatformError:
        raise argparse.ArgumentTypeError("模型输出预算必须是 1—32768 的整数") from None


def parser():
    root = argparse.ArgumentParser(description="本地可恢复 Coding Harness（无 UI）")
    root.add_argument("--state", type=Path, default=Path("work/state"))
    sub = root.add_subparsers(dest="command", required=True)
    for action in ('list','sources','get','usage','match','propose','validate','activate','retire','feedback','reconcile'):
        cmd = sub.add_parser('experience-' + action)
        cmd.add_argument('--project',required=True)
        if action in ('get','usage','match','validate','activate','retire','feedback'):
            cmd.add_argument('--id',required=True)
        if action in ('list','sources','usage'):
            cmd.add_argument('--after',type=int,default=0)
        if action == 'match':
            cmd.add_argument('--task',required=True)
        if action in ('propose','feedback'):
            cmd.add_argument('--evaluation',required=True)
        if action == 'propose':
            cmd.add_argument('--data',type=Path,required=True)
            cmd.add_argument('--supersedes')
        if action == 'validate':
            cmd.add_argument('--positive-tasks',nargs='+',required=True)
            cmd.add_argument('--negative-tasks',nargs='+',required=True)
        if action in ('validate','activate','retire','feedback'):
            cmd.add_argument('--version',type=int,required=True)
        if action == 'activate':
            cmd.add_argument('--validation-hash',required=True)
        if action in ('activate','retire','feedback'):
            cmd.add_argument('--reason',required=True)
        if action == 'feedback':
            cmd.add_argument('--run',required=True)
            cmd.add_argument('--outcome',choices=['helpful','not_helpful','harmful'],required=True)
        if action in ('propose','validate','activate','retire','feedback','reconcile'):
            cmd.add_argument('--request-id',required=True)
    cmd = sub.add_parser('evaluation-prepare', help='冻结精确工程证据；创建追加评价或申诉请求')
    cmd.add_argument('--project', required=True)
    cmd.add_argument('--run', required=True)
    cmd.add_argument('--request-id', required=True)
    model = cmd.add_mutually_exclusive_group(required=True)
    model.add_argument('--model-version', type=int)
    model.add_argument('--offline', action='store_true', help='只准备离线验收请求，不调用供应商')
    cmd.add_argument('--required-checks', choices=['tests', 'build', 'types', 'static'], nargs='+', default=['tests'])
    cmd.add_argument('--check-commands', type=Path, help='读取并批准本机检查命令的 JSON 文件')
    cmd.add_argument('--parent')
    cmd.add_argument('--appeal-reason')
    for action in ('status', 'history', 'execute', 'settle'):
        cmd = sub.add_parser('evaluation-' + action)
        cmd.add_argument('--project', required=True)
        cmd.add_argument('--run' if action == 'history' else '--id', required=True)
        if action == 'history':
            cmd.add_argument('--after', type=int, default=0)
        if action == 'settle':
            cmd.add_argument('--request-id', required=True)
            cmd.add_argument('--reason', required=True)
            cmd.add_argument('--confirm-processes-stopped', action='store_true', required=True)
    cmd = sub.add_parser("project-init", help="注册已有 Git 仓库；只创建架构师")
    cmd.add_argument("--repo", type=Path, required=True)
    cmd = sub.add_parser("agent-create", help="用户显式创建自定义 Agent")
    cmd.add_argument("--project", required=True)
    cmd.add_argument("--profile", type=Path, required=True)
    cmd.add_argument("--request-id", required=True)
    cmd = sub.add_parser("candidate-review", help="审阅已复验候选的精确文件范围、Diff 和提交指纹")
    cmd.add_argument("--run", required=True)
    cmd = sub.add_parser("candidate-commit", help="用户批准指定审阅后创建可恢复的候选提交")
    cmd.add_argument("--run", required=True)
    cmd.add_argument("--review-hash", required=True)
    cmd.add_argument("--request-id", required=True)
    cmd = sub.add_parser("integration-review", help="组合候选和指定目标分支，独立测试并生成精确审阅")
    cmd.add_argument("--run", required=True)
    cmd.add_argument("--target-branch", required=True)
    cmd = sub.add_parser("integrate", help="用户批准指定组合后更新目标分支并再次复验")
    cmd.add_argument("--run", required=True)
    cmd.add_argument("--review-hash", required=True)
    cmd.add_argument("--request-id", required=True)
    cmd = sub.add_parser("delivery-resume", help="核对已有提交或集成，继续原执行意图")
    cmd.add_argument("--delivery", required=True)
    cmd = sub.add_parser("delivery-abandon", help="人工核对进程停止后放弃旧执行意图，保留代码并返工")
    cmd.add_argument("--delivery", required=True)
    cmd.add_argument("--request-id", required=True)
    cmd.add_argument("--reason", required=True)
    cmd.add_argument("--confirm-processes-stopped", action="store_true", required=True)
    cmd = sub.add_parser("deliveries", help="查看候选提交和集成执行记录")
    cmd.add_argument("--run", required=True)
    cmd = sub.add_parser("agents", help="列出项目 Agent 与配置")
    cmd.add_argument("--project", required=True)
    cmd = sub.add_parser("task-create", help="此命令明确批准 goal 和 test argv 的执行范围")
    cmd.add_argument("--project", required=True)
    cmd.add_argument("--agent", required=True)
    cmd.add_argument("--goal", required=True)
    cmd.add_argument("--test-argv", required=True, help='JSON 数组，例如 ["python3","-m","unittest"]')
    cmd.add_argument("--write-paths", required=True, help='用户批准的可写文件 JSON 数组，例如 ["calculator.py"]')
    cmd.add_argument("--request-id", required=True)
    dependency = sub.add_parser('task-depend', help='显式为无活动运行的任务添加同项目依赖')
    dependency.add_argument('--project', required=True)
    dependency.add_argument('--task', required=True)
    dependency.add_argument('--depends-on', required=True)
    dependency.add_argument('--version', type=int, required=True)
    dependency.add_argument('--request-id', required=True)
    dependency = sub.add_parser('task-dependencies', help='查看正式任务依赖')
    dependency.add_argument('--project', required=True)
    dependency.add_argument('--task', required=True)
    assignment = sub.add_parser('task-assign', help='显式改派没有活动运行的任务，保留旧运行身份')
    assignment.add_argument('--project', required=True)
    assignment.add_argument('--task', required=True)
    assignment.add_argument('--agent', required=True)
    assignment.add_argument('--version', type=int, required=True)
    assignment.add_argument('--request-id', required=True)
    requirements = sub.add_parser('task-requirements', help='明确任务的方向与技能 ID 要求')
    requirements.add_argument('--project', required=True)
    requirements.add_argument('--task', required=True)
    requirements.add_argument('--direction')
    requirements.add_argument('--skills', required=True, help='技能 ID 的 JSON 数组')
    requirements.add_argument('--version', type=int, required=True)
    requirements.add_argument('--request-id', required=True)
    plan = sub.add_parser('dispatch-plan', help='查看匹配成员、能力缺口和并发名额')
    plan.add_argument('--project', required=True)
    plan.add_argument('--task', required=True)
    capacity = sub.add_parser('dispatch-capacity', help='查看项目并发上限及占用')
    capacity.add_argument('--project', required=True)
    capacity = sub.add_parser('dispatch-capacity-set', help='显式设置项目并发上限，初始为 1')
    capacity.add_argument('--project', required=True)
    capacity.add_argument('--max-active', type=int, required=True)
    capacity.add_argument('--version', type=int, required=True)
    capacity.add_argument('--request-id', required=True)
    dispatch = sub.add_parser('dispatch', help='绑定准确任务/身份版本并预留与排队，不自动调用模型')
    dispatch.add_argument('--project', required=True)
    dispatch.add_argument('--task', required=True)
    dispatch.add_argument('--version', type=int, required=True)
    dispatch.add_argument('--profile-version', type=int, required=True)
    dispatch.add_argument('--adapter', choices=('fake', 'deepseek'), default='deepseek')
    dispatch.add_argument('--model-version', type=int)
    dispatch.add_argument('--max-steps', type=int, default=12)
    dispatch.add_argument('--max-seconds', type=int, default=180)
    dispatch.add_argument('--request-id', required=True)
    abandoned = sub.add_parser('dispatch-abandon-preparation', help='确认进程已停止后放弃未完成的准备，保留原现场')
    abandoned.add_argument('--project', required=True)
    abandoned.add_argument('--run', required=True)
    abandoned.add_argument('--confirm-processes-stopped', action='store_true')
    abandoned.add_argument('--reason', required=True)
    abandoned.add_argument('--request-id', required=True)
    discussion = sub.add_parser('discussion-create', help='创建一份原始记录的共享讨论')
    discussion.add_argument('--project', required=True)
    discussion.add_argument('--title', required=True)
    discussion.add_argument('--participants', required=True, help='同项目 Agent ID 的 JSON 数组')
    discussion.add_argument('--task')
    discussion.add_argument('--request-id', required=True)
    discussion = sub.add_parser('discussions', help='列出共享讨论，可按参与成员筛选')
    discussion.add_argument('--project', required=True)
    discussion.add_argument('--agent')
    for name in ('discussion-join', 'discussion-close'):
        discussion = sub.add_parser(name, help='按讨论版本追加参与成员或关闭讨论，保留历史')
        discussion.add_argument('--project', required=True)
        discussion.add_argument('--thread', required=True)
        discussion.add_argument('--version', type=int, required=True)
        discussion.add_argument('--request-id', required=True)
        if name == 'discussion-join':
            discussion.add_argument('--agent', required=True)
    discussion = sub.add_parser('discussion-history', help='用稳定序号补读共享消息')
    discussion.add_argument('--project', required=True)
    discussion.add_argument('--thread', required=True)
    discussion.add_argument('--after', type=int, default=0)
    discussion.add_argument('--limit', type=int, default=50)
    for name, field in (('discussion-send', 'content'), ('discussion-share', 'message')):
        discussion = sub.add_parser(name, help='发送用户意见或引用 Agent 原始回复；不自动批准')
        discussion.add_argument('--project', required=True)
        discussion.add_argument('--thread', required=True)
        discussion.add_argument('--' + field, required=True)
        discussion.add_argument('--request-id', required=True)
    decision = sub.add_parser('decision-propose', help='将讨论整理为绑定证据与版本的未批准提案')
    decision.add_argument('--project', required=True)
    decision.add_argument('--thread', required=True)
    decision.add_argument('--content', required=True)
    decision.add_argument('--messages', required=True, help='讨论消息 ID 的 JSON 数组')
    decision.add_argument('--artifacts', default='[]', help='证据对象 ID 的 JSON 数组')
    decision.add_argument('--project-version', type=int, required=True)
    decision.add_argument('--thread-version', type=int, required=True)
    decision.add_argument('--task-version', type=int)
    decision.add_argument('--supersedes')
    decision.add_argument('--request-id', required=True)
    decision = sub.add_parser('decision-resolve', help='由用户明确批准或驳回准确哈希的提案')
    decision.add_argument('--project', required=True)
    decision.add_argument('--decision', required=True)
    decision.add_argument('--action', choices=('approve', 'reject'), required=True)
    decision.add_argument('--hash', required=True)
    decision.add_argument('--reason', required=True)
    decision.add_argument('--request-id', required=True)
    decision = sub.add_parser('decisions', help='读取原始决策与替代链，可只显示当前正式事实')
    decision.add_argument('--project', required=True)
    decision.add_argument('--effective-only', action='store_true')
    queue = sub.add_parser('integration-request', help='将已提交候选加入串行集成队列，不直接集成')
    queue.add_argument('--project', required=True)
    queue.add_argument('--run', required=True)
    queue.add_argument('--target-branch', required=True)
    queue.add_argument('--version', type=int, required=True)
    queue.add_argument('--request-id', required=True)
    for name in ('integration-queue', 'integration-queue-reconcile'):
        queue = sub.add_parser(name, help='补读队列或核对已有交付记录，不自动重放副作用')
        queue.add_argument('--project', required=True)
    for action in ('review', 'apply', 'resume', 'cancel'):
        queue = sub.add_parser('integration-queue-' + action, help='明确审阅、批准、恢复或撤回集成队列请求')
        queue.add_argument('--project', required=True)
        queue.add_argument('--id', required=True)
        if action != 'review':
            queue.add_argument('--request-id', required=True)
        if action == 'apply':
            queue.add_argument('--review-hash', required=True)
        if action == 'cancel':
            queue.add_argument('--reason', required=True)
    cmd = sub.add_parser("run", help="在隔离 worktree 中执行")
    cmd.add_argument("--task", required=True)
    cmd.add_argument("--adapter", choices=("fake", "deepseek"), default="deepseek")
    cmd.add_argument("--max-steps", type=int, default=12)
    cmd.add_argument("--max-seconds", type=float, default=180)
    cmd.add_argument("--max-context-chars", type=int, default=DEFAULT_CONTEXT_CHARS)
    cmd.add_argument("--max-output-tokens", type=output_budget, default=DEFAULT_MAX_OUTPUT_TOKENS)
    cmd = sub.add_parser("resume", help="核对原 worktree 与操作日志后恢复")
    cmd.add_argument("--run", required=True)
    cmd = sub.add_parser("status")
    cmd.add_argument("--run", required=True)
    cmd = sub.add_parser("context-budget", help="由用户调整已暂停 Run 的输入字符预算，不重置任务/步数")
    cmd.add_argument("--run", required=True)
    cmd.add_argument("--max-context-chars", type=int, required=True)
    cmd = sub.add_parser("events")
    cmd.add_argument("--run", required=True)
    cmd.add_argument("--after", type=int, default=0)
    cmd = sub.add_parser("cancel")
    cmd.add_argument("--run", required=True)
    cmd = sub.add_parser("recovery-inspect", help="查看未知操作及本次人工核对的工作区指纹")
    cmd.add_argument("--run", required=True)
    cmd = sub.add_parser("test-resolve", help="人工确认测试进程树已停止；保留未知结果，允许继续或取消")
    cmd.add_argument("--run", required=True)
    cmd.add_argument("--operation", required=True)
    cmd.add_argument("--expected-workspace-hash", required=True)
    cmd.add_argument("--confirm-processes-stopped", action="store_true", required=True)
    cmd.add_argument("--reason", required=True)
    cmd.add_argument("--request-id", required=True)
    cmd = sub.add_parser("backup", help="一致性数据库备份；worktree 不包含在内")
    cmd.add_argument("--target", type=Path, required=True)
    cmd = sub.add_parser('artifact-audit', help='核对受控证据及备份引用；默认只检查')
    cmd.add_argument('--cleanup', action='store_true', help='显式删除已核对的无引用对象及中断临时文件')
    cmd = sub.add_parser('artifacts', help='列出项目证据对象，不开放任意文件路径')
    cmd.add_argument('--project', required=True)
    cmd = sub.add_parser('artifact-read', help='按项目和对象身份分页读取原始证据')
    cmd.add_argument('--project', required=True)
    cmd.add_argument('--artifact', required=True)
    cmd.add_argument('--offset', type=int, default=0)
    cmd.add_argument('--limit', type=int, default=2000)
    cmd.add_argument('--encoding', choices=('utf-8', 'base64'), default='utf-8')
    cmd = sub.add_parser("snapshot-create", help="备份 state、Git 历史和任务工作区")
    cmd.add_argument("--target", type=Path, required=True)
    cmd = sub.add_parser("snapshot-verify", help="校验备份文件与清单，不创建 state")
    cmd.add_argument("--snapshot", type=Path, required=True)
    cmd = sub.add_parser("snapshot-restore", help="恢复到全新 state 目录；不自动执行任务")
    cmd.add_argument("--snapshot", type=Path, required=True)
    cmd.add_argument("--target", type=Path, required=True)
    cmd = sub.add_parser("demo", help="建立明确标识的可销毁 fixture，执行离线或真实模型验收")
    cmd.add_argument("--directory", type=Path, required=True)
    cmd.add_argument("--adapter", choices=("fake", "deepseek"), default="fake")
    cmd.add_argument("--crash", choices=("before_patch", "after_patch", "after_test", "after_context_rebuild",
        "before_verification_prepare", "during_verification_prepare", "before_verification_test",
        "after_verification_test", "after_verification_recorded"))
    cmd.add_argument("--max-context-chars", type=int, default=DEFAULT_CONTEXT_CHARS)
    cmd.add_argument("--max-output-tokens", type=output_budget, default=DEFAULT_MAX_OUTPUT_TOKENS)
    cmd.add_argument("--context-pressure", action="store_true", help="在专用离线 fixture 中生成大段测试输出，验证上下文重建")
    return root


def main(argv=None):
    # JSON and help output have one encoding when redirected on Windows too.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    store = None
    try:
        if args.command == "snapshot-restore":
            print(canonical(SnapshotService.restore(args.snapshot, args.target)), flush=True)
            return 0
        if args.command == "snapshot-verify":
            metadata = SnapshotService.verify(args.snapshot)
            print(canonical({"valid": True, "projects": len(metadata["projects"]), "runs": len(metadata["runs"])}), flush=True)
            return 0
        store = Store(args.state)
        harness = Harness(store)
        if args.command == "project-init":
            inspect_repo(args.repo)
            result = {"project_id": store.project(args.repo)}
        elif args.command == "agent-create":
            result = {"agent_id": store.create_agent(args.project, json.loads(args.profile.read_text(encoding="utf-8")), args.request_id)}
        elif args.command == "agents":
            result = [dict(r) for r in store.db.execute(
                "SELECT a.*,p.data AS profile FROM agents a JOIN profiles p ON p.agent_id=a.id AND p.version=a.version WHERE a.project_id=?",
                (args.project,))]
        elif args.command == "task-create":
            result = {"task_id": harness.create_task(args.project, args.agent, args.goal,
                                                     json.loads(args.test_argv), args.request_id, json.loads(args.write_paths))}
        elif args.command == "run":
            client = adapter(args.adapter)  # Fail before creating a Run when credentials are absent.
            key = harness.start(args.task, args.adapter, args.max_steps, args.max_seconds, args.max_context_chars,
                                args.max_output_tokens)
            print(canonical({"run_id": key}), flush=True)
            result = harness.execute(key, client)
        elif args.command == "resume":
            run = store.get("runs", args.run)
            result = harness.execute(args.run, adapter(run["adapter"]))
        elif args.command == "status":
            result = harness.status(args.run)
        elif args.command == "context-budget":
            result = harness.configure_context(args.run, args.max_context_chars)
        elif args.command == "events":
            store.get("runs", args.run)
            result = [dict(r) for r in store.db.execute(
                "SELECT * FROM events WHERE run_id=? AND sequence>? ORDER BY sequence", (args.run, args.after))]
        elif args.command == "cancel":
            harness.cancel(args.run)
            result = harness.status(args.run)
        elif args.command == "recovery-inspect":
            result = harness.inspect_recovery(args.run)
        elif args.command == "test-resolve":
            result = harness.resolve_test(args.run, args.operation, args.expected_workspace_hash,
                processes_stopped=args.confirm_processes_stopped, reason=args.reason, request_id=args.request_id)
        elif args.command == "candidate-review":
            result = DeliveryService(store).review_commit(args.run)
        elif args.command == "candidate-commit":
            result = DeliveryService(store).commit(args.run, args.review_hash, args.request_id)
        elif args.command == "integration-review":
            result = DeliveryService(store).review_integration(args.run, args.target_branch)
        elif args.command == "integrate":
            result = DeliveryService(store).integrate(args.run, args.review_hash, args.request_id)
        elif args.command == "delivery-resume":
            result = DeliveryService(store).resume(args.delivery)
        elif args.command == "delivery-abandon":
            result = DeliveryService(store).abandon(args.delivery, args.request_id,
                reason=args.reason, processes_stopped=args.confirm_processes_stopped)
        elif args.command == "deliveries":
            store.get("runs", args.run)
            result = [dict(row) for row in store.db.execute(
                "SELECT id,kind,status,args_hash,result,created_at FROM deliveries WHERE run_id=? ORDER BY rowid", (args.run,))]
        elif args.command == 'artifact-audit':
            result = store.artifacts.audit(cleanup=args.cleanup)
        elif args.command == 'artifacts':
            store.get('projects', args.project)
            result = [dict(row) for row in store.db.execute(
                'SELECT id,sha256,size_bytes,kind,created_at FROM artifacts WHERE project_id=? ORDER BY created_at,id', (args.project,))]
        elif args.command == 'artifact-read':
            result = store.artifacts.read_page(args.project, args.artifact, args.offset, args.limit, encoding=args.encoding)
        elif args.command == 'task-depend':
            result = TaskPlanning(store).add_dependency(args.project, args.task, args.depends_on, args.version, args.request_id)
        elif args.command == 'task-dependencies':
            result = TaskPlanning(store).dependencies(args.project, args.task)
        elif args.command == 'task-assign':
            result = TaskPlanning(store).assign(args.project, args.task, args.agent, args.version, args.request_id)
        elif args.command == 'task-requirements':
            result = Orchestrator(store).requirements(args.project, args.task,
                {'direction': args.direction, 'skills': json.loads(args.skills)}, args.version, args.request_id)
        elif args.command == 'dispatch-plan':
            result = Orchestrator(store).plan(args.project, args.task)
        elif args.command == 'dispatch-capacity':
            result = Orchestrator(store).capacity(args.project)
        elif args.command == 'dispatch-capacity-set':
            result = Orchestrator(store).configure_capacity(args.project, args.max_active, args.version, args.request_id)
        elif args.command == 'dispatch':
            from .settings import ModelSettings
            if args.adapter == 'deepseek' and args.model_version is None:
                raise PlatformError('VALIDATION_ERROR', '真实模型分派需要明确的 --model-version')
            config = ModelSettings(store).snapshot(args.project, args.model_version) if args.adapter == 'deepseek' else None
            result = {'run_id': Orchestrator(store).dispatch(args.project, args.task, args.version, args.profile_version,
                args.request_id, adapter=args.adapter, model_config=config, max_steps=args.max_steps, max_seconds=args.max_seconds)}
        elif args.command == 'dispatch-abandon-preparation':
            result = Orchestrator(store).abandon_preparation(args.project, args.run,
                processes_stopped=args.confirm_processes_stopped, reason=args.reason, request_id=args.request_id)
        elif args.command == 'discussion-create':
            result = DiscussionService(store).create(args.project, args.title, json.loads(args.participants), args.request_id, task_id=args.task)
        elif args.command == 'discussions':
            result = DiscussionService(store).threads(args.project, args.agent)
        elif args.command == 'discussion-join':
            result = DiscussionService(store).join(args.project, args.thread, args.agent, args.version, args.request_id)
        elif args.command == 'discussion-close':
            result = DiscussionService(store).close(args.project, args.thread, args.version, args.request_id)
        elif args.command == 'discussion-history':
            result = DiscussionService(store).history(args.project, args.thread, args.after, args.limit)
        elif args.command == 'discussion-send':
            result = DiscussionService(store).send(args.project, args.thread, args.content, args.request_id)
        elif args.command == 'discussion-share':
            result = DiscussionService(store).share(args.project, args.thread, args.message, args.request_id)
        elif args.command == 'decision-propose':
            result = DiscussionService(store).propose(args.project, args.thread, args.content, json.loads(args.messages), json.loads(args.artifacts),
                args.project_version, args.thread_version, args.task_version, args.request_id, supersedes_id=args.supersedes)
        elif args.command == 'decision-resolve':
            result = DiscussionService(store).resolve(args.project, args.decision, args.action, args.hash, args.reason, args.request_id)
        elif args.command == 'decisions':
            result = DiscussionService(store).decisions(args.project, effective_only=args.effective_only)
        elif args.command == 'integration-request':
            result = Orchestrator(store).request_integration(args.project, args.run, args.target_branch, args.version, args.request_id)
        elif args.command == 'integration-queue':
            result = IntegrationCoordinator(store).overview(args.project)
        elif args.command == 'integration-queue-reconcile':
            result = Orchestrator(store).reconcile(args.project)
        elif args.command == 'integration-queue-review':
            result = IntegrationCoordinator(store).review(args.project, args.id)
        elif args.command == 'integration-queue-apply':
            result = IntegrationCoordinator(store).apply(args.project, args.id, args.review_hash, args.request_id)
        elif args.command == 'integration-queue-resume':
            result = IntegrationCoordinator(store).resume(args.project, args.id, args.request_id)
        elif args.command == 'integration-queue-cancel':
            result = IntegrationCoordinator(store).cancel(args.project, args.id, args.reason, args.request_id)
        elif args.command.startswith('experience-'):
            from .learning import LearningService
            service = LearningService(store)
            action = args.command.removeprefix('experience-')
            if action in ('list','sources'):
                result = getattr(service,action)(args.project,args.after)
            elif action == 'get':
                result = service.get(args.project,args.id)
            elif action == 'usage':
                result = service.usage(args.project,args.id,args.after)
            elif action == 'match':
                result = service.match(args.project,args.id,args.task)
            elif action == 'propose':
                result = service.propose(args.project,args.evaluation,json.loads(args.data.read_text(encoding='utf-8')),args.request_id,args.supersedes)
            elif action == 'validate':
                result = service.validate(args.project,args.id,args.positive_tasks,args.negative_tasks,args.version,args.request_id)
            elif action == 'activate':
                result = service.activate(args.project,args.id,args.validation_hash,args.version,args.reason,args.request_id)
            elif action == 'retire':
                result = service.deactivate(args.project,args.id,args.version,args.reason,args.request_id)
            elif action == 'feedback':
                result = service.feedback(args.project,args.id,args.run,args.evaluation,args.outcome,args.reason,args.version,args.request_id)
            else:
                result = service.reconcile(args.project,args.request_id)
        elif args.command.startswith('evaluation-'):
            from .evaluation import EvaluationService
            service = EvaluationService(store)
            if args.command == 'evaluation-prepare':
                check_request = None
                if args.check_commands:
                    from .evaluation_checks import validate_commands
                    commands = json.loads(args.check_commands.read_text(encoding='utf-8-sig'))
                    validate_commands(commands)
                    if (len(set(args.required_checks)) != len(args.required_checks) or 'tests' not in args.required_checks or
                            set(commands) != set(args.required_checks) - {'tests'}):
                        raise PlatformError('VALIDATION_ERROR', '命令必须与所有选中的额外检查匹配')
                    service.run_checks(args.project, args.run, args.request_id, commands)
                    check_request = args.request_id
                result = service.prepare(args.project, args.run, args.request_id,
                    required_checks=args.required_checks, model_version=args.model_version,
                    parent_id=args.parent, appeal_reason=args.appeal_reason, check_request_id=check_request)
            elif args.command == 'evaluation-status':
                result = service.status(args.project, args.id)
            elif args.command == 'evaluation-history':
                result = service.history(args.project, args.run, args.after)
            elif args.command == 'evaluation-settle':
                result = service.settle(args.project, args.id, processes_stopped=args.confirm_processes_stopped,
                    reason=args.reason, request_id=args.request_id)
            else:
                from .evaluation_process import run_review
                row, _ = service._load(args.project, args.id)
                config = row['input']['model_config']
                if config is None:
                    raise PlatformError('MODEL_NOT_CONFIGURED', '离线请求不能通过 CLI 调用真实供应商')
                key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
                if not key:
                    raise PlatformError('MODEL_NOT_CONFIGURED', '请通过受控凭据通道提供评价模型密钥')
                result = service.execute(args.project, args.id, lambda bundle: run_review(bundle, config['model'], key))
        elif args.command == "backup":
            store.backup(args.target)
            result = {"backup": str(args.target.resolve()), "includes_worktrees": False}
        elif args.command == "snapshot-create":
            result = SnapshotService(store).create(args.target)
        else:
            if (args.crash or args.context_pressure) and args.adapter != "fake":
                raise PlatformError("VALIDATION_ERROR", "故障注入只允许离线 fixture")
            client = adapter(args.adapter)
            repo = args.directory.resolve()
            if store.root.is_relative_to(repo):
                raise PlatformError("VALIDATION_ERROR", "state 不能位于 fixture 仓库内部")
            fixture(repo, context_pressure=args.context_pressure)
            project = store.project(repo)
            agent_id = store.create_agent(project, BACKEND_EXAMPLE, "demo-agent-" + str(repo))
            task = harness.create_task(project, agent_id,
                "修复 calculator.py 的 add 加法缺陷。保留测试原有断言，运行测试并解释改动。",
                [sys.executable, "-B", "-m", "unittest", "discover", "-v"], "demo-task-" + str(repo), ["calculator.py"])
            key = harness.start(task, args.adapter, max_context_chars=args.max_context_chars,
                                max_output_tokens=args.max_output_tokens)
            print(canonical({"run_id": key, "fixture": str(repo), "provider": args.adapter}), flush=True)
            result = harness.execute(key, client, fault=args.crash)
        print(canonical(result), flush=True)
        return 0
    except (PlatformError, OSError, ValueError) as exc:
        code = exc.code if isinstance(exc, PlatformError) else type(exc).__name__
        # Do not print provider request headers or environment values.
        print(canonical({"ok": False, "code": code, "message": str(exc)[:2000]}), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('{"ok":false,"code":"INTERRUPTED"}', file=sys.stderr)
        return 130
    finally:
        if store:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
