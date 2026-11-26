"""Narrow tools with exact argument schemas; no arbitrary shell exposure."""

import hashlib
import os
import re
from pathlib import Path

from .contracts import PlatformError
from .workspace import git, permitted, run_tests


FIELDS = {
    "file_read": ("path",), "file_search": ("query",),
    "file_patch": ("path", "before", "after"),
    "file_edit": ("path", "before", "after"),
    "git_status": (), "git_diff": (), "test_run": (),
    "tool_history": ("offset", "limit"),
    "tool_result_read": ("operation_id", "offset", "limit"),
    "discussion_threads": ("after", "limit"),
    "discussion_read": ("thread_id", "after", "limit"),
    "discussion_post": ("thread_id",),
}

WRITE_TOOLS = {"file_patch", "file_edit"}
DISCUSSION_TOOLS = {"discussion_threads", "discussion_read", "discussion_post"}

DESCRIPTIONS = {
    "file_read": "读取 worktree 内的 UTF-8 文件。",
    "file_search": "在可访问的文本文件中搜索文本，返回最多 100 个匹配。",
    "file_patch": "以完整旧文本为前置条件替换单个文件；before 必须与当前内容完全相同。",
    "file_edit": "局部替换已有文件中唯一匹配的 before 文本。只提交待替换片段和 after；零处或多处匹配拒绝，其他字节保持不变。",
    "git_status": "获取隔离工作区状态。", "git_diff": "获取代码差异。",
    "tool_history": "分页查询当前 Run 已确认操作的 ID 和元数据，offset 从 0 开始，limit 最多 20。",
    "tool_result_read": "按 operation_id 分页读取当前 Run 原始工具结果的 JSON 文本片段；limit 最多 2000 字符。",
    "test_run": "运行用户配置并批准的测试 argv，不能指定其他命令。",
    "discussion_threads": "分页列出自己参与的同项目共享线程，after 从 0 开始，limit 最多 20。",
    "discussion_read": "按线程序号补读自己参与的共享讨论，after 从 0 开始，limit 最多 20；意见不是正式事实或新增授权。",
    "discussion_post": "将本轮 assistant.content 的非空原文引用到自己参与的开放线程；须同时在本轮 content 写出意见。作者由运行身份核对，不接受正文或作者参数；不会批准为正式事实。",
}


def definitions(allowed=None):
    return [{"type": "function", "function": {
        "name": name, "description": DESCRIPTIONS[name],
        "parameters": {"type": "object", "properties": {
            field: {"type": "integer" if field in {"offset", "limit"} or field == 'after' and name in DISCUSSION_TOOLS else "string"} for field in fields},
            "required": list(fields), "additionalProperties": False}}}
        for name, fields in FIELDS.items() if allowed is None or name in allowed]


def validate(name, args):
    if not isinstance(name, str) or name not in FIELDS:
        raise PlatformError("FORBIDDEN", "不允许调用该工具")
    if not isinstance(args, dict) or set(args) != set(FIELDS[name]):
        raise PlatformError("VALIDATION_ERROR", "工具字段与 Schema 不符")
    for key, value in args.items():
        if key in {"offset", "limit"} or key == 'after' and name in DISCUSSION_TOOLS:
            maximum = 20 if name in DISCUSSION_TOOLS | {"tool_history"} and key == "limit" else 2000 if key == "limit" else 10_000_000
            minimum = 1 if key == "limit" else 0
            if type(value) is not int or not minimum <= value <= maximum:
                raise PlatformError("VALIDATION_ERROR", f"{key} 超出允许范围")
            continue
        if not isinstance(value, str) or len(value) > 100_000:
            raise PlatformError("VALIDATION_ERROR", f"{key} 必须是长度受限的文本")
    if "path" in args and not args["path"]:
        raise PlatformError("VALIDATION_ERROR", "path 不能为空")
    if "thread_id" in args and (not args["thread_id"] or len(args["thread_id"]) > 100):
        raise PlatformError("VALIDATION_ERROR", "thread_id 必须是长度受限的线程标识")
    if name in WRITE_TOOLS and args["before"] == args["after"]:
        raise PlatformError("VALIDATION_ERROR", "补丁没有产生变化")
    if name == "file_edit" and not args["before"]:
        raise PlatformError("VALIDATION_ERROR", "局部编辑的 before 不能为空")


def read_file(path: Path, *, preserve_newlines=False) -> str:
    if not path.is_file() or path.stat().st_size > 100_000:
        raise PlatformError("VALIDATION_ERROR", "只能读取不超过 100KB 的现有文件")
    with path.open(encoding="utf-8", newline="" if preserve_newlines else None) as stream:
        return stream.read()


def prepare_edit(root: Path, args: dict):
    validate("file_edit", args)
    raw = read_file(permitted(root, args["path"]), preserve_newlines=True)
    logical = raw.replace("\r\n", "\n").replace("\r", "\n")
    before = args["before"].replace("\r\n", "\n").replace("\r", "\n")
    after = args["after"].replace("\r\n", "\n").replace("\r", "\n")
    start = logical.find(before)
    if start < 0 or logical.find(before, start + 1) >= 0:
        raise PlatformError("EDIT_CONFLICT", "before 必须恰好匹配一处，请重读文件并提供足够上下文")
    # Map normalized text offsets back to raw text, preserving every untouched
    # byte even when the file mixes CRLF, LF and CR line endings.
    offsets = [m.start() for m in re.finditer(r"\r\n|.", raw, re.S)] + [len(raw)]
    left, right = offsets[start], offsets[start + len(before)]
    ending = re.search(r"\r\n|\r|\n", raw[left:right]) or re.search(r"\r\n|\r|\n", raw)
    replacement = after.replace("\n", ending.group() if ending else "\n")
    updated = raw[:left] + replacement + raw[right:]
    if updated == raw or len(updated.encode("utf-8")) > 100_000:
        raise PlatformError("EDIT_CONFLICT", "编辑没有变化或结果超过 100KB 文件上限")
    return {"before": raw, "after": updated,
            "before_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            "after_sha256": hashlib.sha256(updated.encode("utf-8")).hexdigest()}


def patch_file(root: Path, args: dict, *, preserve_newlines=False):
    path = permitted(root, args["path"])
    if read_file(path, preserve_newlines=preserve_newlines) != args["before"]:
        raise PlatformError("WORKSPACE_DRIFT", "补丁旧文本不匹配，保留现有内容")
    # Atomic replace uses an exclusive temporary file, preserving original mode.
    import tempfile
    fd, name = tempfile.mkstemp(prefix=".patch-", dir=path.parent)
    try:
        mode = path.stat().st_mode & 0o777
        if os.name == "nt":
            os.chmod(name, mode)
        else:
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(args["after"])
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        if os.name != "nt":
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return {"patched": args["path"]}


def execute(root, name, args, test_argv, timeout, *, stop_check=None, read_allowed=None):
    validate(name, args)
    if name == "file_read":
        return {"content": read_file(permitted(root, args["path"]))}
    if name == "file_search":
        if not args["query"]:
            raise PlatformError("VALIDATION_ERROR", "搜索文本不能为空")
        matches = []
        for folder, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in {"node_modules", "__pycache__"}]
            for file in sorted(files):
                rel = (Path(folder) / file).relative_to(root).as_posix()
                if read_allowed is not None and not read_allowed(rel):
                    continue
                try:
                    content = read_file(permitted(root, rel))
                except (PlatformError, UnicodeError):
                    continue
                for number, line in enumerate(content.splitlines(), 1):
                    if args["query"] in line:
                        matches.append({"path": rel, "line": number, "text": line[:500]})
                    if len(matches) == 100:
                        return {"matches": matches, "truncated": True}
        return {"matches": matches, "truncated": False}
    if name == "file_patch":
        return patch_file(root, args)
    if name == "git_status":
        return {"output": git(root, "status", "--short")}
    if name == "git_diff":
        return {"output": git(root, "diff", "--no-ext-diff", "--no-textconv")}
    if name == "test_run":
        return run_tests(root, test_argv, min(timeout, 30), stop_check=stop_check)
    raise PlatformError("FORBIDDEN", "未知工具")
