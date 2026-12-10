from __future__ import annotations

import json
import re
import threading
import time

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth

import sprout.transcript as tr
import sprout.tui.app as appmod
from sprout.render import render_markdown_lines
from sprout.textutil import clip, pad, wrap
from sprout.tui.view import View
from tests.conftest import FakeService, tool_call


# -- 文本与排版 ---------------------------------------------------------


def test_wrap_counts_columns_not_characters():
    # 20 个汉字在终端里占 40 列，按字符折行会把这一行原样留下
    lines = wrap("一" * 20, 10)
    assert len(lines) == 4
    assert all(len(line) == 5 for line in lines)


def test_wrap_breaks_on_spaces_when_close_enough():
    lines = wrap("alpha beta gamma delta", 12)
    assert lines[0].startswith("alpha")
    assert all(len(line) <= 12 for line in lines)


def test_pad_and_clip_respect_display_width():
    assert pad("中文", 6) == "中文  "
    assert clip("a b   c", 20) == "a b c"
    assert clip("abcdefgh", 5).endswith("…")


def test_markdown_lines_carry_ansi_and_fit_width():
    lines = render_markdown_lines("## 标题\n正文 **粗**\n```python\nprint(1)\n```", 40)
    joined = "\n".join(lines)
    assert "\x1b[" in joined                     # 有颜色
    assert "print" in joined
    # 宽度要按显示列算：ANSI 转义序列本身不占位
    plain = re.sub(r"\x1b\[[0-9;]*m", "", joined)
    assert all(get_cwidth(line) <= 40 for line in plain.splitlines())


def test_empty_markdown_renders_nothing():
    assert render_markdown_lines("   \n", 40) == []


def test_view_puts_user_text_behind_a_marker():
    view = View(width=40)
    view.add_user("看看目录")
    assert view.text().startswith("› 看看目录")


def test_view_renders_live_tail_with_a_cursor():
    view = View(width=40)
    view.set_live("还没写完")
    assert "还没写完▍" in view.text()

    view.clear_live()
    assert "还没写完" not in view.text()


def test_view_tool_block_shows_name_and_summary():
    view = View(width=60)
    view.add_tool("read_file", 'path="a.py"', True, "共 20 行")
    text = view.text()
    assert "read_file(path=" in text and "共 20 行" in text


def test_view_relayouts_after_width_change():
    view = View(width=60)
    view.add_assistant("这是一段比较长的中文内容，用来验证宽度变化后会不会重新折行。")
    wide = view.text()
    view.width = 30
    assert view.text() != wide


def test_view_loads_history_with_tool_calls():
    view = View(width=60)
    view.load_history([
        {"role": "user", "content": "看看目录"},
        {"role": "assistant", "content": None,
         "tool_calls": [tool_call("list_files", '{"path": "."}')]},
        {"role": "tool", "content": ". (3 项)"},
        {"role": "assistant", "content": "有 3 个文件。"},
    ])
    text = view.text()
    assert "看看目录" in text
    assert "list_files" in text and ". (3 项)" in text
    assert "有 3 个文件。" in text


def test_view_renders_raw_text_when_rich_is_off():
    view = View(width=40, rich=False)
    view.add_assistant("**不加粗** 因为我关掉了 rich")
    text = view.text()
    assert "**不加粗**" in text       # 不做 Markdown 处理，原样显示
    assert "\x1b[" not in text


# -- 全屏应用 -----------------------------------------------------------


@pytest.fixture
def home(tmpdir, monkeypatch):
    """会话和历史都写到临时目录，别碰用户真实的 ~/.byk/sprout。"""
    sessions = tmpdir / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(tr, "SESSIONS_DIR", sessions)
    monkeypatch.setattr(appmod, "HISTORY_PATH", tmpdir / "history")
    return tmpdir


def make_app(monkeypatch, script, **config):
    service = FakeService(list(script))
    monkeypatch.setattr(appmod, "AIService", lambda: service)
    settings = {"api_key": "k", "model": "fake", "rich": True, "stream": True}
    settings.update(config)
    return appmod.TuiApp(config=settings)


def drive(app, steps):
    """在后台线程跑界面，按 (按键, 之后等待秒数) 依次喂输入。"""
    with create_pipe_input() as pipe:
        application = app._build(input=pipe, output=DummyOutput())
        app.app = application
        thread = threading.Thread(target=application.run,
                                 kwargs={"handle_sigint": False}, daemon=True)
        thread.start()
        try:
            for keys, wait in steps:
                time.sleep(wait)
                pipe.send_text(keys)
            time.sleep(0.4)
        finally:
            try:
                application.exit()
            except Exception:
                pass
            thread.join(timeout=5)
    return app


def answer(text):
    return {"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}


def test_turn_runs_inside_the_tui(home, monkeypatch):
    app = make_app(monkeypatch, [answer("你好，我是 sprout。")])
    drive(app, [("你好\r", 0.5)])

    assert not app._busy
    assert [m["role"] for m in app.messages] == ["system", "user", "assistant"]
    assert "你好，我是 sprout。" in app.view.text()
    # 输入框要清空，否则同一句话会被再发一次
    assert app.input.text == ""
    # 会话落盘，退出后还能接上
    assert app.transcript.path.exists()


def test_tool_step_shows_up_in_the_transcript(home, monkeypatch):
    script = [
        {"message": {"role": "assistant", "content": None,
                     "tool_calls": [tool_call("list_files", '{"path": "."}')]},
         "finish_reason": "tool_calls"},
        answer("目录里有 3 项。"),
    ]
    app = make_app(monkeypatch, script)
    drive(app, [("看看目录\r", 0.6)])

    text = app.view.text()
    assert "list_files" in text
    assert "目录里有 3 项。" in text
    assert [m["role"] for m in app.messages] == ["system", "user", "assistant", "tool", "assistant"]


def test_help_command_is_rendered_in_the_body(home, monkeypatch):
    app = make_app(monkeypatch, [])
    drive(app, [("/help\r", 0.4)])
    text = app.view.text()
    assert "/resume" in text and "Ctrl+D" in text


def test_ctrl_c_interrupts_the_running_turn(home, monkeypatch):
    class Slow:
        def chat(self, req):
            def generate():
                for char in "很长的一段回答" * 4:
                    time.sleep(0.15)
                    yield {"choices": [{"delta": {"content": char}, "finish_reason": None}]}
                yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}
            return generate()

    monkeypatch.setattr(appmod, "AIService", lambda: Slow())
    app = appmod.TuiApp(config={"api_key": "k", "model": "fake", "rich": True, "stream": True})
    drive(app, [("讲个长故事\r", 0.6), ("\x03", 0.6)])

    assert not app._busy
    assert any("中断" in block.text for block in app.view.blocks)
    assert app.view.live == ""
    assert [m["role"] for m in app.messages] == ["system", "user"]


def test_resumed_session_shows_its_history(home, monkeypatch):
    session_id = "20261210-161500"
    path = tr.SESSIONS_DIR / f"{session_id}.jsonl"
    path.write_text("\n".join(json.dumps(record, ensure_ascii=False) for record in [
        {"type": "session", "id": session_id, "started_at": "2026-12-10T16:15:00", "cwd": "/tmp"},
        {"type": "message", "role": "user", "content": "以前问过的问题"},
        {"type": "message", "role": "assistant", "content": "以前的回答"},
    ]) + "\n", encoding="utf-8")

    monkeypatch.setattr(appmod, "AIService", lambda: FakeService([]))
    app = appmod.TuiApp(path, config={"api_key": "k", "model": "fake"})
    drive(app, [("", 0.3)])

    text = app.view.text()
    assert "以前问过的问题" in text
    assert "以前的回答" in text
    assert "已恢复" in text


def test_pick_mode_starts_by_listing_sessions(home, monkeypatch):
    path = tr.SESSIONS_DIR / "20261210-100000.jsonl"
    path.write_text(json.dumps({"type": "session", "id": "20261210-100000",
                                "started_at": "2026-12-10T10:00:00", "cwd": "/tmp"}) + "\n"
                    + json.dumps({"type": "message", "role": "user", "content": "旧问题"},
                                 ensure_ascii=False) + "\n"
                    + json.dumps({"type": "message", "role": "assistant", "content": "旧回答"},
                                 ensure_ascii=False) + "\n", encoding="utf-8")

    monkeypatch.setattr(appmod, "AIService", lambda: FakeService([]))
    app = appmod.TuiApp(pick=True, config={"api_key": "k", "model": "fake"})
    assert app._pick is not None and len(app._pick) == 1
    assert "旧问题" in app.view.text()

    # 输入编号就能切过去；回车（空输入）取消
    app._resolve_pick("1")
    assert app.transcript.path == path


# -- 长输出的滚动 -------------------------------------------------------

# 一段确定会超出一屏的回答：20 个段落，每段在 80 列里折成两行
LONG_ANSWER = "\n\n".join(f"第 {i} 段 " + "内容" * 40 for i in range(20))
WHEEL_UP = "\x1b[<64;10;6M"    # SGR 鼠标：滚轮上
WHEEL_DOWN = "\x1b[<65;10;6M"
PAGE_UP = "\x1b[5~"
PAGE_DOWN = "\x1b[6~"


def test_mouse_wheel_scrolls_up_and_stops_following(home, monkeypatch):
    app = make_app(monkeypatch, [answer(LONG_ANSWER)])
    drive(app, [("讲个长故事\r", 0.8)])
    assert app._follow is True
    bottom = app._max_scroll()
    assert bottom > 0, "内容必须超出一屏，否则这条测试没有意义"

    drive_steps = [(WHEEL_UP, 0.15), (WHEEL_UP, 0.15)]
    with create_pipe_input() as pipe:
        application = app._build(input=pipe, output=DummyOutput())
        app.app = application
        thread = threading.Thread(target=application.run,
                                 kwargs={"handle_sigint": False}, daemon=True)
        thread.start()
        try:
            time.sleep(0.3)
            for keys, wait in drive_steps:
                pipe.send_text(keys)
                time.sleep(wait)
            time.sleep(0.3)
            assert app._follow is False
            assert app.body.vertical_scroll <= bottom - 3
            assert "已向上翻阅" in "".join(text for _s, text in app._status_line())
        finally:
            try:
                application.exit()
            except Exception:
                pass
            thread.join(timeout=5)


def test_wheel_back_down_restores_following(home, monkeypatch):
    app = make_app(monkeypatch, [answer(LONG_ANSWER)])
    steps = [("讲个长故事\r", 0.8)]
    steps += [(WHEEL_UP, 0.1)] * 4
    steps += [(WHEEL_DOWN, 0.1)] * 40
    drive(app, steps)
    assert app._follow is True


def test_page_keys_scroll(home, monkeypatch):
    app = make_app(monkeypatch, [answer(LONG_ANSWER)])
    drive(app, [("讲个长故事\r", 0.8), (PAGE_UP, 0.3)])
    assert app._follow is False
    assert app.body.vertical_scroll < app._max_scroll()

    drive(app, [("讲个长故事\r", 0.8), (PAGE_UP, 0.3), (PAGE_DOWN, 0.1), (PAGE_DOWN, 0.3)])
    assert app._follow is True


def test_line_count_matches_prompt_toolkit_split_lines():
    """行数差一行，光标就会落到 prompt_toolkit 不认识的索引上（直接 IndexError）。"""
    from prompt_toolkit.formatted_text.utils import split_lines

    view = View(width=40)
    view.add_user("你好")
    view.add_assistant("## 标题\n正文 **粗**\n\n- 一\n- 二")
    view.add_tool("read_file", 'path="a"', True, "共 3 行")
    view.add_note("一条提示")
    view.set_live("正在输出")

    assert view.line_count == len(list(split_lines(view.fragments())))
    for width in (30, 60, 100):
        view.width = width
        assert view.line_count == len(list(split_lines(view.fragments()))), width
