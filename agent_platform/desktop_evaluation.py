"""Fixed metadata commands. Only Main can claim and finish a model review."""
import json

from .contracts import canonical
from .evaluation import EvaluationService


class DesktopEvaluation:
    def __init__(self, store):
        self.service = EvaluationService(store)

    def config(self, project_id, key):
        row, _ = self.service._load(project_id, key)
        return row['input']['model_config']

    def claim(self, project_id, key):
        value = self.service.claim(project_id, key)
        return {'id': key, 'token': value['token'], 'eligible': value['eligible'], 'bundle_json': canonical(value['bundle'])}

    def complete(self, project_id, key, token, report_json, error):
        report = json.loads(report_json) if report_json is not None else None
        return self.service.complete(project_id, key, token, report, error=error)
