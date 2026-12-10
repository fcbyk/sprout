from __future__ import annotations

import re
from io import StringIO
from typing import List, Optional

from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.status import Status
from rich.syntax import Syntax
from rich.theme import Theme

from .agent import Hooks
from .tools import ToolResult

STEP_SEPARATOR = "[dim]· · ·[/dim]"

MARKDOWN_THEME = Theme({
    "markdown.h1": "bold magenta",
    "markdown.h2": "bold magenta",
})


class MarkdownRenderer:
    """按块累积 Markdown 再渲染。一个 step 结束后必须调用 finish_step。

    console 可替换：TUI 传一个绑在 StringIO 上的 Console，就能拿到 ANSI 行而不是
    直接写终端。status 关掉后完全不创建 spinner —— TUI 有自己的状态栏，两套动画
    同时抢终端只会互相撕屏。
    """

    def __init__(self, console: Optional[Console] = None, status: bool = True):
        self.buffer = ""
        self.state = "NORMAL"
        self.status: Status | None = None
        self.block_lines: list[str] = []
        self.console = console or Console(theme=MARKDOWN_THEME)
        self.spinner = status

    def _stop_status(self):
        if self.status:
            self.status.stop()
            self.status = None

    def start_status(self, text: str = "[bold blue]正在思考...[/bold blue]"):
        if not self.spinner:
            return
        self._stop_status()
        self.status = Status(text, spinner="dots")
        self.status.start()

    def _render_header(self, line: str) -> bool:
        stripped_line = line.strip()
        header_match = re.match(r"^(#+)\s*(.*)", stripped_line)
        if not header_match:
            return False
        level = len(header_match.group(1))
        title = header_match.group(2).strip()
        title = re.sub(r"\*\*(.*?)\*\*", r"\1", title)
        level = min(max(level, 1), 6)
        header_colors = {
            1: "magenta", 2: "cyan", 3: "green", 4: "yellow",
            5: "bright_blue", 6: "bright_black",
        }
        color = header_colors.get(level, "white")
        if level == 1:
            self.console.print(f"\n[bold white on {color}] {title.upper()} [/bold white on {color}]")
        elif level == 2:
            self.console.print(f"\n[bold {color}]┃ {title}[/bold {color}]")
        elif level == 3:
            self.console.print(f"\n[bold {color}]◆ {title}[/bold {color}]")
        else:
            prefixes = {4: "◇", 5: "◈", 6: "○"}
            prefix = prefixes.get(level, "•")
            self.console.print(f"\n[bold {color}]{prefix} {title}[/bold {color}]")
        return True

    def _flush_block(self):
        if not self.block_lines:
            return
        self._stop_status()
        content = "\n".join(self.block_lines)

        if self.state == "CODE":
            lines = content.split("\n", 1)
            if len(lines) > 1 and lines[0].isalnum():
                lang, code = lines[0], lines[1]
            else:
                lang, code = "", content
            syntax = Syntax(
                code.strip(), lang or "text",
                theme="monokai", background_color="default",
                word_wrap=True, indent_guides=False,
            )
            panel = Panel(
                syntax, border_style="bright_blue", expand=False,
                title=lang if lang else None, title_align="right",
            )
            self.console.print(panel)
        elif self.state in ("TABLE", "LIST", "NORMAL"):
            remaining_lines: list[str] = []
            for line in self.block_lines:
                # 走到这个分支就不会是 CODE 状态了，标题行按块切出来单独上色
                if line.strip().startswith("#"):
                    if remaining_lines:
                        self.console.print(Markdown("\n".join(remaining_lines)))
                        remaining_lines = []
                    if self._render_header(line):
                        continue
                remaining_lines.append(line)
            if remaining_lines:
                self.console.print(Markdown("\n".join(remaining_lines)))
        self.block_lines = []
        self.state = "NORMAL"

    def feed(self, delta: str) -> None:
        self.buffer += delta

        while "```" in self.buffer:
            if self.state != "CODE":
                parts = self.buffer.split("```", 1)
                if parts[0].strip() or self.block_lines:
                    if parts[0].strip():
                        self.block_lines.extend(parts[0].split("\n"))
                    self._flush_block()
                self.state = "CODE"
                self.buffer = parts[1]
                self.start_status("[bold blue]正在生成代码...[/bold blue]")
            else:
                parts = self.buffer.split("```", 1)
                self.block_lines.append(parts[0])
                self._flush_block()
                self.state = "NORMAL"
                self.buffer = parts[1]

        if "\n" not in self.buffer:
            return

        lines = self.buffer.split("\n")
        finished_lines = lines[:-1]
        self.buffer = lines[-1]
        for line in finished_lines:
            stripped = line.strip()
            if not stripped and self.state == "NORMAL":
                if self.block_lines:
                    self._flush_block()
                continue
            is_header = stripped.startswith("#")
            is_list = (
                stripped.startswith(("-", "*", "+"))
                or (
                    stripped
                    and stripped[0].isdigit()
                    and (". " in stripped[:4] or " " in stripped[:4])
                )
                or stripped.startswith(("[ ]", "[x]", "[X]"))
            )
            is_table = "|" in stripped
            if self.state == "CODE":
                new_state = "CODE"
            elif is_header:
                new_state = "NORMAL"
            elif is_table:
                new_state = "TABLE"
            elif is_list:
                new_state = "LIST"
            else:
                new_state = "NORMAL"
            if new_state != self.state:
                if self.state != "NORMAL":
                    self._flush_block()
                self.state = new_state
                if self.state == "TABLE":
                    self.start_status("[bold blue]正在生成表格...[/bold blue]")
                elif self.state == "LIST":
                    self.start_status("[bold blue]正在生成列表...[/bold blue]")
            self.block_lines.append(line)

    def finish_step(self) -> None:
        self._stop_status()
        if self.buffer:
            self.block_lines.append(self.buffer)
            self.buffer = ""
        self._flush_block()
        self._stop_status()

    def abort(self) -> None:
        """中断或出错时清场：停掉 spinner，丢掉没渲染完的半截 markdown。

        不能图省事复用 finish_step —— 它会把半句话当完整段落排出来。更要紧的是
        必须停掉 Live：spinner 的刷新线程会一直往 stdout 写转义序列，而 prompt_toolkit
        同时在画输入行，两条写流抢同一块终端，下一个 prompt 直接崩。
        buffer / block_lines 是实例状态，不清干净的话，下一轮的正文会接着这半句往下粘。
        """
        self._stop_status()
        self.buffer = ""
        self.block_lines = []
        self.state = "NORMAL"


def render_markdown_lines(text: str, width: int) -> List[str]:
    """把一段 Markdown 渲染成 ANSI 行。

    TUI 拿到的是「已经定好宽度」的成品行 —— 排版决策（代码块、标题、列表）全部
    交给 rich，TUI 只负责把行贴到屏幕上。宽度取整块正文宽度，不要在 TUI 里二次折行：
    代码块的缩进和第二遍折行叠在一起会变得没法读。
    """
    if not text.strip():
        return []
    buffer = StringIO()
    console = Console(
        file=buffer,
        width=max(20, int(width)),
        force_terminal=True,      # 没有真终端也要吐 ANSI
        color_system="truecolor",
        legacy_windows=False,
        theme=MARKDOWN_THEME,
    )
    renderer = MarkdownRenderer(console=console, status=False)
    renderer.feed(text)
    renderer.finish_step()
    return buffer.getvalue().splitlines()


def _short(text: str, limit: int = 80) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class RichTurnRenderer(Hooks):
    def __init__(self):
        self.md = MarkdownRenderer()
        self.console = self.md.console

    def on_step_start(self, step: int) -> None:
        if step > 1:
            self.console.print(STEP_SEPARATOR)
        self.md.start_status()

    def on_text(self, delta: str) -> None:
        self.md.feed(delta)

    def on_step_end(self, step: int) -> None:
        self.md.finish_step()

    def on_tool_call(self, name: str, arguments: str, result: ToolResult) -> None:
        mark = "[green]▸[/green]" if result.ok else "[red]▸[/red]"
        self.console.print(
            f"{mark} [bold]{escape(name)}[/bold]"
            f"[dim]({escape(_short(arguments))})[/dim] "
            f"[dim]→[/dim] {escape(result.summary)}"
        )

    def abort(self) -> None:
        self.md.abort()


class PlainTurnRenderer(Hooks):
    def __init__(self):
        self._open = False

    def _close(self) -> None:
        if self._open:
            print()
            self._open = False

    def on_step_start(self, step: int) -> None:
        self._close()

    def on_text(self, delta: str) -> None:
        if not self._open:
            print("AI: ", end="", flush=True)
            self._open = True
        print(delta, end="", flush=True)

    def on_step_end(self, step: int) -> None:
        self._close()

    def on_tool_call(self, name: str, arguments: str, result: ToolResult) -> None:
        self._close()
        status = "ok " if result.ok else "err"
        print(f"  [{status}] {name}({_short(arguments)}) -> {result.summary}", flush=True)

    def abort(self) -> None:
        # 半截输出没有换行，不补一个的话下一个 "You: " 会接在同一行末尾
        self._close()
