from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional

from .ai import AIService, ChatRequest, close_quietly
from .messages import get_content, get_tool_calls, to_wire, tool_message
from .stream import StreamAccumulator
from .tools import ToolResult, execute_tool_call, schemas

JsonDict = Dict[str, Any]

DEFAULT_MAX_STEPS = 8


class TurnInterrupted(RuntimeError):
    """当前步骤中途被用户中断。

    已完成的步骤保留在 messages 里（它们构成合法的 wire 序列），只回滚被打断的那一步，
    否则会留下只有 tool_calls 没有 tool 消息的孤儿 assistant。
    """


@dataclass(frozen=True)
class TurnResult:
    text: str
    stop_reason: str  # answer | empty | max_steps
    steps: int


class Hooks:
    """循环对外的事件出口。默认实现什么都不做，方便单测。"""

    def on_step_start(self, step: int) -> None:
        pass

    def on_text(self, delta: str) -> None:
        pass

    def on_step_end(self, step: int) -> None:
        pass

    def on_tool_call(self, name: str, arguments: str, result: ToolResult) -> None:
        pass

    def on_message(self, message: JsonDict) -> None:
        pass


def _request(
    service: AIService,
    template: ChatRequest,
    messages: List[JsonDict],
    tools: Optional[List[JsonDict]],
    hooks: Hooks,
) -> tuple[JsonDict, Optional[str]]:
    """发一次请求，返回（完整的 assistant message，finish_reason）。"""
    request = replace(template, messages=list(messages), tools=tools)
    response = service.chat(request)

    if request.stream:
        accumulator = StreamAccumulator()
        try:
            for chunk in response:
                delta = accumulator.feed(chunk)
                if delta:
                    hooks.on_text(delta)
        finally:
            # Ctrl+C 会从这里跳出去，不主动关就把 HTTP 连接晾在那儿，
            # 长会话里中断几次就会攒下一堆半开的流
            close_quietly(response)
        finished = accumulator.finish()
        return to_wire(finished.message), finished.finish_reason

    choice = (response.get("choices") or [{}])[0]
    message = to_wire(choice.get("message") or {})
    text = get_content(message)
    if text:
        hooks.on_text(text)
    return message, choice.get("finish_reason")


def run_turn(
    messages: List[JsonDict],
    template: ChatRequest,
    *,
    service: Optional[AIService] = None,
    hooks: Optional[Hooks] = None,
    max_steps: int = DEFAULT_MAX_STEPS,
    permissions=None,
) -> TurnResult:
    """跑完一整轮：模型请求 → 执行动作 → 回填 observation，直到不再请求动作。

    直接原地修改 messages（调用方持有整个对话）。出错时回滚本轮新增的所有消息，
    保证调用方看到的永远是一个可以被服务端接受的序列。
    """
    service = service or AIService()
    hooks = hooks or Hooks()
    tools = schemas() or None
    turn_mark = len(messages)

    try:
        for step in range(1, max_steps + 1):
            step_mark = len(messages)

            try:
                hooks.on_step_start(step)
                message, _finish_reason = _request(service, template, messages, tools, hooks)
                messages.append(message)
                hooks.on_message(message)

                calls = get_tool_calls(message)
                hooks.on_step_end(step)

                if not calls:
                    # 不再请求动作 = 最终答案。空正文也按终止处理，否则会空转到 max_steps。
                    text = get_content(message) or ""
                    return TurnResult(text, "answer" if text else "empty", step)

                for call in calls:
                    result = execute_tool_call(call, permissions)
                    observation = tool_message(call["id"], result.observation)
                    messages.append(observation)
                    hooks.on_message(observation)
                    hooks.on_tool_call(
                        call["function"]["name"],
                        call["function"]["arguments"],
                        result,
                    )
            except (KeyboardInterrupt, TurnInterrupted):
                # Ctrl+C（行模式）和 TUI 的协作式取消走同一条回滚路径：
                # 只删掉当前步新增的消息，已完成的步骤保留。
                del messages[step_mark:]
                raise TurnInterrupted("已中断当前步骤") from None

        return TurnResult("", "max_steps", max_steps)
    except TurnInterrupted:
        raise
    except BaseException:
        del messages[turn_mark:]
        raise