from __future__ import annotations

import pytest

from sprout.agent import Hooks, TurnInterrupted, run_turn
from sprout.ai import AIServiceError
from tests.conftest import FakeService, Recorder, template, tool_call


def answer(text, finish_reason="stop"):
    return {"message": {"role": "assistant", "content": text}, "finish_reason": finish_reason}


def wants_tool(name="list_files", arguments='{"path": "."}', call_id="call_1"):
    return {
        "message": {"role": "assistant", "content": None, "tool_calls": [tool_call(name, arguments, call_id)]},
        "finish_reason": "tool_calls",
    }


@pytest.mark.parametrize("stream", [True, False])
def test_two_step_turn_fills_valid_wire_messages(stream):
    service = FakeService([wants_tool(), answer("目录里有 11 项。")])
    recorder = Recorder()
    messages = [{"role": "user", "content": "看看目录"}]

    result = run_turn(messages, template(stream), service=service, hooks=recorder)

    assert (result.stop_reason, result.steps) == ("answer", 2)
    assert result.text == "目录里有 11 项。"
    assert [message["role"] for message in messages] == ["user", "assistant", "tool", "assistant"]
    assert messages[1]["tool_calls"][0]["id"] == "call_1"
    assert messages[2]["tool_call_id"] == "call_1"
    assert messages[2]["content"].startswith(". (")
    assert service.script == []
    assert recorder.tool_calls and recorder.tool_calls[0][0] == "list_files"
    assert recorder.steps == [1, 2]


def test_text_is_streamed_to_hooks():
    service = FakeService([answer("你好，我是 sprout。")])
    recorder = Recorder()
    run_turn([{"role": "user", "content": "hi"}], template(True), service=service, hooks=recorder)
    assert "".join(recorder.text) == "你好，我是 sprout。"


def test_tool_error_is_fed_back_and_model_can_recover():
    service = FakeService(
        [wants_tool("no_such_tool", "{}"), answer("抱歉，我换个方式。")]
    )
    recorder = Recorder()
    messages = [{"role": "user", "content": "做点什么"}]

    result = run_turn(messages, template(), service=service, hooks=recorder)

    assert result.stop_reason == "answer"
    tool_message = messages[2]
    assert tool_message["role"] == "tool"
    assert tool_message["content"].startswith("Error:")
    assert recorder.tool_calls[0][2] is False


def test_empty_response_terminates_instead_of_spinning():
    service = FakeService([answer(None)])
    result = run_turn([{"role": "user", "content": "hi"}], template(), service=service)
    assert result.stop_reason == "empty"
    assert result.steps == 1


def test_max_steps_is_enforced():
    service = FakeService([wants_tool(call_id=f"call_{i}") for i in range(3)])
    messages = [{"role": "user", "content": "loop"}]
    result = run_turn(messages, template(), service=service, max_steps=3)
    assert (result.stop_reason, result.steps) == ("max_steps", 3)
    # 每一步都留下了配对的 tool 消息，序列仍然合法
    assert [message["role"] for message in messages] == ["user"] + ["assistant", "tool"] * 3


def test_api_error_rolls_back_the_whole_turn():
    class Boom(FakeService):
        def chat(self, req):
            raise AIServiceError.network_error()

    messages = [{"role": "user", "content": "hi"}]
    with pytest.raises(AIServiceError):
        run_turn(messages, template(), service=Boom([]))
    assert messages == [{"role": "user", "content": "hi"}]


def test_interrupt_rolls_back_only_current_step():
    service = FakeService([wants_tool()])

    class InterruptOnSecondStep(Hooks):
        def on_step_start(self, step):
            if step == 2:
                raise KeyboardInterrupt

    messages = [{"role": "user", "content": "hi"}]
    with pytest.raises(TurnInterrupted):
        run_turn(messages, template(), service=service, hooks=InterruptOnSecondStep())
    # 第一步的 assistant + tool 保留，第二步什么都没留下
    assert [message["role"] for message in messages] == ["user", "assistant", "tool"]


def test_interrupt_closes_the_stream():
    """Ctrl+C 从流中间跳出时，HTTP 连接必须被关掉，不能晾在那儿。"""

    class ClosingStream:
        def __init__(self):
            self.closed = False
            self.sent = False

        def __iter__(self):
            return self

        def __next__(self):
            if not self.sent:
                self.sent = True
                return {"choices": [{"delta": {"content": "部分回答"}, "finish_reason": None}]}
            raise KeyboardInterrupt

        def close(self):
            self.closed = True

    stream = ClosingStream()

    class Service:
        def chat(self, req):
            return stream

    messages = [{"role": "user", "content": "hi"}]
    with pytest.raises(TurnInterrupted):
        run_turn(messages, template(True), service=Service())

    assert stream.closed is True
    assert messages == [{"role": "user", "content": "hi"}]


def test_cooperative_interrupt_from_hooks_also_rolls_back_the_step():
    """TUI 的取消不是信号，而是 hooks 抛 TurnInterrupted —— 回滚规则必须一致。"""
    service = FakeService([wants_tool(), answer("第二步")])

    class CancelOnSecondStep(Hooks):
        def __init__(self):
            self.messages = 0

        def on_message(self, message):
            self.messages += 1
            if self.messages == 3:  # 第二步的 assistant 落地之前喊停
                raise TurnInterrupted("已中断当前步骤")

    messages = [{"role": "user", "content": "hi"}]
    with pytest.raises(TurnInterrupted):
        run_turn(messages, template(), service=service, hooks=CancelOnSecondStep())

    assert [message["role"] for message in messages] == ["user", "assistant", "tool"]
