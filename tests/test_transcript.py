from __future__ import annotations

import json

import pytest

from sprout import transcript as tr
from sprout.cli import _open_session

HEADER = {"type": "session"}


@pytest.fixture
def sessions(tmpdir, monkeypatch):
    path = tmpdir / "sessions"
    path.mkdir()
    monkeypatch.setattr(tr, "SESSIONS_DIR", path)
    return path


def dump(path, *records):
    path.write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
        encoding="utf-8",
    )


def header(session_id, started_at="2026-12-10T10:00:00", cwd="/tmp"):
    return {"type": "session", "id": session_id, "started_at": started_at, "cwd": cwd}


def user(text):
    return {"type": "message", "role": "user", "content": text}


def assistant(text):
    return {"type": "message", "role": "assistant", "content": text}


def wants(call_id):
    return {
        "type": "message",
        "role": "assistant",
        "tool_calls": [{"id": call_id, "type": "function", "function": {"name": "list_files", "arguments": "{}"}}],
    }


def tool(call_id, text=". (11 项)"):
    return {"type": "message", "role": "tool", "tool_call_id": call_id, "content": text}


# --- 懒创建 ---------------------------------------------------------------


def test_empty_session_leaves_no_file(sessions):
    log = tr.Transcript()
    assert not log.path.exists()


def test_first_message_writes_header_with_metadata(sessions):
    log = tr.Transcript()
    log.message({"role": "user", "content": "hi"})

    lines = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    assert lines[0]["type"] == "session"
    assert lines[0]["id"] == log.path.stem
    assert lines[0]["cwd"]
    assert lines[1] == {"type": "message", "role": "user", "content": "hi"}


def test_reopening_a_session_does_not_duplicate_the_header(sessions):
    log = tr.Transcript()
    log.message({"role": "user", "content": "hi"})

    resumed = tr.Transcript(log.path)
    resumed.message({"role": "user", "content": "再问一句"})

    headers = [line for line in log.path.read_text(encoding="utf-8").splitlines() if HEADER["type"] in line]
    assert len(headers) == 1


def test_same_second_sessions_get_distinct_paths(sessions):
    first = tr.Transcript()
    first.message({"role": "user", "content": "a"})
    second = tr.Transcript()
    assert second.path != first.path


# --- sanitize -------------------------------------------------------------


def test_sanitize_drops_the_broken_cluster_at_the_tail():
    """打断时内存回滚了，文件里却留着只有 tool_calls 的 assistant。"""
    messages = [
        {"role": "user", "content": "看看目录"},
        {"role": "assistant", "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a", "content": "ok"},
    ]
    assert tr.sanitize(messages) == [{"role": "user", "content": "看看目录"}]


def test_sanitize_drops_orphan_tool_messages():
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "tool", "tool_call_id": "ghost", "content": "?"},
        {"role": "assistant", "content": "你好"},
    ]
    assert [m["role"] for m in tr.sanitize(messages)] == ["user", "assistant"]


def test_sanitize_keeps_complete_clusters_in_call_order():
    messages = [
        {"role": "user", "content": "看看"},
        {"role": "assistant", "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "b", "content": "B"},
        {"role": "tool", "tool_call_id": "a", "content": "A"},
        {"role": "assistant", "content": "好"},
    ]
    out = tr.sanitize(messages)
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "tool", "assistant"]
    assert [out[2]["tool_call_id"], out[3]["tool_call_id"]] == ["a", "b"]


def test_sanitize_keeps_everything_when_nothing_is_broken():
    messages = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a"},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "a2"},
    ]
    assert tr.sanitize(messages) == messages


# --- 回放 -----------------------------------------------------------------


def test_load_messages_replays_a_clean_session(sessions):
    path = sessions / "20261210-100000.jsonl"
    dump(path, header("20261210-100000"), user("看看目录"), wants("a"), tool("a"), assistant("11 项。"))

    replayed = tr.load_messages(path)
    assert [m["role"] for m in replayed] == ["user", "assistant", "tool", "assistant"]
    assert replayed[1]["tool_calls"][0]["id"] == "a"
    assert replayed[2]["tool_call_id"] == "a"


def test_load_messages_survives_a_truncated_line(sessions):
    path = sessions / "20261210-100000.jsonl"
    path.write_text(
        json.dumps(header("20261210-100000"), ensure_ascii=False) + "\n"
        + json.dumps(user("hi"), ensure_ascii=False) + "\n"
        + '{"type": "message", "role": "assist\n',
        encoding="utf-8",
    )
    assert tr.load_messages(path) == [{"role": "user", "content": "hi"}]


def test_load_messages_survives_a_torn_multibyte_tail(sessions):
    """断电时最后一行可能停在半个汉字上 —— 严格按 utf-8 解码会直接抛
    UnicodeDecodeError（它不是 OSError，原来的 except 接不住）。"""
    path = sessions / "20261210-100000.jsonl"
    good = (
        json.dumps(header("20261210-100000"), ensure_ascii=False) + "\n"
        + json.dumps(user("你好"), ensure_ascii=False) + "\n"
        + json.dumps(assistant("在的"), ensure_ascii=False) + "\n"
    ).encode("utf-8")
    torn = '{"type":"message","role":"assistant","content":"收'.encode("utf-8")
    path.write_bytes(good + torn[:-2])  # 砍掉最后两字节，留下一个不完整的三字节字符

    assert [m["role"] for m in tr.load_messages(path)] == ["user", "assistant"]


# --- 索引 -----------------------------------------------------------------


def test_list_sessions_skips_sessions_without_an_answer(sessions):
    dump(sessions / "20261210-100000.jsonl", header("20261210-100000"), user("报错的一轮"))
    dump(
        sessions / "20261210-101500.jsonl",
        header("20261210-101500", "2026-12-10T10:15:00"),
        user("sprout 包里有什么"),
        assistant("一堆 py"),
    )

    infos = tr.list_sessions()
    assert [info.id for info in infos] == ["20261210-101500"]
    assert infos[0].turns == 1
    assert infos[0].title == "sprout 包里有什么"
    assert infos[0].when == "12-10 10:15"


def test_latest_session_prefers_the_newest(sessions):
    dump(sessions / "20261210-100000.jsonl", header("20261210-100000", "2026-12-10T10:00:00"), user("旧"), assistant("a"))
    dump(sessions / "20261210-120000.jsonl", header("20261210-120000", "2026-12-10T12:00:00"), user("新"), assistant("a"))

    assert tr.latest_session().id == "20261210-120000"


def test_describe_counts_tool_messages_and_keeps_the_first_user_title(sessions):
    """单遍扫描要跟原来的三趟筛选数出一样的东西：tool 消息也算一条消息。"""
    path = sessions / "20261210-100000.jsonl"
    dump(
        path,
        header("20261210-100000"),
        user("第一句"),
        wants("a"),
        tool("a"),
        assistant("好了"),
        user("第二句"),
        assistant("好"),
    )

    info = tr.describe(path)
    assert info.turns == 2
    assert info.messages == 6
    assert info.title == "第一句"


def test_find_session_accepts_a_suffix(sessions):
    dump(sessions / "20261210-144147.jsonl", header("20261210-144147"), user("hi"), assistant("a"))

    assert tr.find_session("144147").name == "20261210-144147.jsonl"


def test_find_session_reports_missing_and_ambiguous(sessions):
    dump(sessions / "20261210-144147.jsonl", header("20261210-144147"), user("hi"), assistant("a"))
    dump(sessions / "20261210-150000.jsonl", header("20261210-150000"), user("hi"), assistant("a"))

    with pytest.raises(tr.SessionNotFound):
        tr.find_session("nope")
    with pytest.raises(tr.AmbiguousSession):
        tr.find_session("1")


def test_find_session_accepts_a_full_id(sessions):
    path = sessions / "20261210-144147.jsonl"
    dump(path, header("20261210-144147"), user("hi"), assistant("a"))
    assert tr.find_session("20261210-144147") == path


# --- 装配 -----------------------------------------------------------------


def test_open_session_rebuilds_the_system_prompt(sessions):
    path = sessions / "20261210-100000.jsonl"
    dump(path, header("20261210-100000"), user("hi"), assistant("a"))

    messages, log, replayed = _open_session("新的 system", path)

    assert messages[0] == {"role": "system", "content": "新的 system"}
    assert [m["role"] for m in messages[1:]] == ["user", "assistant"]
    assert log.path == path
    assert len(replayed) == 2
