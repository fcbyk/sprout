from __future__ import annotations

from .registry import (
    MAX_OBSERVATION_CHARS,
    ToolResult,
    ToolSpec,
    execute_tool_call,
    register,
    schemas,
    specs,
    validate,
)

# 导入即注册。工具越多越要注意这里的顺序无关性。
from . import fs as _fs  # noqa: E402,F401
from . import search as _search  # noqa: E402,F401
from . import write as _write  # noqa: E402,F401

__all__ = [
    "MAX_OBSERVATION_CHARS",
    "ToolResult",
    "ToolSpec",
    "execute_tool_call",
    "register",
    "schemas",
    "specs",
    "validate",
]