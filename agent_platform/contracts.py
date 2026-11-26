"""Versioned input validation shared by CLI, storage and model adapters."""

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Protocol


class PlatformError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def text(value: Any, field: str, limit: int = 4000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise PlatformError("VALIDATION_ERROR", f"{field} 必须是非空文本，最长 {limit} 字符")
    return value.strip()


# Unicode casefold can expand a source profile key; these limits also admit
# the stored canonical value on reads and when the desktop submits it again.
MATCH_SKILL_LIMIT = 300
MATCH_DIRECTION_LIMIT = 1500


def validate_profile(data: dict) -> dict:
    if not isinstance(data, dict):
        raise PlatformError("VALIDATION_ERROR", "Agent 配置必须是对象")
    allowed = {"name", "direction", "responsibilities", "boundaries", "skills"}
    if set(data) != allowed:
        raise PlatformError("VALIDATION_ERROR", f"配置字段必须为 {sorted(allowed)}")
    result = {"name": text(data["name"], "name", 100),
              "direction": text(data["direction"], "direction", 500)}
    for field in ("responsibilities", "boundaries"):
        values = data[field]
        if not isinstance(values, list) or not 1 <= len(values) <= 30:
            raise PlatformError("VALIDATION_ERROR", f"{field} 需要 1—30 个条目")
        result[field] = [text(v, field) for v in values]
    nodes = data["skills"]
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 100:
        raise PlatformError("VALIDATION_ERROR", "技能树需要 1—100 个节点")
    parents = {}
    normalized = []
    for node in nodes:
        if not isinstance(node, dict) or set(node) - {"id", "parent_id", "name", "expected_level"}:
            raise PlatformError("VALIDATION_ERROR", "技能节点含非法字段")
        key = text(node.get("id"), "skill.id", 100)
        name = text(node.get("name"), "skill.name", 200)
        if key in parents:
            raise PlatformError("VALIDATION_ERROR", "技能 ID 重复")
        parent = node.get("parent_id")
        if parent is not None:
            parent = text(parent, "skill.parent_id", 100)
        if node.get("expected_level") not in (None, "basic", "proficient", "advanced"):
            raise PlatformError("VALIDATION_ERROR", "预期熟练度无效")
        parents[key] = parent
        normalized.append({"id": key, "name": name, **({"parent_id": parent} if parent is not None else {}),
                           **({"expected_level": node["expected_level"]} if node.get("expected_level") is not None else {})})
    if len(normalized) == 1 and normalized[0]["name"].casefold() in {"全能", "all", "everything"}:
        raise PlatformError("VALIDATION_ERROR", "请填写具体技能，不能仅声明全能")
    for key in parents:
        seen = set()
        while key is not None:
            if key not in parents or key in seen or len(seen) >= 8:
                raise PlatformError("VALIDATION_ERROR", "技能树包含环、缺失父节点或深度超过 8")
            seen.add(key)
            key = parents[key]
    result["skills"] = normalized
    return result


ARCHITECT = {
    "name": "架构师", "direction": "架构与任务协调",
    "responsibilities": ["澄清需求、拆分任务、提出接口和架构方案"],
    "boundaries": ["不替用户授权，不自动创建 Agent，不绕过工具和质量门禁"],
    "skills": [{"id": "architecture", "name": "系统设计"}],
}

BACKEND_EXAMPLE = {
    "name": "后端 Agent", "direction": "Python 后端",
    "responsibilities": ["实现任务要求并运行相关测试"],
    "boundaries": ["只修改任务 worktree，不扩大范围"],
    "skills": [{"id": "python", "name": "Python"},
               {"id": "testing", "parent_id": "python", "name": "单元测试"}],
}


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class Turn:
    message: dict
    usage: dict | None = None


class Adapter(Protocol):
    def complete(self, messages: list[dict], tools: list[dict]) -> Turn: ...
