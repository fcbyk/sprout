from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

JsonDict = Dict[str, Any]

# 回填给模型时只保留协议认识的字段；供应商在原 message 里塞的 annotations、
# refusal、audio 之类字段直接透传会让部分端点 400。
WIRE_FIELDS = ("role", "content", "tool_calls", "tool_call_id", "name")


def _normalize_call(call: JsonDict) -> JsonDict:
    fn = call.get("function") or {}
    arguments = fn.get("arguments")
    if not isinstance(arguments, str):
        # 协议要求字符串，非流式响应偶尔会给成 dict
        arguments = json.dumps(arguments or {}, ensure_ascii=False)
    return {
        "id": call.get("id") or "",
        "type": call.get("type") or "function",
        "function": {"name": fn.get("name") or "", "arguments": arguments},
    }


def assistant_message(
    content: Optional[str] = None,
    tool_calls: Optional[List[JsonDict]] = None,
) -> JsonDict:
    message: JsonDict = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = [_normalize_call(call) for call in tool_calls]
    return message


def tool_message(call_id: str, content: str) -> JsonDict:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def to_wire(message: JsonDict) -> JsonDict:
    """把一条 assistant message 压成可回填的形状。

    纯工具调用轮的 content 是 null / ""，两种都要保留成 null 语义（不回填成 ""）。
    """
    out: JsonDict = {}
    for key in WIRE_FIELDS:
        if key in message and message[key] is not None:
            out[key] = message[key]

    if out.get("role") == "assistant":
        out.setdefault("content", None)
        calls = out.get("tool_calls")
        if calls:
            out["tool_calls"] = [_normalize_call(call) for call in calls]
        else:
            out.pop("tool_calls", None)

    return out


def get_content(message: JsonDict) -> Optional[str]:
    content = message.get("content")
    return content if isinstance(content, str) else None


def get_tool_calls(message: JsonDict) -> List[JsonDict]:
    return [_normalize_call(call) for call in (message.get("tool_calls") or [])]
