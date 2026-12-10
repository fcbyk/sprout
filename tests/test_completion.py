from __future__ import annotations

import json

import pytest
from prompt_toolkit.document import Document

from sprout import transcript as tr
from sprout.cli import COMMANDS, _ChatCompleter, _help_text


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


def make_session(sessions, session_id, question, started_at):
    dump(
        sessions / f"{session_id}.jsonl",
        {"type": "session", "id": session_id, "started_at": started_at, "cwd": "/tmp"},
        {"type": "message", "role": "user", "content": question},
        {"type": "message", "role": "assistant", "content": "好的"},
    )


def complete(text):
    completer = _ChatCompleter()
    completer.refresh()
    document = Document(text=text, cursor_position=len(text))
    return list(completer.get_completions(document, None))


def test_slash_lists_every_command():
    names = [completion.text for completion in complete("/")]
    assert names == [name for name, _arg, _blurb in COMMANDS]


def test_command_prefix_narrows_the_menu():
    completions = complete("/re")
    assert [c.text for c in completions] == ["resume"]
    # 替换掉已经输入的 "re"，不然会拼成 /rere
    assert completions[0].start_position == -2
    assert completions[0].display_meta_text


def test_plain_text_never_opens_the_menu():
    assert complete("你好") == []
    assert complete("列一下文件") == []


def test_unknown_command_has_no_suggestion():
    assert complete("/zzz") == []


def test_resume_without_a_space_still_completes_the_verb(sessions):
    """没打空格前只该续完命令名，不能顺手把整张会话表糊出来。"""
    make_session(sessions, "20261210-100000", "看看目录", "2026-12-10T10:00:00")

    completions = complete("/resume")

    assert [c.text for c in completions] == ["resume"]
    assert "20261210-100000" not in [c.text for c in completions]


def test_resume_lists_sessions_with_their_titles(sessions):
    make_session(sessions, "20261210-100000", "看看目录", "2026-12-10T10:00:00")
    make_session(sessions, "20261210-120000", "讲讲工具调用", "2026-12-10T12:00:00")

    completions = complete("/resume ")

    assert [c.text for c in completions] == ["20261210-120000", "20261210-100000"]
    assert completions[0].display_meta_text == "讲讲工具调用"


def test_resume_filters_by_id_fragment(sessions):
    make_session(sessions, "20261210-100000", "看看目录", "2026-12-10T10:00:00")
    make_session(sessions, "20261210-120000", "讲讲工具调用", "2026-12-10T12:00:00")

    completions = complete("/resume 1200")

    assert [c.text for c in completions] == ["20261210-120000"]
    assert completions[0].start_position == -4


def test_resume_filters_by_title(sessions):
    make_session(sessions, "20261210-100000", "看看目录", "2026-12-10T10:00:00")
    make_session(sessions, "20261210-120000", "讲讲工具调用", "2026-12-10T12:00:00")

    assert [c.text for c in complete("/resume 工具")] == ["20261210-120000"]


def test_help_is_generated_from_the_command_table():
    text = _help_text()
    for name, argument, blurb in COMMANDS:
        assert f"/{name}" in text
        if argument:
            assert argument in text
        assert blurb in text
