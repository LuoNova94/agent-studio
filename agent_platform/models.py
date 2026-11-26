"""DeepSeek wire format is confined here; tests inject an HTTP transport."""

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from .contracts import PlatformError, Turn, canonical, text


DEFAULT_MAX_OUTPUT_TOKENS = 2000


def validate_output_budget(value):
    """Reject bools, non-integers and out-of-range model output budgets."""
    if type(value) is not int or not 1 <= value <= 32768:
        raise PlatformError("VALIDATION_ERROR", "模型输出预算无效")
    return value


class ScriptedAdapter:
    """An explicitly labelled fixture, never a substitute for a real model test."""

    def complete(self, messages, tools):
        completed = [m for m in messages if m["role"] == "tool"]
        step = len(completed)
        for message in reversed(messages):
            if message["role"] != "user":
                continue
            try:
                summary = json.loads(message["content"])
            except (TypeError, ValueError):
                continue
            if isinstance(summary, dict) and summary.get("context_checkpoint") == 1:
                retained = set(summary["retained_call_ids"])
                step = summary["completed_operation_count"] + sum(m["tool_call_id"] not in retained for m in completed)
                break
        actions = [("test_run", {}), ("file_read", {"path": "calculator.py"})]
        if step < len(actions):
            name, args = actions[step]
        elif step == 2:
            content = json.loads(completed[-1]["content"])["content"]
            name, args = "file_patch", {"path": "calculator.py", "before": content,
                                        "after": content.replace("return a - b", "return a + b")}
        elif step == 3:
            name, args = "test_run", {}
        else:
            return Turn({"role": "assistant", "content": "离线脚本已完成示例修复，请独立验证。"})
        return Turn({"role": "assistant", "content": None, "tool_calls": [
            {"id": f"fixture-{step}", "type": "function",
             "function": {"name": name, "arguments": canonical(args)}}]})


class DeepSeekAdapter:
    def __init__(self, model: str | None = None, *, timeout: float = 30,
                 transport: Callable | None = None, on_delta: Callable[[str], None] | None = None,
                 max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS, api_key: str | None = None,
                 cancel_check: Callable[[], None] | None = None):
        self.key = (os.environ.get("DEEPSEEK_API_KEY", "") if api_key is None else api_key).strip()
        self.model = model or os.environ.get("DEEPSEEK_MODEL", "").strip()
        if not self.key or not self.model:
            raise PlatformError("MODEL_NOT_CONFIGURED", "请单独配置 DEEPSEEK_API_KEY 和 DEEPSEEK_MODEL")
        self.timeout = timeout
        validate_output_budget(max_output_tokens)
        self.max_output_tokens = max_output_tokens
        self.transport = transport or urllib.request.urlopen
        self.on_delta = on_delta or (lambda _: None)
        self.cancel_check = cancel_check or (lambda: None)

    def complete(self, messages, tools):
        self.cancel_check()
        body = {"model": self.model, "messages": messages,
                "stream": True, "stream_options": {"include_usage": True},
                "max_tokens": self.max_output_tokens, "thinking": {"type": "disabled"}}
        if tools:
            body["tools"] = tools
        request = urllib.request.Request(
            "https://api.deepseek.com/chat/completions", data=canonical(body).encode(),
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
        try:
            with self.transport(request, timeout=self.timeout) as response:
                return self._parse(response)
        except urllib.error.HTTPError as exc:
            # Never echo response bodies/headers, which could contain credentials.
            raise PlatformError("PROVIDER_ERROR", f"DeepSeek HTTP {exc.code}；未自动重试") from None
        except (OSError, TimeoutError) as exc:
            raise PlatformError("PROVIDER_ERROR", f"模型连接失败：{type(exc).__name__}") from None

    def _parse(self, response):
        content = []
        calls = {}
        usage = None
        finish = None
        size = 0
        done = False
        started = time.monotonic()
        # SSE metadata repeats for each token-sized fragment. Keep the original
        # bound at the default budget, scaling only for explicitly larger output.
        wire_limit = 1_000_000 * ((self.max_output_tokens + 1999) // 2000)
        for raw in response:
            self.cancel_check()
            if time.monotonic() - started > self.timeout:
                raise PlatformError("PROVIDER_ERROR", "模型流超时；本轮工具不执行")
            size += len(raw)
            if size > wire_limit or len(raw) > 100_000:
                raise PlatformError("PROVIDER_ERROR", "模型响应超过上限")
            line = raw.decode("utf-8").strip()
            if not line.startswith("data:"):
                continue
            value = line[5:].strip()
            if value == "[DONE]":
                done = True
                break
            try:
                data = json.loads(value)
                if data.get("error"):
                    raise PlatformError("PROVIDER_ERROR", "模型流返回错误")
                if data.get("usage") is not None:
                    usage = data["usage"]
                for choice in data.get("choices", []):
                    if choice.get("index", 0) != 0:
                        continue
                    finish = choice.get("finish_reason") or finish
                    delta = choice.get("delta", {})
                    if delta.get("content"):
                        content.append(delta["content"])
                        self.on_delta(delta["content"])
                    for fragment in delta.get("tool_calls", []):
                        index = fragment["index"]
                        call = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        call["id"] += fragment.get("id", "")
                        fn = fragment.get("function", {})
                        call["name"] += fn.get("name", "")
                        call["arguments"] += fn.get("arguments", "")
            except (KeyError, TypeError, AttributeError, ValueError, UnicodeError):
                raise PlatformError("PROVIDER_ERROR", "模型流格式不合法；本轮工具不执行") from None
        if not done or finish not in {"stop", "tool_calls"}:
            raise PlatformError("INCOMPLETE_MODEL_TURN", "模型流未完整结束；本轮工具不执行")
        result = {"role": "assistant", "content": "".join(content) or None}
        if calls:
            if finish != "tool_calls":
                raise PlatformError("INCOMPLETE_MODEL_TURN", "工具调用缺少正确结束原因")
            prepared = []
            ids = set()
            for call in calls.values():
                call_id = text(call["id"], "call_id", 200)
                if call_id in ids:
                    raise PlatformError("PROVIDER_ERROR", "工具调用 ID 重复")
                ids.add(call_id)
                try:
                    args = json.loads(call["arguments"])
                    if not isinstance(args, dict):
                        raise ValueError()
                except ValueError:
                    raise PlatformError("INCOMPLETE_MODEL_TURN", "工具参数不是完整 JSON 对象") from None
                prepared.append({"id": call_id, "type": "function", "function": {
                    "name": text(call["name"], "tool_name", 100), "arguments": canonical(args)}})
            result["tool_calls"] = prepared
        elif finish == "tool_calls":
            raise PlatformError("PROVIDER_ERROR", "工具结束原因与空调用列表不一致")
        return Turn(result, usage)
