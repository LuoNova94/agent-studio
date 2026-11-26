"""Project-scoped delivery commands; all Git effects stay in DeliveryService."""
import json

from .contracts import PlatformError, digest, text
from .desktop_runtime import DesktopRuntime, test_summary
from .integration import DeliveryService
from .workspace import git
from .request_validation import validate_request, validate_response


def visible_review(review):
    # Approval must never apply to a silently clipped Diff.
    if len(review["diff"]) > 400000:
        raise PlatformError("REVIEW_LIMIT", "改动超过桌面完整审阅上限，请拆分任务后重新审阅")
    result = {key: review[key] for key in ("action", "run_id", "hash", "diff", "scope")}
    result["changed_files"] = review.get("changed_files", [])
    if "target" in review:
        result.update(target_branch=review["target"]["branch"], target_head=review["target"]["head"],
                      candidate_commit=review["candidate_commit"], test=test_summary(review["test"]))
    return result


def visible_result(value):
    if isinstance(value, list):
        return [visible_result(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: visible_result(item) for key, item in value.items()}
    if 'exit_code' in result and isinstance(result.get('output'), str) and len(result['output']) > 2000:
        result['output'] = result['output'][:2000]
        result['output_clipped'] = True
    return result


class DesktopDelivery:
    def __init__(self, store, *, stop_check=None):
        self.store = store
        self.runtime = DesktopRuntime(store)
        self.delivery = DeliveryService(store, stop_check=stop_check)
        self.stop_check = stop_check

    def execute(self, project_id, run_id, action, params):
        value = visible_result(self._execute(project_id, run_id, action, params))
        return validate_response('delivery', action, value, {**params, 'run_id': run_id})

    def _execute(self, project_id, run_id, action, params):
        self.runtime._run(project_id, run_id)
        params = validate_request("delivery", action, params)
        self.delivery._check_stop()
        if action == 'evaluation.checks':
            from .evaluation import EvaluationService
            return EvaluationService(self.store).run_checks(project_id, run_id, **params, stop_check=self.stop_check)
        for name, value in params.items():
            if name not in {"processes_stopped", "expected_version"}:
                params[name] = text(value, name, 2000 if name == "reason" else 200)
        if action.startswith('queue.'):
            from .desktop_queue import DesktopQueue
            return DesktopQueue(self.store, stop_check=self.stop_check).execute(project_id, run_id, action, params)
        if "delivery_id" in params:
            row, _ = self.delivery._load(params["delivery_id"])
            if row["run_id"] != run_id:
                raise PlatformError("FORBIDDEN", "交付记录不属于当前运行")
        if action == "overview":
            return self.overview(project_id, run_id)
        if action == "candidate.review":
            review = self.delivery.review_commit(run_id)
            visible = visible_review(review)
            with self.store.transaction():
                self.store.event(run_id, "desktop.candidate.reviewed", review)
            return visible
        if action == "candidate.commit":
            # Desktop approves only a review that was actually returned for display.
            row = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type='desktop.candidate.reviewed' AND json_extract(payload,'$.hash')=? ORDER BY sequence DESC LIMIT 1",
                                        (run_id, params["review_hash"])).fetchone()
            if row is None:
                raise PlatformError("APPROVAL_STALE", "先在桌面查看完整候选改动，再批准提交")
            review = self.store.load_json(run_id, row[0])
            if digest({key: value for key, value in review.items() if key != 'hash'}) != params["review_hash"]:
                raise PlatformError("DELIVERY_CORRUPT", "候选审阅校验失败")
            return self.delivery.commit(run_id, **params)
        if action == "integration.review":
            return visible_review(self.delivery.review_integration(run_id, **params))
        if action == "integration.apply":
            return self.delivery.integrate(run_id, **params)
        if action == "delivery.resume":
            return self.delivery.resume(params["delivery_id"])
        return self.delivery.abandon(params["delivery_id"], params["request_id"], reason=params["reason"], processes_stopped=params["processes_stopped"])

    def overview(self, project_id, run_id):
        run = self.runtime._run(project_id, run_id)
        records = []
        for item in self.store.db.execute("SELECT id FROM deliveries WHERE run_id=? ORDER BY created_at,id", (run_id,)):
            row, args = self.delivery._load(item["id"])
            result = self.store.load_json(run_id, row["result"]) if row["result"] else {}
            records.append({"id": row["id"], "kind": row["kind"], "status": row["status"],
                "review_hash": args["review"]["hash"], "commit": args["commit"], "created_at": row["created_at"],
                "test": test_summary(result.get("test", result.get("result", {}))) if result else None,
                "reason": result.get("reason", "")})
        latest = {}
        for kind, event in (("candidate", "desktop.candidate.reviewed"), ("integration", "integration.reviewed")):
            row = self.store.db.execute("SELECT payload FROM events WHERE run_id=? AND type=? ORDER BY sequence DESC LIMIT 1", (run_id, event)).fetchone()
            if row:
                review = self.store.load_json(run_id, row[0])
                if digest({key: value for key, value in review.items() if key != 'hash'}) != review["hash"]:
                    raise PlatformError("DELIVERY_CORRUPT", "审阅记录校验失败")
                latest[kind] = visible_review(review)
        project = self.store.get("projects", project_id)
        branches = git(project["repo_path"], "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
        return {"run_id": run_id, "task_state": self.store.get("tasks", run["task_id"])["state"],
                "deliveries": records, "reviews": latest, "branches": branches}
