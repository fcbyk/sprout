from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Generator, Iterable, List, Optional, Union

from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    OpenAI,
)


JsonDict = Dict[str, Any]

# 瞬时错误重试。配置错误（400/401/422）重发一次也不会变好，所以不进这个集合。
RETRY_ATTEMPTS = 3
RETRY_BACKOFF = 0.5  # 秒，按 attempt 指数增长

# 408 超时、409 冲突、429 限流值得再试一次；5xx 是服务端自己打嗝。
RETRYABLE_STATUS = frozenset({408, 409, 429})


@dataclass(frozen=True)
class ChatRequest:
    messages: List[JsonDict]
    model: str
    api_key: str
    api_url: str
    stream: bool = False
    timeout: int = 120
    extra_body: Dict[str, Any] | None = None
    tools: List[JsonDict] | None = None
    tool_choice: str | None = None


def close_quietly(resource: Any) -> None:
    """收掉流/响应，失败也不吭声 —— 走到这里通常已经在处理另一个异常了。"""
    close = getattr(resource, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


class AIServiceError(RuntimeError):
    @classmethod
    def network_error(cls):
        return cls("网络错误")

    @classmethod
    def api_key_error(cls):
        return cls("API Key 错误")

    @classmethod
    def backend_error(cls, detail: str = ""):
        msg = "后端逻辑错误"
        if detail:
            msg += f": {detail}"
        return cls(msg)


def _base_url(url: str) -> str:
    """客户端自己会拼 /chat/completions，配置里常带着的整段路径要去掉。"""
    return url.replace("/chat/completions", "") if "/chat/completions" in url else url


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, (APITimeoutError, APIConnectionError)):
        return True
    if isinstance(exc, APIStatusError):
        return exc.status_code >= 500 or exc.status_code in RETRYABLE_STATUS
    return False


def _classify(exc: Exception, context: str) -> AIServiceError:
    """把 openai/httpx 的异常收敛成本项目自己的三种错误。"""
    if isinstance(exc, AuthenticationError):
        return AIServiceError.api_key_error()
    if isinstance(exc, (APITimeoutError, APIConnectionError)):
        return AIServiceError.network_error()
    if isinstance(exc, APIError):
        return AIServiceError.backend_error(str(exc))
    return AIServiceError.backend_error(f"{context}: {exc}")


class AIService:
    """OpenAI 兼容端点封装。

    client 按配置复用：一轮对话里每一步都要发请求，每次新建 OpenAI 客户端就等于
    每次重做一遍 TCP/TLS 握手，而且旧客户端的连接池没人关，长会话里会越攒越多。
    """

    def __init__(self) -> None:
        self._client: Optional[OpenAI] = None
        self._client_key: Optional[tuple] = None

    def _connect(self, req: ChatRequest) -> OpenAI:
        key = (req.api_key, _base_url(req.api_url), req.timeout)
        if self._client is not None and self._client_key == key:
            return self._client

        # 配置换了（--set 之后重开、或程序化切换端点）才重建，旧的要显式收掉
        close_quietly(self._client)
        self._client = OpenAI(api_key=req.api_key, base_url=key[1], timeout=req.timeout)
        self._client_key = key
        return self._client

    def close(self) -> None:
        close_quietly(self._client)
        self._client = None
        self._client_key = None

    def chat(self, req: ChatRequest) -> Union[JsonDict, Iterable[JsonDict]]:
        if not req.api_key:
            raise AIServiceError.api_key_error()

        try:
            client = self._connect(req)
        except Exception as e:
            raise _classify(e, "客户端初始化失败") from e

        params: dict = {
            "model": req.model,
            "messages": req.messages,
            "stream": req.stream,
        }
        if req.extra_body:
            params["extra_body"] = req.extra_body
        if req.tools:
            params["tools"] = req.tools
        if req.tool_choice:
            params["tool_choice"] = req.tool_choice

        if req.stream:
            return self._stream_chunks(client, params)
        return self._parse_response(client, params)

    def _with_retry(self, send: Callable[[], Any]) -> Any:
        """同步请求的重试。最后一次失败原样抛出，交给调用方分类。"""
        attempt = 1
        while True:
            try:
                return send()
            except Exception as exc:
                if not _retryable(exc) or attempt >= RETRY_ATTEMPTS:
                    raise
                time.sleep(RETRY_BACKOFF * 2 ** (attempt - 1))
                attempt += 1

    def _parse_response(self, client: OpenAI, params: dict) -> JsonDict:
        try:
            response = self._with_retry(lambda: client.chat.completions.create(**params))
            return response.model_dump()
        except Exception as e:
            raise _classify(e, "响应解析失败") from e

    def _stream_chunks(self, client: OpenAI, params: dict) -> Generator[JsonDict, None, None]:
        # 生成器是惰性求值的，异常在消费时才抛出，此刻已经离开 chat() 的 try 块。
        # 所以这里要就地分类，否则上层只能拿到一个裸的 openai 异常。
        #
        # 重试只在前一个字都没吐出去时进行：已经吐出半句再重发，屏幕上会出现重复的
        # 半句话，而且新请求未必还落在同一个上下文里。
        attempt = 1
        while True:
            stream = None
            emitted = False
            try:
                stream = client.chat.completions.create(**params)
                for chunk in stream:
                    emitted = True
                    yield chunk.model_dump()
            except Exception as exc:
                if emitted or not _retryable(exc) or attempt >= RETRY_ATTEMPTS:
                    raise _classify(exc, "流式读取失败") from exc
                time.sleep(RETRY_BACKOFF * 2 ** (attempt - 1))
                attempt += 1
            else:
                return
            finally:
                # 上层中断或主动 close() 时不会再消费这个流，连接得自己收掉
                close_quietly(stream)
