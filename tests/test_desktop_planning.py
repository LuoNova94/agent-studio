import unittest
import test_harness as support
from agent_platform.contracts import BACKEND_EXAMPLE, PlatformError
from agent_platform.gateway import CommandGateway


class DesktopPlanningTest(unittest.TestCase):
    setUp = support.HarnessTest.setUp
    tearDown = support.HarnessTest.tearDown
    task = support.HarnessTest.task

    def test_typed_plan_dependency_requirements_and_assignment(self):
        gateway = CommandGateway(self.store, allowed_projects=[self.project])
        parent, child = self.task('parent'), self.task('child')
        plan = gateway.dispatch('planning.plan', {'project_id': self.project, 'task_id': child})
        self.assertEqual(plan['task_id'], child)
        edge = gateway.dispatch('planning.depend', {'project_id': self.project, 'task_id': child,
            'depends_on_task_id': parent, 'expected_version': 1, 'request_id': 'edge'})
        self.assertEqual(edge['version'], 2)
        gateway.dispatch('planning.requirements', {'project_id': self.project, 'task_id': child,
            'requirements': {'direction': None, 'skills': ['python']}, 'expected_version': 2, 'request_id': 'requirements'})
        other = self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'name': 'other'}, 'other')
        assigned = gateway.dispatch('planning.assign', {'project_id': self.project, 'task_id': child,
            'agent_id': other, 'expected_version': 3, 'request_id': 'assign'})
        self.assertEqual(assigned['agent_id'], other)
        self.assertEqual(gateway.dispatch('planning.plan', {'project_id': self.project, 'task_id': child})['dependencies'][0]['depends_on_task_id'], parent)
        limit = gateway.dispatch('planning.configure_capacity', {'project_id': self.project, 'max_active': 2, 'expected_version': 0, 'request_id': 'capacity'})
        self.assertEqual(limit['max_active'], 2)

    def test_project_boundary_unknown_parameters_and_response_identity(self):
        from agent_platform.request_validation import validate_response
        gateway = CommandGateway(self.store, allowed_projects=[self.project])
        task = self.task()
        for params in ({'project_id': 'foreign', 'task_id': task}, {'project_id': self.project, 'task_id': task, 'actor': 'user'}):
            with self.assertRaises(PlatformError):
                gateway.dispatch('planning.plan', params)
        with self.assertRaises(PlatformError):
            validate_response('gateway', 'planning.assign', {'task_id': task, 'agent_id': 'forged', 'version': 2},
                              {'project_id': self.project, 'task_id': task, 'agent_id': self.agent})

    def test_visible_choices_use_backend_unicode_matching_identity(self):
        self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'direction': 'Straße', 'skills': [{'id': 'Straße', 'name': '专业技能'}]}, 'unicode')
        plan = CommandGateway(self.store).dispatch('planning.plan', {'project_id': self.project, 'task_id': self.task()})
        self.assertIn({'id': 'strasse', 'name': 'Straße'}, plan['direction_choices'])
        self.assertIn({'id': 'strasse', 'name': '专业技能'}, plan['skill_choices'])

    def test_expanded_unicode_choices_and_requirements_round_trip(self):
        direction, skill = 'ß' * 500, 'ß' * 100
        self.store.create_agent(self.project, {**BACKEND_EXAMPLE, 'direction': direction, 'skills': [{'id': skill, 'name': '展开技能'}]}, 'expanded')
        gateway = CommandGateway(self.store)
        task = self.task()
        plan = gateway.dispatch('planning.plan', {'project_id': self.project, 'task_id': task})
        self.assertIn({'id': skill.casefold(), 'name': '展开技能'}, plan['skill_choices'])
        params = {'project_id': self.project, 'task_id': task, 'requirements': {'direction': direction.casefold(), 'skills': [skill.casefold()]},
                  'expected_version': 1, 'request_id': 'expanded-requirements'}
        gateway.dispatch('planning.requirements', params)
        self.assertEqual(gateway.dispatch('planning.plan', {'project_id': self.project, 'task_id': task})['requirements'], params['requirements'])

    def test_unmatched_requirements_remain_visible_at_canonical_limits(self):
        from agent_platform.contracts import MATCH_DIRECTION_LIMIT, MATCH_SKILL_LIMIT
        gateway = CommandGateway(self.store)
        task = self.task()
        requirements = {'direction': 'd' * MATCH_DIRECTION_LIMIT, 'skills': ['s' * MATCH_SKILL_LIMIT]}
        gateway.dispatch('planning.requirements', {'project_id': self.project, 'task_id': task,
            'requirements': requirements, 'expected_version': 1, 'request_id': 'unmatched'})
        plan = gateway.dispatch('planning.plan', {'project_id': self.project, 'task_id': task})
        self.assertEqual(plan['requirements'], requirements)
        self.assertIn({'id': requirements['direction'], 'name': requirements['direction']}, plan['direction_choices'])
        self.assertIn({'id': requirements['skills'][0], 'name': requirements['skills'][0]}, plan['skill_choices'])
        self.assertFalse(plan['capability_available'])

    def test_dispatch_pins_reviewed_task_profile_and_model_without_provider_calls(self):
        from agent_platform.settings import ModelSettings
        ModelSettings(self.store).configure(self.project, 'saved-model', 'a' * 32, 0, 'model')
        gateway = CommandGateway(self.store)
        task = self.task()
        params = {'project_id': self.project, 'task_id': task, 'expected_version': 1,
                  'profile_version': 1, 'model_version': 1, 'budget': {}, 'request_id': 'dispatch'}
        for override in ({'expected_version': 2}, {'profile_version': 2}):
            with self.assertRaises(PlatformError) as failure:
                gateway.dispatch('planning.dispatch', {**params, **override})
            self.assertEqual(failure.exception.code, 'VERSION_CONFLICT')
            self.assertEqual(self.store.db.execute('SELECT count(*) FROM runs').fetchone()[0], 0)
        run = gateway.dispatch('planning.dispatch', params)
        self.assertTrue(run['execution']['pending'])
        self.assertEqual(run['model_version'], 1)
        self.assertEqual(gateway.dispatch('planning.dispatch', params)['run_id'], run['run_id'])
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM runs').fetchone()[0], 1)
