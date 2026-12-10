from __future__ import annotations

import types

import httpx2
import pytest
from openai import APITimeoutError, BadRequestError

import sprout.ai as ai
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


# --- 客户端复用 -----------------------------------------------------------


def _request(**overrides) -> ai.ChatRequest:
    fields = {
        "messages": [],
        "model": "fake",
        "api_key": "k",
        "api_url": "https://api.deepseek.com/chat/completions",
    }
    fields.update(overrides)
    return ai.ChatRequest(**fields)


def test_the_client_is_reused_across_requests():
    """一轮对话好几步，每步新建客户端就等于每步重做一遍 TCP/TLS 握手。"""
    service = AIService()

    assert service._connect(_request()) is service._connect(_request())


def test_the_client_is_rebuilt_when_the_credentials_change():
    service = AIService()
    first = service._connect(_request())

    second = service._connect(_request(api_key="另一个 key"))

    assert first is not second


def test_close_forgets_the_client():
    service = AIService()
    service._connect(_request())

    service.close()

    assert service._client is None


# --- 重试 -----------------------------------------------------------------

# openai 这一版把 http 层换成了 httpx2，构造 APITimeoutError / BadRequestError
# 需要真实的 Request 对象；伪造一个假异常类测的就不是真实异常了，所以这里直接用它。
def _timeout() -> Exception:
    return APITimeoutError(request=httpx2.Request("POST", "https://api.deepseek.com"))


def _bad_request() -> Exception:
    request = httpx2.Request("POST", "https://api.deepseek.com")
    return BadRequestError("bad", response=httpx2.Response(400, request=request), body=None)


class _Reply:
    def __init__(self, payload):
        self._payload = payload

    def model_dump(self):
        return self._payload


class _ScriptedStream:
    """吐出预设的文本片；die=True 时在片吐完之后再抛超时。"""

    def __init__(self, chunks, die: bool = False):
        self.chunks = list(chunks)
        self.die = die
        self.closed = False

    def __iter__(self):
        for text in self.chunks:
            yield _Chunk(text)
        if self.die:
            raise _timeout()

    def close(self):
        self.closed = True


class _ScriptedClient:
    """按脚本先抛错再成功，记录 create 被调用了几次。"""

    def __init__(self, failures=(), chunks=(), stream: bool = False, die: bool = False):
        self.failures = list(failures)
        self.chunks = list(chunks)
        self.stream = stream
        self.die = die
        self.calls = 0
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        if self.stream:
            return _ScriptedStream(self.chunks, die=self.die)
        return _Reply({"choices": [{"message": {"role": "assistant", "content": "ok"}}]})


@pytest.fixture
def no_backoff(monkeypatch):
    """退避只在真人等待时才有意义，测试里别真睡。"""
    monkeypatch.setattr(ai, "RETRY_BACKOFF", 0)


def test_a_transient_error_is_retried_then_succeeds(no_backoff):
    client = _ScriptedClient([_timeout()])

    out = AIService()._parse_response(client, {})

    assert client.calls == 2
    assert out["choices"][0]["message"]["content"] == "ok"


def test_a_timeout_gives_up_at_the_attempt_limit(no_backoff):
    client = _ScriptedClient([_timeout()] * 5)

    with pytest.raises(AIServiceError) as info:
        AIService()._parse_response(client, {})

    assert client.calls == ai.RETRY_ATTEMPTS
    assert "网络错误" in str(info.value)


def test_a_bad_request_is_not_retried(no_backoff):
    """400 是请求本身有问题，重发一次还是 400 —— 只会让用户多等两秒。"""
    client = _ScriptedClient([_bad_request()])

    with pytest.raises(AIServiceError):
        AIService()._parse_response(client, {})

    assert client.calls == 1


def test_a_stream_retries_before_the_first_chunk(no_backoff):
    client = _ScriptedClient([_timeout()], chunks=["你好"], stream=True)

    chunks = list(AIService()._stream_chunks(client, {}))

    assert client.calls == 2
    assert len(chunks) == 1


def test_a_stream_does_not_retry_after_partial_output(no_backoff):
    """已经吐出去的字收不回来，重发会让屏幕上出现重复的半句话。"""
    client = _ScriptedClient(chunks=["半句"], stream=True, die=True)

    with pytest.raises(AIServiceError):
        list(AIService()._stream_chunks(client, {}))

    assert client.calls == 1
