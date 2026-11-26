import unittest
import test_harness as support
from agent_platform.contracts import PlatformError
from agent_platform.desktop_delivery import DesktopDelivery
from agent_platform.integration_queue import IntegrationCoordinator
from agent_platform.models import ScriptedAdapter


class DesktopQueueTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def candidate(self):
        task = self.task()
        run = self.harness.start(task, 'fake')
        self.harness.execute(run, ScriptedAdapter())
        service = DesktopDelivery(self.store)
        review = service.execute(self.project, run, 'candidate.review', {})
        service.execute(self.project, run, 'candidate.commit', {'review_hash': review['hash'], 'request_id':'commit'})
        return run, task

    def test_queue_requires_displayed_review_and_preserves_approval_across_service_restart(self):
        run, task = self.candidate()
        call = lambda action, **params: DesktopDelivery(self.store).execute(self.project, run, 'queue.' + action, params)
        current = call('overview')
        self.assertEqual(current['items'], [])
        queued = call('request', target_branch='fixture-base', expected_version=current['task_version'], request_id='queue')
        hidden = IntegrationCoordinator(self.store).review(self.project, queued['id'])
        with self.assertRaises(PlatformError) as failure:
            call('apply', queue_id=queued['id'], review_hash=hidden['hash'], request_id='not-displayed')
        self.assertEqual(failure.exception.code, 'APPROVAL_STALE')
        visible = call('review', queue_id=queued['id'])
        self.assertIn('return a + b', visible['review']['diff'])
        reopened = call('overview')
        self.assertEqual(reopened['head_id'], queued['id'])
        self.assertEqual(reopened['review']['hash'], visible['review']['hash'])
        applied = call('apply', queue_id=queued['id'], review_hash=visible['review']['hash'], request_id='apply')
        self.assertEqual(applied['status'], 'completed')
        self.assertEqual(call('apply', queue_id=queued['id'], review_hash=visible['review']['hash'], request_id='apply'), applied)
        self.assertEqual(call('reconcile')['items'][0]['status'], 'completed')
        self.assertEqual(self.store.get('tasks', task)['state'], 'completed')

    def test_other_run_cannot_operate_the_queue_and_stop_lifeline_is_forwarded(self):
        run, task = self.candidate()
        service = DesktopDelivery(self.store)
        version = self.store.get('tasks',task)['version']
        queued = service.execute(self.project, run, 'queue.request', {'target_branch':'fixture-base','expected_version':version,'request_id':'queue'})
        other = self.harness.start(self.task('other'), 'fake')
        for action, params in [('queue.review', {'queue_id':queued['id']}),
                               ('queue.cancel', {'queue_id':queued['id'],'reason':'错误运行','request_id':'wrong'})]:
            with self.assertRaises(PlatformError) as failure:
                service.execute(self.project, other, action, params)
            self.assertEqual(failure.exception.code, 'FORBIDDEN')
        from agent_platform.desktop_queue import DesktopQueue
        check = lambda: True
        self.assertIs(DesktopQueue(self.store, stop_check=check).queue.delivery.stop_check, check)
        with self.assertRaises(PlatformError):
            DesktopDelivery(self.store, stop_check=check).execute(self.project, run, 'queue.review', {'queue_id':queued['id']})
