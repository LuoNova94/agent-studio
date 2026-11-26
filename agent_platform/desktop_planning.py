"""Fixed project-scoped planning surface for the desktop Main process."""
from .orchestration import Orchestrator
from .planning import TaskPlanning


class DesktopPlanning:
    def __init__(self, store):
        self.store = store
        self.orchestrator = Orchestrator(store)
        self.tasks = TaskPlanning(store)

    def dispatch(self, project_id, task_id, expected_version, profile_version, model_version, budget, request_id):
        from .settings import ModelSettings
        from .desktop_runtime import DesktopRuntime
        config = ModelSettings(self.store).snapshot(project_id, model_version)
        run = self.orchestrator.dispatch(project_id, task_id, expected_version, profile_version, request_id,
                                         model_config=config, **budget)
        return DesktopRuntime(self.store).status(project_id, run)

    def plan(self, project_id, task_id):
        import json
        plan = self.orchestrator.plan(project_id, task_id)
        directions, skills = {}, {}
        for row in self.store.db.execute('SELECT p.data FROM profiles p JOIN agents a ON a.id=p.agent_id AND a.version=p.version WHERE a.project_id=?', (project_id,)):
            profile = json.loads(row[0])
            directions[profile['direction'].casefold()] = profile['direction']
            for skill in profile['skills']:
                skills[skill['id'].casefold()] = skill['name']
        for key in plan['requirements']['skills']:
            skills.setdefault(key, key)
        if plan['requirements']['direction']:
            directions.setdefault(plan['requirements']['direction'], plan['requirements']['direction'])
        return {**plan, 'direction_choices': [{'id': key, 'name': value} for key, value in sorted(directions.items())],
                'skill_choices': [{'id': key, 'name': value} for key, value in sorted(skills.items())],
                'dependencies': self.tasks.dependencies(project_id, task_id)}
