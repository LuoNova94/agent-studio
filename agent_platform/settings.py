"""Immutable model choices. Credentials live in the desktop vault, never SQLite."""

import json
import re

from .contracts import PlatformError, canonical, text
from .storage import now


class ModelSettings:
    def __init__(self, store):
        self.store = store

    def current(self, project_id):
        self.store.get("projects", project_id)
        row = self.store.db.execute(
            "SELECT * FROM model_configs WHERE project_id=? ORDER BY version DESC LIMIT 1", (project_id,)).fetchone()
        return {"configured": True, **dict(row)} if row else {"configured": False, "project_id": project_id, "version": 0}

    def get(self, project_id, version):
        self.store.get("projects", project_id)
        if type(version) is not int or version < 1:
            raise PlatformError("VALIDATION_ERROR", "模型配置版本无效")
        row = self.store.db.execute(
            "SELECT * FROM model_configs WHERE project_id=? AND version=?", (project_id, version)).fetchone()
        if row is None:
            raise PlatformError("NOT_FOUND", "模型配置不存在")
        return {"configured": True, **dict(row)}

    def configure(self, project_id, model, credential_ref, expected_version, request_id):
        model = text(model, "model", 100)
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", model) or
                not isinstance(credential_ref, str) or not re.fullmatch(r"[0-9a-f]{32}", credential_ref) or
                type(expected_version) is not int or expected_version < 0):
            raise PlatformError("VALIDATION_ERROR", "模型名称、凭据引用或配置版本无效")
        value = {"command": "models.configure", "project_id": project_id, "model": model,
                 "credential_ref": credential_ref, "expected_version": expected_version}
        with self.store.transaction():
            previous = self.store.receipt(request_id, value)
            if previous:
                return json.loads(previous)
            current = self.current(project_id)
            if current["version"] != expected_version:
                raise PlatformError("VERSION_CONFLICT", "模型设置已改变，请刷新后再保存")
            version = expected_version + 1
            self.store.db.execute("INSERT INTO model_configs VALUES(?,?,'deepseek',?,?,?)",
                                  (project_id, version, model, credential_ref, now()))
            result = self.get(project_id, version)
            self.store.remember(request_id, value, canonical(result))
            return result

    def snapshot(self, project_id, version=None):
        config = self.current(project_id) if version is None else self.get(project_id, version)
        if not config["configured"]:
            raise PlatformError("MODEL_NOT_CONFIGURED", "请先配置项目模型")
        return {key: config[key] for key in ("project_id", "version", "provider", "model", "credential_ref")}

    def validate_snapshot(self, project_id, snapshot):
        if (not isinstance(snapshot, dict) or set(snapshot) != {
                "project_id", "version", "provider", "model", "credential_ref"} or
                snapshot.get("project_id") != project_id):
            raise PlatformError("VALIDATION_ERROR", "运行模型配置必须属于当前项目，且只能保存配置引用")
        expected = self.snapshot(project_id, snapshot["version"])
        if snapshot != expected:
            raise PlatformError("MODEL_CONFIG_CONFLICT", "运行模型配置与已保存版本不符")
        return expected
