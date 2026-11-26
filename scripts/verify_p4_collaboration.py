"""Persistent offline P4 acceptance through real services, tools, Git and tests.

Run from the repository: py -3.11 -B scripts/verify_p4_collaboration.py --output <new-directory>
No credentials, environment files, provider calls, or production projects are used.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_platform.cli import fixture
from agent_platform.application import ApplicationService
from agent_platform.chat import ChatService
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError, Turn, canonical, digest
from agent_platform.desktop_delivery import DesktopDelivery
from agent_platform.discussions import DiscussionService
from agent_platform.gateway import CommandGateway
from agent_platform.orchestration import Orchestrator
from agent_platform.run_identity import identity
from agent_platform.runtime import Harness
from agent_platform.settings import ModelSettings
from agent_platform.snapshots import SnapshotService
from agent_platform.storage import Store
from agent_platform.workspace import git, manifest, run_tests


class OfflineEdit:
    """Deterministic, visibly labelled tool requests; never a model substitute."""
    def __init__(self, path, transform, thread=None, architecture_source=None):
        self.path, self.transform, self.thread, self.architecture_source = path, transform, thread, architecture_source

    def complete(self, messages, tools):
        if self.thread:
            results = {item['tool_call_id']:item for item in messages if item['role'] == 'tool'}
            if 'offline-discussion-read' not in results:
                return Turn({'role':'assistant','content':None,'tool_calls':[{'id':'offline-discussion-read','type':'function',
                    'function':{'name':'discussion_read','arguments':canonical({'thread_id':self.thread,'after':0,'limit':20})}}]})
            if 'offline-discussion-post' not in results:
                history = json.loads(results['offline-discussion-read']['content'])
                assert history['opinions_are_approved_facts'] is False
                assert any(item['source_message_id'] == self.architecture_source for item in history['messages'])
                return Turn({'role':'assistant','content':'明确标为离线成员意见：已读取架构师原始分工依据，按本任务文件授权实施，结论仍需单独批准。',
                    'tool_calls':[{'id':'offline-discussion-post','type':'function',
                        'function':{'name':'discussion_post','arguments':canonical({'thread_id':self.thread})}}]})
        completed = [item for item in messages if item['role'] == 'tool']
        completed = [item for item in completed if not item['tool_call_id'].startswith('offline-discussion-')]
        step = len(completed)
        if step == 0:
            name, args = 'file_read', {'path': self.path}
        elif step == 1:
            before = json.loads(completed[-1]['content'])['content']
            name, args = 'file_patch', {'path': self.path, 'before': before, 'after': self.transform(before)}
        elif step == 2:
            name, args = 'test_run', {}
        else:
            return Turn({'role': 'assistant', 'content': '明确标为离线脚本的协作验收产物，仍须独立复验与单独交付审批。'})
        return Turn({'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'offline-' + str(step), 'type': 'function',
            'function': {'name': name, 'arguments': canonical(args)}}]})


class OfflineArchitect:
    """Labelled deterministic architecture output through the real durable Chat path."""
    model = 'offline-architect-fixture'

    def complete(self, messages, tools):
        assert tools == []
        request = json.loads(messages[-1]['content'])
        assert request['offline_fixture'] is True and request['original_test_failed'] is True
        backend, quality = request['members']['implementation'], request['members']['quality']
        plan = {'offline_fixture':True, 'interface':{'module':'calculator.py','signature':'add(a, b)',
                    'contract':'返回两个操作数之和，保留既有调用接口。'},
                'tasks':[{'key':'implementation','agent_id':backend,'goal':'修复加法实现','write_path':'calculator.py',
                    'skills':['python'],'depends_on':[],'test_argv':request['test_argv'],
                    'acceptance':['原加法失败变为通过','只修改 calculator.py','隔离候选独立复验后经队首单独审阅集成']},
                    {'key':'quality','agent_id':quality,'goal':'依赖验收后的边界回归','write_path':'test_calculator.py',
                    'skills':['testing'],'depends_on':['implementation'],'test_argv':request['test_argv'],
                    'acceptance':['实现受控集成后才开始','补充零值和大整数回归','组合代码通过原测试与新增回归']}],
                'integration':'Orchestrator 持久 FIFO，保留冲突候选，返工后重新验证和单独批准。'}
        return Turn({'role':'assistant','content':canonical(plan)})


class Acceptance:
    def __init__(self, root):
        root.mkdir(parents=True, exist_ok=False)
        self.root = root.resolve()
        self.repo = self.root / 'repo'
        fixture(self.repo)
        self.store = Store(self.root / 'state')
        self.project = self.store.project(self.repo, name='P4 多专业成员完整离线协作')
        self.evidence = []

    def record(self, name, **facts):
        self.evidence.append({'check': name, **facts})
        (self.root / 'evidence.json').write_text(json.dumps(self.evidence, ensure_ascii=False, indent=2), encoding='utf-8')
        print(name, flush=True)

    def require(self, condition, name, **facts):
        if not condition:
            raise AssertionError(name)
        self.record(name, **facts)

    def rejected(self, name, code, work):
        before = self.store.db.execute('SELECT count(*) FROM runs').fetchone()[0]
        try:
            work()
        except PlatformError as failure:
            assert failure.code == code, (name, failure.code, str(failure))
        else:
            raise AssertionError(name + ': unexpectedly accepted')
        assert self.store.db.execute('SELECT count(*) FROM runs').fetchone()[0] == before
        self.record(name, code=code, no_new_run=True)

    def call(self, name, **params):
        return CommandGateway(self.store).dispatch(name, {'project_id': self.project, **params})

    def version(self, task):
        return self.store.get('tasks', task)['version']

    def task(self, agent, name, path):
        return Harness(self.store).create_task(self.project, agent, name,
            [sys.executable, '-B', '-m', 'unittest'], name, [path])

    def dispatch(self, task, agent):
        return Orchestrator(self.store).dispatch(self.project, task, self.version(task),
            self.store.get('agents', agent)['version'], 'dispatch-' + task + '-' + str(self.version(task)), adapter='fake')

    def candidate(self, run, transform, path='calculator.py', *, thread=None, architecture_source=None):
        before = manifest(self.repo)
        Harness(self.store).execute(run, OfflineEdit(path, transform, thread, architecture_source))
        assert self.store.get('runs', run)['state'] == 'completed'
        assert manifest(self.repo) == before
        delivery = DesktopDelivery(self.store)
        review = delivery.execute(self.project, run, 'candidate.review', {})
        delivery.execute(self.project, run, 'candidate.commit', {'review_hash': review['hash'], 'request_id': 'commit-' + run})
        self.record('isolated_candidate_independently_verified', run_id=run, review_hash=review['hash'], path=path)
        if thread:
            operation = self.store.db.execute("SELECT * FROM operations WHERE run_id=? AND name='discussion_post'", (run,)).fetchone()
            assert operation['status'] == 'succeeded'
            message_id = self.store.load_json(run, operation['result'])['message_id']
            message = next(item for item in DiscussionService(self.store).history(self.project,thread)['messages'] if item['id'] == message_id)
            assert message['sender_agent_id'] == identity(self.store,self.store.get('runs',run))['agent_id']
            self.record('participant_read_architect_source_and_posted_own_original_reply', run_id=run,
                        message_id=message_id, source_message_id=message['source_message_id'], architecture_source=architecture_source)

    def queue(self, run):
        delivery = DesktopDelivery(self.store)
        view = delivery.execute(self.project, run, 'queue.overview', {})
        return delivery.execute(self.project, run, 'queue.request', {'target_branch': 'fixture-base',
            'expected_version': view['task_version'], 'request_id': 'enqueue-' + run})['id']

    def integrate(self, run, key):
        delivery = DesktopDelivery(self.store)
        visible = delivery.execute(self.project, run, 'queue.review', {'queue_id': key})
        params = {'queue_id': key, 'review_hash': visible['review']['hash'], 'request_id': 'approve-' + key}
        result = delivery.execute(self.project, run, 'queue.apply', params)
        assert result['status'] == 'completed'
        assert delivery.execute(self.project, run, 'queue.apply', params) == result
        self.record('serial_integration_and_idempotent_approval', run_id=run, queue_id=key, review_hash=params['review_hash'])

    def reopen(self):
        self.store.close()
        self.store = Store(self.root / 'state')

    def run(self):
        architect = self.store.db.execute("SELECT id FROM agents WHERE project_id=? AND kind='architect'", (self.project,)).fetchone()[0]
        backend = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': '实现成员'}, 'backend')
        quality = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': '质量成员', 'direction': '测试与质量',
            'skills': [{'id': 'testing', 'name': '回归测试'}]}, 'quality')
        self.require(self.store.db.execute('SELECT count(*) FROM agents').fetchone()[0] == 3,
                     'default_architect_and_two_user_created_specialists', architect=architect, backend=backend, quality=quality)
        initial = run_tests(self.repo, [sys.executable, '-B', '-m', 'unittest'])
        self.require(initial['exit_code'] != 0, 'original_bug_reproduced', result=initial)
        # The user supplies observed fixture evidence; the architect receives no
        # filesystem or tool access and its labelled output remains only a proposal.
        application = ApplicationService(self.store)
        conversation = application.agent(self.project,architect)['conversation_id']
        ModelSettings(self.store).configure(self.project,'offline-architect-fixture','0' * 32,0,'offline-config-reference')
        request = {'offline_fixture':True,'goal':'修复 add 并由不同成员补充回归，先验收实现再执行依赖任务。',
                   'members':{'implementation':backend,'quality':quality}, 'original_test_failed':initial['exit_code'] != 0,
                   'test_argv':[sys.executable,'-B','-m','unittest'],
                   'supplied_source':{name:(self.repo/name).read_text(encoding='utf-8') for name in ('calculator.py','test_calculator.py')}}
        sent = application.send(self.project,conversation,canonical(request),'architect-request')
        chat = ChatService(self.store)
        prepared = chat.prepare(self.project,sent['id'],'prepare-architect')
        finished = chat.execute(prepared['id'],OfflineArchitect())
        architecture_source = finished['reply_message_id']
        original = self.store.db.execute('SELECT content FROM messages WHERE id=?',(architecture_source,)).fetchone()[0]
        plan = json.loads(original)
        assert plan['offline_fixture'] is True and len(plan['tasks']) == 2
        assert plan['interface']['signature'] == 'add(a, b)' and all(item['acceptance'] for item in plan['tasks'])
        self.record('architect_persisted_task_graph_interface_and_acceptance',turn_id=prepared['id'],agent_id=architect,
                    source_message_id=architecture_source,source_hash=digest(original),plan=plan,provider_calls=0)
        discussion = DiscussionService(self.store)
        thread = discussion.create(self.project,'架构与验收分工',[architect,backend,quality],'thread')['thread_id']
        message = discussion.share(self.project,thread,architecture_source,'share-architect-original')
        shared = discussion.history(self.project,thread)['messages'][0]
        assert shared['sender_agent_id'] == architect and shared['content'] == original
        proposal = discussion.propose(self.project,thread,canonical(plan),[message['message_id']],[],
            self.store.get('projects',self.project)['version'],1,None,'proposal')
        assert not discussion.decisions(self.project)[0]['effective']
        assert self.store.db.execute('SELECT count(*) FROM tasks').fetchone()[0] == 0
        discussion.resolve(self.project,proposal['decision_id'],'approve',proposal['hash'],'明确批准架构师离线提案及其分工、接口和验收范围','decision')
        self.record('architect_original_plan_explicitly_approved_before_task_creation',decision_id=proposal['decision_id'],hash=proposal['hash'])
        tasks = {}
        for item in plan['tasks']:
            tasks[item['key']] = Harness(self.store).create_task(self.project,item['agent_id'],item['goal'],item['test_argv'],
                'architect-plan-' + item['key'],[item['write_path']])
            task = tasks[item['key']]
            self.call('planning.requirements', task_id=task, requirements={'direction': None, 'skills': item['skills']},
                      expected_version=self.version(task), request_id='requirements-' + task)
            for parent_key in item['depends_on']:
                self.call('planning.depend',task_id=task,depends_on_task_id=tasks[parent_key],expected_version=self.version(task),request_id='dependency-' + task + '-' + parent_key)
        parent, child = tasks['implementation'], tasks['quality']
        self.record('authorized_tasks_and_dependency_derived_from_architect_output',source_message_id=architecture_source,tasks=tasks)
        self.rejected('dependency_cycle_rejected', 'DEPENDENCY_CYCLE', lambda: self.call('planning.depend',
            task_id=parent, depends_on_task_id=child, expected_version=self.version(parent), request_id='cycle'))
        self.rejected('dependent_task_blocked_before_acceptance', 'DEPENDENCY_BLOCKED', lambda: self.dispatch(child, quality))
        plan = self.call('planning.plan', task_id=parent)
        self.require(not next(item for item in plan['members'] if item['agent_id'] == quality)['eligible'], 'specialist_skill_gap_visible')

        run = self.dispatch(parent, backend)
        self.require(self.dispatch(parent, backend) == run, 'duplicate_dispatch_returns_original_run', run_id=run)
        self.rejected('same_task_has_no_second_writer', 'RUN_BUSY', lambda: Orchestrator(self.store).dispatch(
            self.project, parent, self.version(parent), self.store.get('agents', backend)['version'], 'second-writer', adapter='fake'))
        bound = DiscussionService(self.store).bound_references(self.store.get('runs', run))
        assert bound == [{'decision_id': proposal['decision_id'], 'hash': proposal['hash']}]
        self.candidate(run, lambda text: text.replace('return a - b', 'return a + b'),thread=thread,architecture_source=architecture_source)
        source = self.store.db.execute("SELECT id FROM messages WHERE run_id=? AND sender='assistant' ORDER BY sequence DESC LIMIT 1", (run,)).fetchone()[0]
        discussion.share(self.project, thread, source, 'share-original')
        self.rejected('candidate_only_does_not_release_dependency', 'DEPENDENCY_BLOCKED', lambda: self.dispatch(child, quality))
        key = self.queue(run)
        self.reopen()
        self.integrate(run, key)
        self.reopen()
        dependent = self.dispatch(child, quality)
        frozen = identity(self.store, self.store.get('runs', dependent))
        self.require(frozen['dependencies'][0]['run_id'] == run, 'dependent_run_binds_accepted_parent_after_reopen', run_id=dependent, parent_run=run)
        self.candidate(dependent, lambda text: text + '\n    def test_zero_and_large(self):\n        self.assertEqual(add(0, 0), 0)\n        self.assertEqual(add(10**9, 1), 1000000001)\n', 'test_calculator.py',thread=thread,architecture_source=architecture_source)
        self.integrate(dependent, self.queue(dependent))

        # Two independent writers deliberately reserve different worktrees at
        # capacity two, then prove FIFO and retain both same-file candidates.
        Orchestrator(self.store).configure_capacity(self.project, 2, 0, 'capacity-two')
        left, right = self.task(backend, '并行候选一', 'calculator.py'), self.task(backend, '并行候选二', 'calculator.py')
        first, second = self.dispatch(left, backend), self.dispatch(right, backend)
        extra = self.task(backend, '名额占满拒绝', 'calculator.py')
        self.rejected('two_reservations_enforce_capacity', 'DISPATCH_CAPACITY', lambda: self.dispatch(extra, backend))
        self.require(self.store.get('runs', first)['workspace'] != self.store.get('runs', second)['workspace'], 'parallel_writers_have_distinct_worktrees')
        self.candidate(first, lambda text: text.replace('return a + b', 'return sum((a, b))'))
        self.candidate(second, lambda text: text.replace('return a + b', 'return (a) + (b)'))
        a, b = self.queue(first), self.queue(second)
        self.rejected('second_queue_item_cannot_bypass_fifo', 'INTEGRATION_TURN', lambda: DesktopDelivery(self.store).execute(
            self.project, second, 'queue.review', {'queue_id': b}))
        retained = {item: manifest(self.store.get('runs', item)['workspace']) for item in (first, second)}
        self.integrate(first, a)
        self.rejected('same_file_conflict_requires_rework', 'INTEGRATION_CONFLICT', lambda: DesktopDelivery(self.store).execute(
            self.project, second, 'queue.review', {'queue_id': b}))
        assert all(manifest(self.store.get('runs', item)['workspace']) == retained[item] for item in retained)
        # Conflict already transitions the task back to ready. The next explicit
        # versioned dispatch is the new-attempt approval; do not apply a retry
        # transition intended for paused/failed/verifying tasks to a ready task.
        assert self.store.get('tasks', right)['state'] == 'ready'
        replacement = self.dispatch(right, backend)
        self.candidate(replacement, lambda text: text.replace('return sum((a, b))', 'return a + b'))
        self.integrate(replacement, self.queue(replacement))
        self.require(manifest(self.store.get('runs', second)['workspace']) == retained[second], 'rework_preserves_original_conflicting_candidate', original_run=second, replacement_run=replacement)

        fixture(self.root / 'foreign')
        foreign = self.store.project(self.root / 'foreign')
        outsider = self.store.create_agent(foreign, BACKEND_EXAMPLE, 'outsider')
        foreign_task = Harness(self.store).create_task(foreign, outsider, '外项目任务', [sys.executable,'-B','-m','unittest'], 'foreign-task', ['calculator.py'])
        self.rejected('cross_project_dependency_rejected', 'FORBIDDEN', lambda: self.call('planning.depend',
            task_id=extra, depends_on_task_id=foreign_task, expected_version=self.version(extra), request_id='foreign-edge'))
        accepted = run_tests(self.repo, [sys.executable, '-B', '-m', 'unittest'])
        self.require(accepted['exit_code'] == 0, 'accepted_combined_project_tests_pass', result=accepted)
        snapshot = self.root / 'snapshot'
        SnapshotService(self.store).create(snapshot)
        restored_root = self.root / 'restored'
        SnapshotService.restore(snapshot, restored_root)
        restored = Store(restored_root)
        try:
            queue = DesktopDelivery(restored).execute(self.project, replacement, 'queue.overview', {})
            assert [item['status'] for item in queue['items']] == ['completed','completed','completed','blocked','completed']
            assert DiscussionService(restored).decisions(self.project, True)[0]['hash'] == proposal['hash']
            assert restored.db.execute('SELECT content FROM messages WHERE id=?',(architecture_source,)).fetchone()[0] == original
            assert DiscussionService(restored).history(self.project,thread)['messages'][0]['sender_agent_id'] == architect
            accepted_repo = Path(restored.get('projects', self.project)['repo_path'])
            assert run_tests(accepted_repo, [sys.executable,'-B','-m','unittest'])['exit_code'] == 0
            self.record('full_snapshot_restores_decisions_dependencies_conflict_history_and_accepted_code', queue_statuses=[item['status'] for item in queue['items']])
        finally:
            restored.close()
        self.record('offline_service_scenario_complete', provider_calls=0, P4_complete=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    acceptance = Acceptance(args.output)
    try:
        acceptance.run()
    except Exception as failure:
        acceptance.record('FAILED', error=type(failure).__name__, message=str(failure))
        raise
    finally:
        acceptance.store.close()


if __name__ == '__main__':
    main()
