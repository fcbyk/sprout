from __future__ import annotations

from sprout.stream import StreamAccumulator


def chunk(delta, finish_reason=None):
    return {"choices": [{"delta": delta, "finish_reason": finish_reason}]}


def test_arguments_are_aggregated_by_index():
    # id 与 name 只在首片出现，arguments 分片到达，这是流式工具调用最常见的形状
    chunks = [
        chunk({"role": "assistant", "content": ""}),
        chunk({"tool_calls": [{"index": 0, "id": "call_a", "type": "function",
                               "function": {"name": "list_files", "arguments": ""}}]}),
        chunk({"tool_calls": [{"index": 0, "function": {"arguments": '{"pa'}}]}),
        chunk({"tool_calls": [{"index": 0, "function": {"arguments": 'th": "."}'}}]}),
        chunk({}, "tool_calls"),
    ]
    accumulator = StreamAccumulator()
    for item in chunks:
        accumulator.feed(item)

    finished = accumulator.finish()
    assert finished.finish_reason == "tool_calls"
    calls = finished.message["tool_calls"]
    assert len(calls) == 1
    assert calls[0]["id"] == "call_a"
    assert calls[0]["function"] == {"name": "list_files", "arguments": '{"path": "."}'}


def test_multiple_calls_keep_index_order():
    chunks = [
        chunk({"tool_calls": [{"index": 1, "id": "call_b", "type": "function",
                               "function": {"name": "read_file", "arguments": "{}"}}]}),
        chunk({"tool_calls": [{"index": 0, "id": "call_a", "type": "function",
                               "function": {"name": "list_files", "arguments": "{}"}}]}),
        chunk({}, "tool_calls"),
    ]
    accumulator = StreamAccumulator()
    for item in chunks:
        accumulator.feed(item)

    ids = [call["id"] for call in accumulator.finish().message["tool_calls"]]
    assert ids == ["call_a", "call_b"]


def test_usage_only_chunk_is_ignored():
    # 开了 include_usage 时最后一个 chunk 的 choices 是空数组，不能硬取 [0]
    accumulator = StreamAccumulator()
    assert accumulator.feed(chunk({"content": "你"})) == "你"
    assert accumulator.feed(chunk({"content": "好"})) == "好"
    assert accumulator.feed({"choices": [], "usage": {"total_tokens": 3}}) is None
    assert accumulator.feed(chunk({}, "stop")) is None

    finished = accumulator.finish()
    assert finished.message == {"role": "assistant", "content": "你好"}
    assert "tool_calls" not in finished.message


def test_empty_content_stays_null():
    accumulator = StreamAccumulator()
    accumulator.feed(chunk({"content": ""}))
    assert accumulator.finish().message["content"] is None
