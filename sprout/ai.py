from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Generator, Iterable, List, Union

from openai import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError,
    OpenAI,
)


JsonDict = Dict[str, Any]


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


class AIService:
    def chat(self, req: ChatRequest) -> Union[JsonDict, Iterable[JsonDict]]:
        if not req.api_key:
            raise AIServiceError.api_key_error()

        try:
            base = (
                req.api_url.replace("/chat/completions", "")
                if "/chat/completions" in req.api_url
                else req.api_url
            )
            client = OpenAI(api_key=req.api_key, base_url=base, timeout=req.timeout)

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
            else:
                return self._parse_response(client, params)

        except AuthenticationError:
            raise AIServiceError.api_key_error()
        except (APITimeoutError, APIConnectionError):
            raise AIServiceError.network_error()
        except APIError as e:
            raise AIServiceError.backend_error(str(e))
        except Exception as e:
            raise AIServiceError.backend_error(str(e))

    def _parse_response(self, client: OpenAI, params: dict) -> JsonDict:
        try:
            response = client.chat.completions.create(**params)
            return response.model_dump()
        except (AuthenticationError, APITimeoutError, APIConnectionError, APIError):
            raise
        except Exception as e:
            raise AIServiceError.backend_error(f"响应解析失败: {e}")

    def _stream_chunks(self, client: OpenAI, params: dict) -> Generator[JsonDict, None, None]:
        # 生成器是惰性求值的，异常在消费时才抛出，此刻已经离开 chat() 的 try 块。
        # 所以这里要就地分类，否则上层只能拿到一个裸的 openai 异常。
        stream = None
        try:
            stream = client.chat.completions.create(**params)
            for chunk in stream:
                yield chunk.model_dump()
        except AuthenticationError:
            raise AIServiceError.api_key_error()
        except (APITimeoutError, APIConnectionError):
            raise AIServiceError.network_error()
        except APIError as e:
            raise AIServiceError.backend_error(str(e))
        except Exception as e:
            raise AIServiceError.backend_error(f"流式读取失败: {e}")
        finally:
            # 上层中断或主动 close() 时不会再消费这个流，连接得自己收掉
            close_quietly(stream)
