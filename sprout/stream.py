from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

JsonDict = Dict[str, Any]


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class Finish:
    message: JsonDict
    finish_reason: Optional[str]


class StreamAccumulator:
    """把 OpenAI 兼容的流式 chunk 归一化成一条完整的 assistant message。

    工具调用的 arguments 是字符串，且按 index 分片到达：``id`` 和 ``name`` 通常只在
    首片出现，后续分片只补 ``arguments``。这里按 index 累积，最后按出现顺序输出。
    """

    def __init__(self) -> None:
        self._text: List[str] = []
        self._calls: Dict[int, JsonDict] = {}
        self.finish_reason: Optional[str] = None

    def feed(self, chunk: JsonDict) -> Optional[str]:
        """吃一个 chunk，返回本次新增的正文片段（没有正文时返回 None）。"""
        choices = chunk.get("choices") or []
        if not choices:
            # 只带 usage 的收尾 chunk，choices 为空数组
            return None

        choice = choices[0]
        if choice.get("finish_reason"):
            self.finish_reason = choice["finish_reason"]

        delta = choice.get("delta") or {}
        for raw in delta.get("tool_calls") or []:
            index = raw.get("index", 0)
            slot = self._calls.setdefault(
                index, {"id": None, "name": None, "arguments": ""}
            )
            if raw.get("id"):
                slot["id"] = raw["id"]
            fn = raw.get("function") or {}
            if fn.get("name"):
                slot["name"] = fn["name"]
            if fn.get("arguments"):
                slot["arguments"] += fn["arguments"]

        text = delta.get("content")
        if text:
            self._text.append(text)
            return text
        return None

    def message(self) -> JsonDict:
        content = "".join(self._text)
        message: JsonDict = {"role": "assistant", "content": content or None}
        if self._calls:
            message["tool_calls"] = [
                {
                    "id": slot["id"] or "",
                    "type": "function",
                    "function": {
                        "name": slot["name"] or "",
                        "arguments": slot["arguments"] or "{}",
                    },
                }
                for _, slot in sorted(self._calls.items())
            ]
        return message

    def finish(self) -> Finish:
        return Finish(message=self.message(), finish_reason=self.finish_reason)
