"""A fixed command surface for the trusted desktop main process."""

from pathlib import Path

from .application import ApplicationService
from .contracts import PlatformError, text
from .settings import ModelSettings
from .chat import ChatService
from .desktop_runtime import DesktopRuntime
from .policies import ToolPolicies
from .desktop_planning import DesktopPlanning
from .desktop_discussions import DesktopDiscussions
from .request_validation import validate_request, validate_response


class CommandGateway:
    def __init__(self, store, *, allowed_projects=None, repository_grants=()):
        self.service = ApplicationService(store)
        self.models = ModelSettings(store)
        self.chat = ChatService(store)
        self.runtime = DesktopRuntime(store)
        self.policies = ToolPolicies(store)
        self.planning = DesktopPlanning(store)
        self.discussions = DesktopDiscussions(store)
        from .desktop_evaluation import DesktopEvaluation
        self.evaluation = DesktopEvaluation(store)
        from .desktop_learning import DesktopLearning
        self.learning = DesktopLearning(store)
        # Capabilities come from Main's trusted launch arguments, never request JSON.
        self.allowed_projects = None if allowed_projects is None else frozenset(allowed_projects)
        self.repository_grants = frozenset(Path(path).resolve() for path in repository_grants)

    def dispatch(self, method, params):
        value = self._dispatch(method, params)
        return validate_response('gateway', method, value, params)

    def _dispatch(self, method, params):
        params = validate_request("gateway", method, params)
        for key, value in params.items():
            if key.endswith("_id"):
                if value is None and method in {'tasks.list', 'permissions.current', 'permissions.configure'} and key == "agent_id":
                    continue
                if value is None and (method == 'discussions.create' and key == 'task_id' or method == 'discussions.propose' and key == 'supersedes_id'):
                    continue
                if value is None and method == 'evaluation.prepare' and key == 'parent_id':
                    continue
                if value is None and method == 'learning.propose' and key == 'supersedes_id':
                    continue
                params[key] = text(value, key, 200)
        if "project_id" in params:
            if self.allowed_projects is not None and params["project_id"] not in self.allowed_projects:
                raise PlatformError("FORBIDDEN", "当前窗口未获准访问该项目")
            self.service.project(params["project_id"])
        if method == "projects.list":
            return [project for project in self.service.projects()
                    if self.allowed_projects is None or project["id"] in self.allowed_projects]
        if method == "projects.register":
            path = Path(text(params["repo"], "repo", 2000)).resolve()
            if path not in self.repository_grants:
                raise PlatformError("FORBIDDEN", "目录未由桌面主进程授权选择")
            return self.service.register_project(path, params["name"], params["request_id"])
        handlers = {
            'learning.list':self.learning.list,
            'learning.get':self.learning.get,
            'learning.sources':self.learning.service.sources,
            'learning.usage':self.learning.service.usage,
            'learning.match':self.learning.match,
            'learning.propose':self.learning.propose,
            'learning.validate':self.learning.validate,
            'learning.activate':self.learning.activate,
            'learning.retire':self.learning.retire,
            'learning.feedback':self.learning.feedback,
            'learning.reconcile':self.learning.service.reconcile,
            'evaluation.prepare': self.evaluation.service.prepare,
            'evaluation.status': self.evaluation.service.status,
            'evaluation.evidence': self.evaluation.service.evidence_page,
            'evaluation.history': self.evaluation.service.history,
            'evaluation.settle': self.evaluation.service.settle,
            'evaluation.config': self.evaluation.config,
            'evaluation.claim': self.evaluation.claim,
            'evaluation.complete': self.evaluation.complete,
            'discussions.threads': self.discussions.threads,
            'discussions.history': self.discussions.history,
            'discussions.create': self.discussions.service.create,
            'discussions.join': self.discussions.service.join,
            'discussions.close': self.discussions.service.close,
            'discussions.send': self.discussions.service.send,
            'discussions.share': self.discussions.service.share,
            'discussions.propose': self.discussions.service.propose,
            'discussions.resolve': self.discussions.service.resolve,
            'discussions.decisions': self.discussions.service.decisions,
            'discussions.decision_page': self.discussions.decision_page,
            'discussions.review': self.discussions.review,
            'planning.plan': self.planning.plan,
            'planning.dispatch': self.planning.dispatch,
            'planning.depend': self.planning.tasks.add_dependency,
            'planning.assign': self.planning.tasks.assign,
            'planning.requirements': self.planning.orchestrator.requirements,
            'planning.capacity': self.planning.orchestrator.capacity,
            'planning.configure_capacity': self.planning.orchestrator.configure_capacity,
            'permissions.current': self.policies.current,
            'permissions.configure': self.policies.configure,
            "projects.get": self.service.project,
            "projects.rename": self.service.rename_project,
            "agents.list": self.service.agents,
            "agents.get": self.service.agent,
            "agents.create": self.service.create_agent,
            "agents.revise": self.service.revise_agent,
            "agents.archive": self.service.archive_agent,
            "agents.replace_architect": self.service.replace_architect,
            "conversations.history": self.service.history,
            "conversations.send": self.service.send,
            "tasks.list": self.service.tasks,
            "tasks.create": self.runtime.create_task,
            "tasks.decide": self.runtime.task_decision,
            "runtime.defaults": self.runtime.defaults,
            "runtime.status": self.runtime.status,
            "runtime.start": self.runtime.start,
            "runtime.resume": self.runtime.resume,
            "runtime.control": self.runtime.control,
            "runtime.config": self.runtime.config,
            "runtime.settle": self.runtime.settle,
            "runtime.bind_model": self.runtime.bind_model,
            "runtime.events": self.runtime.events,
            "runtime.recovery": self.runtime.recovery,
            "runtime.resolve_test": self.runtime.resolve_test,
            "models.current": self.models.current,
            "models.get": self.models.get,
            "models.configure": self.models.configure,
            "chat.prepare": self.chat.prepare,
            "chat.status": self.chat.status,
            "chat.latest": self.chat.latest,
            "chat.queue": self.chat.queue,
            "chat.stop": self.chat.stop,
            "chat.settle": self.chat.settle,
        }
        return handlers[method](**params)
