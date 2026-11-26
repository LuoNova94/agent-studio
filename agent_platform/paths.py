"""The file access boundary shared by execution and recovery."""

import os
from pathlib import Path

from .contracts import PlatformError
from .native import is_link


def permitted(root: Path, relative: str, *, allow_hidden=False) -> Path:
    if not isinstance(relative, str) or not relative or len(relative) > 1000:
        raise PlatformError("VALIDATION_ERROR", "文件路径无效")
    path = Path(relative)
    if path.is_absolute() or path.drive or path.root or any(
            p.casefold() in ("..", ".git") or (not allow_hidden and p.startswith(".")) for p in path.parts):
        raise PlatformError("FORBIDDEN", "只允许访问工作区内的非隐藏文件")
    if os.name == "nt" and any(":" in p or p.endswith((".", " ")) or Path(p).is_reserved() for p in path.parts):
        raise PlatformError("FORBIDDEN", "不允许 Windows 数据流、设备名或有歧义的文件名")
    if any(part in {"node_modules", "__pycache__", ".venv"} for part in path.parts):
        raise PlatformError("FORBIDDEN", "禁止访问依赖与缓存目录")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise PlatformError("FORBIDDEN", "路径通过符号链接逃逸工作区")
    current = root
    for part in path.parts:
        current = current / part
        if is_link(current):
            raise PlatformError("FORBIDDEN", "不读写符号链接或重解析点")
    return resolved
