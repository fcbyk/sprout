from __future__ import annotations

import asyncio
import functools
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from prompt_toolkit.application import Application
from prompt_toolkit.data_structures import Point
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import (
    CompletionsMenu,
    Dimension,
    FormattedTextControl,
    HSplit,
    Layout,
    ScrollOffsets,
    VSplit,
    Window,
)
from prompt_toolkit.mouse_events import MouseEventType
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import HorizontalLine, TextArea
from rich.console import Console

from ..agent import DEFAULT_MAX_STEPS, Hooks, TurnInterrupted, run_turn
from ..ai import AIService, AIServiceError, ChatRequest
from ..commands import KEY_HINTS, ChatCompleter, help_lines
from ..permissions import PermissionManager
from ..config import (
    DEFAULT_CONFIG,
    HISTORY_PATH,
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_RICH,
    TOOL_HINT,
)
from ..session import PICKER_LIMIT, open_session, session_rows
from ..transcript import (
    AmbiguousSession,
    SessionInfo,
    SessionNotFound,
    Transcript,
    find_session,
    list_sessions,
    read_header,
)
from .view import View

# 只用 ANSI 十六色，不写死 RGB：同一套配色在浅色和深色终端里都还能读。
STYLE = Style.from_dict({
    "ui.header": "bold ansibrightcyan",
    "ui.dim": "ansibrightblack",
    "ui.gutter": "ansibrightblack",
    "ui.rule": "ansibrightblack",
    "ui.user": "bold",
    "ui.user.mark": "bold ansicyan",
    "ui.note": "ansibrightblack",
    "ui.note.mark": "ansibrightblack",
    "ui.warn": "ansiyellow",
    "ui.error": "ansired",
    "ui.ok": "ansigreen",
    "ui.live": "",
    "ui.tool.ok": "ansigreen",
    "ui.tool.err": "ansired",
    "ui.tool.name": "bold ansibrightcyan",
    "ui.sessions.current": "ansicyan",
    "ui.status": "ansibrightblack",
    "ui.status.busy": "ansicyan",
    "ui.status.wait": "ansiyellow",
    "ui.input.prompt": "bold ansicyan",
    # 补全菜单：整块用反色。写死背景色在浅色终端上会糊成一片，反色两种主题都读得清
    "completion-menu.completion": "reverse",
    "completion-menu.completion.current": "reverse ansicyan bold",
    "completion-menu.meta.completion": "reverse",
    "completion-menu.meta.completion.current": "reverse ansicyan bold",
    "scrollbar.background": "bg:ansibrightblack",
    "scrollbar.button": "bg:ansibrightblack",
})

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
BEAT = 0.14  # 状态栏动画间隔（秒）
WHEEL_STEP = 3  # 滚轮一格滚几行；一行一格手感太钝


class TurnHooks(Hooks):
    """把循环事件写进视图和会话记录。

    回调跑在工作线程里：run_turn 是阻塞的，UI 不能被它卡住。所有对界面的改动都
    只改状态再 invalidate，真正的重绘由 prompt_toolkit 在主线程完成。
    """

    def __init__(self, app: "TuiApp", transcript: Transcript):
        self.app = app
        self.transcript = transcript
        self.live = ""
        self.cancel: Optional[threading.Event] = None
        self.step = 0

    def on_step_start(self, step: int) -> None:
        self._check()
        self.step = step
        if step > 1:
            self.app.view.add_rule()
        self.app.set_activity("思考中")

    def on_text(self, delta: str) -> None:
        self._check()
        self.live += delta
        self.app.view.set_live(self.live)
        self.app.set_activity("生成中")
        self.app.invalidate()

    def on_step_end(self, step: int) -> None:
        self.flush()
        self.app.invalidate()

    def on_tool_call(self, name, arguments, result) -> None:
        self._check()
        self.app.view.add_tool(name, arguments, result.ok, result.summary)
        self.app.set_activity("执行工具")
        self.app.invalidate()

    def on_message(self, message) -> None:
        # 这里也查一次取消：工具执行前后都要能停下来，否则会留下
        # 「assistant 带 tool_calls 但没有 tool 消息」的非法序列
        self._check()
        self.transcript.message(message)

    def flush(self) -> None:
        if self.live.strip():
            self.app.view.add_assistant(self.live)
        self.abort()

    def abort(self) -> None:
        self.live = ""
        self.app.view.clear_live()

    def _check(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise TurnInterrupted("已中断当前步骤")


class _Answer:
    """权限询问的跨线程应答：工作线程等待，主线程在输入框里填答案后放行。"""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.answer = False

    def resolve(self, answer: bool) -> None:
        self.answer = answer
        self.event.set()


class TuiApp:
    def __init__(
        self,
        session_path: Optional[Path] = None,
        config: Optional[Dict] = None,
        pick: bool = False,
    ):
        self.config = {**DEFAULT_CONFIG, **(config or {})}
        self.rich_on = bool(self.config.get("rich"))
        self.max_steps = int(self.config.get("max_steps") or DEFAULT_MAX_STEPS)
        self.system_prompt = (SYSTEM_PROMPT_RICH if self.rich_on else SYSTEM_PROMPT) + TOOL_HINT
        self.template = ChatRequest(
            messages=[],
            model=self.config["model"],
            api_key=self.config["api_key"],
            api_url=self.config["api_url"],
            stream=bool(self.config.get("stream")),
            extra_body=self.config.get("extra_body"),
        )

        self.service = AIService()
        self.permissions = PermissionManager(
            self.config.get("permissions"),
            ask=self._ask_permission,
        )
        self.messages, self.transcript, replayed = open_session(self.system_prompt, session_path)
        self.view = View(width=80, rich=self.rich_on)
        self.completer = ChatCompleter(limit=PICKER_LIMIT)
        self.completer.refresh()
        self.hooks = TurnHooks(self, self.transcript)

        self.app: Optional[Application] = None
        self._busy = False
        self._cancel: Optional[threading.Event] = None
        self._pick: Optional[List[SessionInfo]] = None
        self._permission_question: Optional[tuple[str, _Answer]] = None
        self._activity = ""
        self._started_at = 0.0
        self._frame = 0
        self._follow = True  # 正文是否跟着新内容滚到底
        self._cursor_line = 0

        if pick:
            self._resume_command("")  # -r：一进来就把会话列表摆出来
        elif session_path is not None:
            self.view.load_history(replayed)  # 恢复的会话要能往上翻，不是只给个提示
            self._announce(self.transcript.path, replayed)
        else:
            self.view.add_note("输入问题开始对话 · /help 查看命令 · Ctrl+D 退出")

    # -- 对外入口 -------------------------------------------------------

    def run(self) -> None:
        self.app = self._build()
        try:
            self.app.run()
        except KeyboardInterrupt:
            # 终端在某些状态下会绕过按键直接把 SIGINT 抛上来，别让它变成 traceback
            pass
        finally:
            self.service.close()
            self._say_goodbye()

    def _say_goodbye(self) -> None:
        """退出全屏后回到普通屏幕，留一行告诉用户会话在哪、怎么接着聊。"""
        if self.transcript.path.exists():
            Console().print(
                f"[dim]会话 {self.transcript.path.stem} · 继续上次会话：sprout -c[/dim]"
            )

    def _build(self, input=None, output=None) -> Application:
        """input / output 只在无头测试里注入，正常路径交给 prompt_toolkit 选。"""
        self.header = Window(
            FormattedTextControl(self._header_text),
            height=1,
            style="class:ui.header",
        )
        self.body = Window(
            FormattedTextControl(
                self._body_text,
                show_cursor=False,
                get_cursor_position=self._body_cursor,
            ),
            wrap_lines=True,
            always_hide_cursor=True,
            # weight=1：把剩余空间全部吃掉。不然内容短的时候正文只占一行，
            # 屏幕下半截空着、输入行浮在中间
            height=Dimension(weight=1),
            # 光标偏移会额外撑出几行空白，这里要和自己的滚动计算对齐
            scroll_offsets=ScrollOffsets(top=0, bottom=0),
        )
        # 滚轮事件按格子派发给窗口，窗口的方法在渲染时才查表，所以在这里顶替掉就行
        self.body._mouse_handler = self._on_body_mouse
        self.input = TextArea(
            height=Dimension(min=1, max=8),
            # dont_extend_height：按内容长高，但不参与「剩余空间分配」。
            # 否则它会一路顶到 max=8，把正文挤掉 7 行。
            dont_extend_height=True,
            multiline=True,
            wrap_lines=True,
            history=FileHistory(str(HISTORY_PATH)),
            completer=self.completer,
            complete_while_typing=True,
            accept_handler=self._accept,
            get_line_prefix=lambda lineno, wrap_count: [
                ("class:ui.input.prompt", "› " if lineno == 0 and wrap_count == 0 else "  ")
            ],
        )
        self.footer = Window(
            FormattedTextControl(self._status_line),
            height=1,
            style="class:ui.status",
        )

        # 补全菜单直接做成输入框上方的一行，而不是浮动层：
        # 输入区贴在屏幕底部，浮动菜单要么盖住状态栏，要么盖住正文，还不如把正文顶上去
        self.menu = CompletionsMenu(max_height=6, scroll_offset=1)

        root = HSplit([
            self.header,
            HorizontalLine(),
            VSplit([self.body, Window(width=1)]),
            self.menu,
            HorizontalLine(),
            self.input,
            self.footer,
        ])

        return Application(
            layout=Layout(root, focused_element=self.input),
            key_bindings=self._key_bindings(),
            style=STYLE,
            full_screen=True,
            mouse_support=True,
            refresh_interval=None,
            input=input,
            output=output,
        )

    def _key_bindings(self) -> KeyBindings:
        kb = KeyBindings()

        @kb.add("enter")
        def _submit(event) -> None:
            if event.current_buffer.text.strip():
                event.current_buffer.validate_and_handle()
            elif self._pick is not None:
                self._resolve_pick("")

        @kb.add("escape", "enter")
        @kb.add("c-j")
        def _newline(event) -> None:
            event.current_buffer.insert_text("\n")

        @kb.add("c-c")
        @kb.add("<sigint>")
        def _interrupt(event) -> None:
            if self._busy:
                self.request_cancel()
            elif event.current_buffer.text:
                event.current_buffer.reset()
            else:
                self._quit()

        @kb.add("c-d")
        def _eof(event) -> None:
            if event.current_buffer.text:
                event.current_buffer.delete()
            else:
                self._quit()

        @kb.add("pageup")
        def _page_up(event) -> None:
            self._scroll_by(-max(1, self._rows() - 2))

        @kb.add("pagedown")
        def _page_down(event) -> None:
            self._scroll_by(max(1, self._rows() - 2))

        @kb.add("c-up")
        def _line_up(event) -> None:
            self._scroll_by(-1)

        @kb.add("c-down")
        def _line_down(event) -> None:
            self._scroll_by(1)

        @kb.add("c-home")
        def _to_top(event) -> None:
            self._jump_top()

        @kb.add("c-end")
        def _to_bottom(event) -> None:
            self._jump_bottom()

        @kb.add("c-l")
        def _redraw(event) -> None:
            event.app.invalidate()

        return kb

    # -- 顶部 / 底部固定栏 ----------------------------------------------

    def _columns(self) -> int:
        return max(30, (self.app.output.get_size().columns if self.app else 80))

    def _rows(self) -> int:
        return max(8, (self.app.output.get_size().rows if self.app else 24))

    def _header_text(self):
        width = self._columns()
        left = [
            ("class:ui.header", " 🌱 sprout"),
            ("class:ui.dim", f"  {self.config['model']}"),
            ("class:ui.dim", f"  ·  {self.transcript.path.stem}"),
            ("class:ui.dim", f"  ·  {max(0, len(self.messages) - 1)} 条消息"),
        ]
        right = f"{self._cwd_label()}  "
        left_width = sum(get_cwidth(text) for _style, text in left)
        gap = width - left_width - get_cwidth(right)
        if gap > 1:
            left.append(("", " " * gap))
            left.append(("class:ui.dim", right))
        return left

    @staticmethod
    def _cwd_label() -> str:
        """工具是按当前目录跑的，顶部得说清楚是哪个目录。"""
        cwd = str(Path.cwd())
        home = str(Path.home())
        return f"~{cwd[len(home):]}" if cwd.startswith(home) else cwd

    def _status_line(self):
        width = self._columns()
        if self._permission_question is not None:
            left = (
                "class:ui.status.wait",
                f" ⚠ 需要授权：{self._permission_question[0]}  允许？[y/N]",
            )
        elif self._pick is not None:
            left = ("class:ui.status.wait", " 选择会话：输入编号后回车（回车取消）")
        elif self._busy:
            frame = SPINNER[self._frame % len(SPINNER)]
            elapsed = max(0.0, time.monotonic() - self._started_at)
            step = self.hooks.step
            paused = " · ↑ 已向上翻阅" if not self._follow else ""
            left = (
                "class:ui.status.busy",
                f" {frame} {self._activity or '处理中'} {elapsed:.1f}s"
                f" · 步 {step}/{self.max_steps}{paused}",
            )
        elif not self._follow:
            left = ("class:ui.status.wait", " ↑ 已向上翻阅 · Ctrl+End 回到底部")
        else:
            left = ("class:ui.status", " 就绪")

        hint = KEY_HINTS if width - get_cwidth(left[1]) > get_cwidth(KEY_HINTS) + 4 else ""
        gap = width - get_cwidth(left[1]) - get_cwidth(hint) - 1
        out = [left]
        if hint:
            out.append(("", " " * max(1, gap)))
            out.append(("class:ui.status", hint + " "))
        return out

    # -- 正文 -----------------------------------------------------------

    def _body_text(self):
        width = self._columns() - 1  # 右侧留一列空白，贴着边框太挤
        if width != self.view.width:
            self.view.width = width
        fragments, lines = self.view.snapshot()
        # 光标行号必须和这一帧的排版同源：流式输出时工作线程随时会往里加内容，
        # 等到 get_cursor_position 再问一次就是另一个数值了，越界即崩。
        self._cursor_line = max(0, lines - 1)
        return fragments

    def _body_cursor(self) -> Point:
        """正文窗口的「光标」不显示，只用来指挥滚动。

        跟随模式下把光标放在最后一行：prompt_toolkit 为了让光标可见，会自己算出
        真实的（折行后的）底部位置。手写 offset 既算不准折行，也会被它再把值夹回去。
        """
        if self._follow:
            return Point(x=0, y=self._cursor_line)
        return Point(x=0, y=self.body.vertical_scroll)

    def _max_scroll(self) -> int:
        info = self.body.render_info
        visible = info.window_height if info is not None else 1
        return max(0, self.view.content_height - visible)

    def _scroll_by(self, delta: int) -> None:
        bottom = self._max_scroll()
        before = self.body.vertical_scroll
        target = max(0, min(before + delta, bottom))
        self.body.vertical_scroll = target
        # 往上翻就退出跟随；翻回底部再恢复，新内容才不会把视图顶走
        self._follow = delta > 0 and target >= bottom
        if self.app is not None:
            self.app.invalidate()

    def _on_body_mouse(self, event):
        """接管正文区的滚轮。

        默认实现一次只滚一行，而且滚完马上被「跟随底部」的位置夹回去 —— 用户看到的
        就是滚轮完全没反应。这里自己滚、并顺手退出跟随模式。
        """
        if event.event_type == MouseEventType.SCROLL_UP:
            self._scroll_by(-WHEEL_STEP)
        elif event.event_type == MouseEventType.SCROLL_DOWN:
            self._scroll_by(WHEEL_STEP)
        else:
            return NotImplemented

    def _jump_bottom(self) -> None:
        """回到底部并恢复跟随（新内容继续跟着走）。"""
        self._follow = True
        if self.app is not None:
            self.app.invalidate()

    def _jump_top(self) -> None:
        self._follow = False
        self.body.vertical_scroll = 0
        if self.app is not None:
            self.app.invalidate()

    def invalidate(self) -> None:
        """线程安全的重绘请求：工作线程每来一段流式文本都会调它。"""
        if self.app is not None:
            self.app.invalidate()

    def set_activity(self, text: str) -> None:
        self._activity = text

    def _ask_permission(self, description: str) -> bool:
        """权限询问：在工作线程里被调用，阻塞等待主线程在输入框里回答 y/N。"""
        holder = _Answer()
        self._permission_question = (description, holder)
        self.set_activity("等待授权")
        self.invalidate()
        holder.event.wait()
        return holder.answer

    # -- 输入 -----------------------------------------------------------

    def _accept(self, buffer) -> bool:
        text = buffer.text.strip()
        if self._permission_question is not None:
            _description, holder = self._permission_question
            self._permission_question = None
            holder.resolve(text.lower() in ("y", "yes"))
            return False
        if self._pick is not None:
            self._resolve_pick(text)
            return False
        if not text:
            return False
        if self._busy:
            self.view.add_note("这一步还没结束，Ctrl+C 可以中断", "warn")
            self.invalidate()
            return False
        if text.startswith("/") or text.lower() in ("exit", "quit"):
            self._command(text)
            return False
        self._send(text)
        return False

    def _send(self, text: str) -> None:
        self.view.add_user(text)
        self._follow = True  # 自己发的消息一定要看得见
        self.messages.append({"role": "user", "content": text})
        self.hooks.on_message(self.messages[-1])

        self._busy = True
        self._cancel = threading.Event()
        self.hooks.cancel = self._cancel
        self.hooks.step = 0
        self._started_at = time.monotonic()
        self._activity = "思考中"
        self._frame = 0

        assert self.app is not None
        self._beat()
        self.app.create_background_task(self._run_turn())
        self.invalidate()

    def request_cancel(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
        # 正卡在权限询问上时，Ctrl+C 等价于拒绝：让工作线程继续往下走而不是挂死
        if self._permission_question is not None:
            _description, holder = self._permission_question
            self._permission_question = None
            holder.resolve(False)
        self._activity = "中断中"
        self.invalidate()

    def _beat(self) -> None:
        if not self._busy or self.app is None:
            return
        self._frame += 1
        self.app.invalidate()
        loop = self.app.loop
        if loop and not loop.is_closed():
            loop.call_later(BEAT, self._beat)

    async def _run_turn(self) -> None:
        call = functools.partial(
            run_turn,
            self.messages,
            self.template,
            service=self.service,
            hooks=self.hooks,
            max_steps=self.max_steps,
            permissions=self.permissions,
        )
        try:
            result = await asyncio.to_thread(call)
        except TurnInterrupted:
            self.hooks.abort()
            self.view.add_note("已中断当前步骤，已完成的部分保留在会话里", "warn")
        except AIServiceError as exc:
            self.hooks.abort()
            self.view.add_note(f"Error: {exc}", "error")
            self._drop_last_user_message()
        except Exception as exc:  # 不该发生，但界面上留一行总比黑屏强
            self.hooks.abort()
            self.view.add_note(f"Unknown error: {type(exc).__name__}: {exc}", "error")
            self._drop_last_user_message()
        else:
            self.hooks.flush()
            if result.stop_reason == "max_steps":
                self.view.add_note(
                    f"已达最大步数 {self.max_steps}，本轮停止（用 --set 可以调大）", "warn"
                )
            elif result.stop_reason == "empty":
                self.view.add_note("模型没有返回任何内容", "warn")
        finally:
            self._busy = False
            self._cancel = None
            self.hooks.cancel = None
            self._permission_question = None
            self._activity = ""
            self.completer.refresh()
            if self.app is not None:
                self.app.layout.focus(self.input)
                self.invalidate()

    def _drop_last_user_message(self) -> None:
        """出错时 run_turn 已回滚本轮消息，这里再把刚追加的提问去掉。"""
        if len(self.messages) > 1 and self.messages[-1].get("role") == "user":
            self.messages.pop()

    # -- 命令 -----------------------------------------------------------

    def _command(self, line: str) -> None:
        command, _, argument = line.partition(" ")
        command = command.lower()
        argument = argument.strip()

        if command in ("/exit", "/quit", "/q", "exit", "quit"):
            self._quit()
        elif command == "/help":
            self.view.add_help(help_lines())
        elif command in ("/sessions", "/ls"):
            self._list_sessions()
        elif command == "/new":
            self._new_session()
        elif command == "/resume":
            self._resume_command(argument)
        elif command == "/clear":
            self.view.clear()
        else:
            self.view.add_note(f"未知命令 {command}，输入 /help 查看", "warn")
        # 命令的输出是追加在最后的，翻到上面时也要能看见它
        self._follow = True
        self.invalidate()

    def _list_sessions(self) -> None:
        sessions = list_sessions(limit=PICKER_LIMIT)
        if not sessions:
            self.view.add_note("还没有可恢复的会话")
            return
        self.view.add_note("最近的会话")
        self.view.add_sessions(session_rows(sessions, self.transcript.path))

    def _resume_command(self, argument: str) -> None:
        if not argument:
            sessions = list_sessions(limit=PICKER_LIMIT)
            if not sessions:
                self.view.add_note("还没有可恢复的会话")
                return
            self.view.add_note("最近的会话")
            self.view.add_sessions(session_rows(sessions, self.transcript.path))
            self._pick = sessions
            return

        try:
            target = find_session(argument)
        except SessionNotFound:
            self.view.add_note(f"找不到会话 {argument}", "error")
            return
        except AmbiguousSession as exc:
            self.view.add_note(f"{argument} 匹配到多个会话，请写得更长一点：", "error")
            for path in exc.matches:
                self.view.add_note(f"  {path.stem}")
            return
        self._resume(target)

    def _resolve_pick(self, text: str) -> None:
        sessions = self._pick or []
        self._pick = None
        text = text.strip()
        if not text:
            self.view.add_note("已取消")
            self.invalidate()
            return
        if not text.isdigit() or not 1 <= int(text) <= len(sessions):
            self.view.add_note("无效编号", "warn")
            self.invalidate()
            return
        self._resume(sessions[int(text) - 1].path)

    def _new_session(self) -> None:
        self.messages, self.transcript, _ = open_session(self.system_prompt)
        self.hooks = TurnHooks(self, self.transcript)
        self.view.clear()
        self._follow = True
        self.view.add_note(f"新会话已开始（{self.transcript.path.stem}）", "ok")
        self.completer.refresh()

    def _resume(self, path: Path) -> None:
        self.messages, self.transcript, replayed = open_session(self.system_prompt, path)
        self.hooks = TurnHooks(self, self.transcript)
        self.view.clear()
        self._follow = True
        if replayed:
            self.view.load_history(replayed)
        self._announce(path, replayed)
        self.completer.refresh()

    def _announce(self, path: Path, replayed: List[dict]) -> None:
        self.view.add_note(f"已恢复 {path.stem}（{len(replayed)} 条消息）", "ok")
        recorded = read_header(path).get("cwd")
        if recorded and recorded != str(Path.cwd()):
            self.view.add_note(
                f"这个会话记录于 {recorded}，当前目录是 {Path.cwd()}；工具按当前目录执行",
                "warn",
            )

    def _quit(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
        if self.app is not None:
            self.app.exit()


def run_tui(
    session_path: Optional[Path] = None,
    config: Optional[Dict] = None,
    pick: bool = False,
) -> None:
    """启动全屏界面。调用方负责确认 stdout 是终端。"""
    TuiApp(session_path, config, pick).run()