from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from ..permissions import READ, PermissionManager

JsonDict = Dict[str, Any]

MAX_OBSERVATION_CHARS = 24_000
SUMMARY_CHARS = 60

_TYPE_MAP: Dict[str, tuple] = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


@dataclass(frozen=True)
class ToolResult:
    """一次工具执行的结果。

    observation 回填给模型，summary 给终端渲染用，两者刻意分开：
    模型需要完整信息，人只需要一行。
    """

    observation: str
    ok: bool
    summary: str


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: JsonDict
    executor: Callable[[JsonDict], str]
    # 权限类别：read（只读，永远放行）/ write（路径沙箱 + 询问）/ command（名单 + 询问）
    permission: str = READ

    def schema(self) -> JsonDict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


_REGISTRY: Dict[str, ToolSpec] = {}


def register(spec: ToolSpec) -> ToolSpec:
    _REGISTRY[spec.name] = spec
    return spec


def specs() -> List[ToolSpec]:
    return [_REGISTRY[name] for name in sorted(_REGISTRY)]


def schemas() -> List[JsonDict]:
    return [spec.schema() for spec in specs()]


def validate(spec: ToolSpec, args: JsonDict) -> Optional[str]:
    """最小参数校验：必填、未知参数、基础类型。失败返回错误描述。"""
    if not isinstance(args, dict):
        return "参数必须是 JSON 对象"

    required = spec.parameters.get("required") or []
    for key in required:
        if key not in args:
            return f"缺少必填参数 '{key}'"

    properties = spec.parameters.get("properties") or {}
    for key, value in args.items():
        prop = properties.get(key)
        if prop is None:
            known = ", ".join(sorted(properties)) or "(无)"
            return f"未知参数 '{key}'，可用参数: {known}"
        expected = prop.get("type")
        if not expected:
            continue
        types = _TYPE_MAP.get(expected)
        if not types:
            continue
        # bool 是 int 的子类，避免 true 被当成 integer 通过
        if isinstance(value, bool) and expected in ("number", "integer"):
            return f"参数 '{key}' 应为 {expected}，收到布尔值"
        if not isinstance(value, types):
            return f"参数 '{key}' 应为 {expected}，收到 {type(value).__name__}"
    return None


def _summarize(text: str) -> str:
    first = text.strip().splitlines()[0] if text.strip() else ""
    if len(first) > SUMMARY_CHARS:
        first = first[:SUMMARY_CHARS] + "…"
    return first or "(无输出)"


def _permission_description(spec: ToolSpec, args: JsonDict) -> str:
    """把一次工具调用描述成人话，供「询问」时展示。"""
    if spec.name == "run_command":
        return f"执行命令：{args.get('command', '')}"
    return f"{spec.name}：{args.get('path', '')}"


def execute_tool_call(
    call: JsonDict, permissions: Optional[PermissionManager] = None
) -> ToolResult:
    """执行一个 tool_call，永远返回 ToolResult，绝不抛异常。

    模型幻觉工具名、漏参数、参数类型错、执行器抛错，全部转成文本 observation，
    让它下一轮有机会自己纠正。

    permissions 非 None 时，write / command 工具在执行前先过权限裁决；
    permissions 为 None（单测、无头脚本）时，非只读工具一律拒绝 ——
    宁可少做，也不能在没有授权能力的环境里静默写盘或执行命令。
    """
    function = call.get("function") or {}
    name = function.get("name") or call.get("name") or ""
    spec = _REGISTRY.get(name)
    if spec is None:
        available = ", ".join(_REGISTRY) or "(无)"
        reason = f"未知工具 '{name}'，可用工具: {available}"
        return ToolResult(f"Error: {reason}", False, reason)

    raw = function.get("arguments") or "{}"
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError as exc:
        reason = f"参数不是合法 JSON（{exc.msg}）"
        return ToolResult(f"Error: {reason}。收到的内容: {raw[:200]}", False, reason)

    error = validate(spec, args)
    if error:
        return ToolResult(f"Error: {error}", False, error)

    if spec.permission != READ:
        if permissions is None:
            reason = f"工具 {spec.name} 需要授权，但当前环境没有权限管理器"
            return ToolResult(f"Error: {reason}", False, reason)
        decision = permissions.resolve(
            spec.permission, args, _permission_description(spec, args)
        )
        if not decision.allowed:
            reason = f"操作被拒绝：{decision.reason}"
            return ToolResult(f"Error: {reason}", False, reason)

    try:
        output = spec.executor(args)
    except Exception as exc:  # 执行器内部错误也要回填，不能让整轮崩掉
        reason = f"{type(exc).__name__}: {exc}"
        return ToolResult(f"Error: {reason}", False, reason)

    text = output if isinstance(output, str) else str(output)
    if len(text) > MAX_OBSERVATION_CHARS:
        # 这只是兜底：会分页的工具（read_file / grep）本该自己控制在预算内，
        # 走到这里说明某个工具忘了限量，截断至少能保住 wire 请求不超长。
        text = (
            text[:MAX_OBSERVATION_CHARS]
            + f"\n... (已截断，原长 {len(text)} 字符，请缩小范围或分页读取)"
        )
    return ToolResult(text, True, _summarize(text))