"""Bounded experience views shared by the fixed desktop gateway."""
from .learning import LearningService


def present(row):
    value = dict(row)
    if row['validation']:
        value['validation'] = {'hash':row['validation']['hash']}
        for category in ('positive','negative'):
            value['validation'][category] = [{'task_id':item['context']['task_id'],'goal':item['context']['goal'],
                'applies':item['applies'],'gaps':item['gaps']} for item in row['validation'][category]]
    return value


class DesktopLearning:
    def __init__(self, store):
        self.service = LearningService(store)

    def get(self, **params):
        return present(self.service.get(**params))

    def list(self, **params):
        return [{'id':row['id'],'revision':row['revision'],'effective_status':row['effective_status'],
            'data':{'title':row['data']['title']},'source':{'offline':row['source']['offline']} if row['source'] else None,
            'cursor':row['cursor']} for row in self.service.list(**params)]

    def propose(self, **params):
        return present(self.service.propose(**params))

    def validate(self, **params):
        return present(self.service.validate(**params))

    def activate(self, **params):
        return present(self.service.activate(**params))

    def retire(self, **params):
        return present(self.service.deactivate(**params))

    def feedback(self, **params):
        return present(self.service.feedback(**params))

    def match(self, project_id, experience_id, task_id):
        result = self.service.match(project_id,experience_id,task_id)
        return {'id':experience_id,'task_id':task_id,'applies':result['applies'],'gaps':result['gaps']}
