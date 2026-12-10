from __future__ import annotations

from typing import List

from prompt_toolkit.completion import Completer, Completion
from rich.markup import escape

from .transcript import SessionInfo, list_sessions

PICKER_LIMIT = 10

# 命令的唯一来源：补全菜单、/help 和 TUI 的帮助页都从这里生成，
# 少一处手写就少一处漂移。
COMMANDS = (
    ("resume", "[id]", "列出历史会话并切换，带 id 就直接切"),
    ("sessions", "", "查看最近的会话"),
    ("new", "", "开一个新会话"),
    ("help", "", "显示这段帮助"),
    ("exit", "", "退出（也可以直接输 exit）"),
)

KEY_HINTS = "Enter 发送 · Alt+Enter 换行 · 滚轮/PgUp 翻阅 · Ctrl+C 中断 · Ctrl+D 退出"


class ChatCompleter(Completer):
    """行首补 / 命令；`/resume ` 之后补会话 id，标题放右边当提示。

    会话列表缓存在实例里：complete_while_typing 会在每次按键时回调这里，
    不能每次都去读一遍 sessions 目录。切换会话后手动 refresh。
    """

    def __init__(self, limit: int = PICKER_LIMIT) -> None:
        self.limit = limit
        self._sessions: List[SessionInfo] = []

    def refresh(self) -> None:
        self._sessions = list_sessions(limit=self.limit)

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/"):
            return  # 普通对话不弹菜单

        body = text[1:]
        if " " not in body:
            for name, _argument, blurb in COMMANDS:
                if name.startswith(body.lower()):
                    yield Completion(name, start_position=-len(body), display_meta=blurb)
            return

        command, _, argument = body.partition(" ")
        if command.lower() != "resume":
            return

        key = argument.lower()
        for info in self._sessions:
            if key and key not in info.id.lower() and key not in info.title.lower():
                continue
            yield Completion(info.id, start_position=-len(argument), display_meta=info.title)


def help_lines() -> List[str]:
    """TUI 的帮助页：等宽纯文本，宽字符按列对齐交给调用方补空格。"""
    lines = ["命令"]
    for name, argument, blurb in COMMANDS:
        label = f"/{name}" + (f" {argument}" if argument else "")
        lines.append(f"  {label:<16}{blurb}")
    lines.append("按键")
    lines.append(f"  {KEY_HINTS}")
    lines.append("  翻阅正文：滚轮、Ctrl+Up / Ctrl+Down 逐行，PageUp / PageDown 整页")
    lines.append("  翻到底部会自动恢复跟随；Ctrl+End 直接回到底部，Ctrl+Home 跳到开头")
    return lines


def help_text() -> str:
    """终端行模式用的 rich 版本。"""
    lines = ["[bold cyan]命令[/bold cyan]"]
    for name, argument, blurb in COMMANDS:
        label = f"/{name}" + (f" {argument}" if argument else "")
        # label 里含 [id] 这种方括号，不转义会被 rich 当成标签吃掉
        lines.append(f"  [yellow]{escape(label)}[/yellow]{' ' * max(1, 18 - len(label))}{blurb}")
    lines.append("  [dim]Ctrl+C 中断当前步骤，已完成的部分保留在会话里[/dim]")
    return "\n".join(lines)
