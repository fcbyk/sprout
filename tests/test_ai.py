from __future__ import annotations

import types

import pytest

from sprout.ai import AIService, AIServiceError


class _Chunk:
    def __init__(self, content: str):
        self._content = content

    def model_dump(self):
        return {"choices": [{"delta": {"content": self._content}}]}


class _Stream:
    def __init__(self, count: int = 3):
        self.count = count
        self.closed = False

    def __iter__(self):
        for index in range(self.count):
            yield _Chunk(f"part{index}")

    def close(self):
        self.closed = True


class _Completions:
    def __init__(self, stream: _Stream):
        self._stream = stream

    def create(self, **kwargs):
        return self._stream


class _Client:
    def __init__(self, stream: _Stream):
        self.chat = types.SimpleNamespace(completions=_Completions(stream))


def test_stream_is_closed_after_a_full_read():
    stream = _Stream()
    chunks = list(AIService()._stream_chunks(_Client(stream), {}))

    assert len(chunks) == 3
    assert stream.closed is True


def test_stream_is_closed_when_the_consumer_gives_up():
    stream = _Stream()
    generator = AIService()._stream_chunks(_Client(stream), {})

    next(generator)
    generator.close()  # 模拟 Ctrl+C 之后上层放弃这个生成器

    assert stream.closed is True


def test_non_connection_errors_are_classified_not_type_errors():
    """openai.Timeout 是 httpx 的超时配置类，不是异常 —— 拿它做 except 会抛 TypeError，
    真正的错误信息就被这行吃掉了。"""

    class ExplodingStream:
        def __iter__(self):
            raise ValueError("boom")

        def close(self):
            pass

    with pytest.raises(AIServiceError) as info:
        list(AIService()._stream_chunks(_Client(ExplodingStream()), {}))

    assert "流式读取失败" in str(info.value)
