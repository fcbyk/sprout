from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

from sprout.agent import Hooks
from sprout.ai import ChatRequest


def tool_call(name: str, arguments: str, call_id: str = "call_1") -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def template(stream: bool = True) -> ChatRequest:
    return ChatRequest(messages=[], model="fake", api_key="k", api_url="http://fake", stream=stream)


class FakeService:
    """按脚本回放响应，用来在没有网络的情况下验证循环。

    脚本项是 {"message": <assistant message>, "finish_reason": str}。
    流式模式下把 message 拆成多个 chunk，模拟真实的 arguments 分片。
    """

    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def chat(self, req):
        self.requests.append(req)
        if not self.script:
            raise AssertionError("脚本已用完，说明循环没有按预期终止")
        item = self.script.pop(0)
        message = item["message"]
        finish_reason = item.get("finish_reason")

        if not req.stream:
            return {"choices": [{"message": message, "finish_reason": finish_reason}]}

        def generate():
            yield {
                "choices": [
                    {
                        "delta": {"role": "assistant", "content": message.get("content") or ""},
                        "finish_reason": None,
                    }
                ]
            }
            for index, call in enumerate(message.get("tool_calls") or []):
                arguments = call["function"]["arguments"]
                yield {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": index,
                                        "id": call["id"],
                                        "type": "function",
                                        "function": {"name": call["function"]["name"], "arguments": arguments[:4]},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ]
                }
                yield {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {"index": index, "function": {"arguments": arguments[4:]}}
                                ]
                            },
                            "finish_reason": None,
                        }
                    ]
                }
            yield {"choices": [{"delta": {}, "finish_reason": finish_reason}]}
            yield {"choices": [], "usage": {"total_tokens": 1}}

        return generate()


class Recorder(Hooks):
    def __init__(self):
        self.text = []
        self.tool_calls = []
        self.steps = []

    def on_text(self, delta):
        self.text.append(delta)

    def on_step_start(self, step):
        self.steps.append(step)

    def on_tool_call(self, name, arguments, result):
        self.tool_calls.append((name, arguments, result.ok, result.summary))


@pytest.fixture
def recorder():
    return Recorder()


@pytest.fixture
def tmpdir():
    """pytest 的 tmp_path 在某些沙箱环境里会因为 mkdir 语义失败，这里自己建。"""
    path = Path(tempfile.mkdtemp(prefix="sprout-test-"))
    yield path
    shutil.rmtree(path, ignore_errors=True)
