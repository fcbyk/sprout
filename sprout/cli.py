from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from prompt_toolkit import prompt
from prompt_toolkit.history import FileHistory
from rich.console import Console
from rich.markup import escape

from .agent import DEFAULT_MAX_STEPS, Hooks, TurnInterrupted, run_turn
from .ai import AIService, AIServiceError, ChatRequest
from .permissions import PermissionManager
# COMMANDS 也一起导入：测试和旧调用点仍然从 cli 取它
from .commands import COMMANDS, ChatCompleter, help_text
from .config import (
    CONFIG_PATH,
    DEFAULT_CONFIG,
    HISTORY_PATH,
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_RICH,
    TOOL_HINT,
    interactive_setup,
    load_config,
    save_config,
)
from .render import PlainTurnRenderer, RichTurnRenderer
from .session import PICKER_LIMIT, one_line, open_session
from .tools import specs
from .transcript import (
    AmbiguousSession,
    SessionInfo,
    SessionNotFound,
    Transcript,
    find_session,
    latest_session,
    list_sessions,
    read_header,
)

RECAP_LIMIT = 4  # 恢复会话时回显几行上文

# 兼容旧名字：补全器和帮助文案已经搬到 commands.py，这里保留别名少改调用点
_ChatCompleter = ChatCompleter
_help_text = help_text


def _ask_permission(console: Console, description: str) -> bool:
    """行模式的权限询问：写工具 / 命令工具执行前让用户按 y/N 放行。"""
    console.print(f"[yellow]⚠ 需要授权：{escape(description)}[/yellow]")
    try:
        answer = prompt([("class:prompt", "  允许？[y/N] ")]).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in ("y", "yes")


class _ChatHooks(Hooks):
    """把循环事件分发给渲染层和会话记录。"""

    def __init__(self, renderer: Hooks, transcript: Transcript):
        self.renderer = renderer
        self.transcript = transcript

    def on_step_start(self, step: int) -> None:
        self.renderer.on_step_start(step)

    def on_text(self, delta: str) -> None:
        self.renderer.on_text(delta)

    def on_step_end(self, step: int) -> None:
        self.renderer.on_step_end(step)

    def on_tool_call(self, name, arguments, result) -> None:
        self.renderer.on_tool_call(name, arguments, result)

    def on_message(self, message) -> None:
        self.transcript.message(message)


def _open_session(system_prompt: str, path: Optional[Path] = None):
    """行模式的薄封装；组装逻辑和 TUI 共用 session.open_session。"""
    return open_session(system_prompt, path)


def _one_line(text: str, width: int = 96) -> str:
    return one_line(text, width)


def _print_recap(console: Console, messages: List[dict]) -> None:
    spoken = [
        m
        for m in messages
        if m.get("role") in ("user", "assistant") and (m.get("content") or "").strip()
    ]
    if not spoken:
        return
    console.print("[dim]── 上文 ──────────────────────────────[/dim]")
    for message in spoken[-RECAP_LIMIT:]:
        if message["role"] == "user":
            console.print(f"[bold cyan]You[/bold cyan] {escape(_one_line(message['content']))}")
        else:
            console.print(f"[dim]AI[/dim] {escape(_one_line(message['content']))}")
    console.print("[dim]──────────────────────────────────────[/dim]")


def _print_sessions(
    console: Console, sessions: List[SessionInfo], current: Optional[Path] = None
) -> None:
    if not sessions:
        console.print("[dim]还没有可恢复的会话。[/dim]")
        return
    console.print("[dim]  #  时间          轮次  摘要[/dim]")
    for index, info in enumerate(sessions, start=1):
        mark = "[green]→[/green]" if current and info.path == current else " "
        console.print(
            f" {mark}[yellow]{index:>2}[/yellow]  [cyan]{info.when}[/cyan]  "
            f"[dim]{info.turns:>2} 轮[/dim]  {escape(info.title)}"
        )


def _choose_session(console: Console, ref: Optional[str] = None) -> Optional[Path]:
    """有 ref 就按 id 找，没有就列出来让用户挑。取消返回 None。"""
    if ref:
        try:
            return find_session(ref)
        except SessionNotFound:
            console.print(f"[red]找不到会话 {escape(ref)}[/red]")
            return None
        except AmbiguousSession as exc:
            console.print(f"[red]{escape(ref)} 匹配到多个会话，请写得更长一点：[/red]")
            for path in exc.matches:
                console.print(f"  [dim]{path.stem}[/dim]")
            return None

    sessions = list_sessions(limit=PICKER_LIMIT)
    if not sessions:
        console.print("[dim]还没有可恢复的会话。[/dim]")
        return None

    _print_sessions(console, sessions)
    try:
        answer = prompt([("class:prompt", "选择编号（回车取消）: ")]).strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if not answer:
        return None
    if not answer.isdigit() or not 1 <= int(answer) <= len(sessions):
        console.print("[yellow]无效编号。[/yellow]")
        return None
    return sessions[int(answer) - 1].path


def _announce_resume(console: Console, path: Path, replayed: List[dict]) -> None:
    console.print(
        f"[cyan]已恢复[/cyan] [yellow]{path.stem}[/yellow] "
        f"[dim]({len(replayed)} 条消息)[/dim]"
    )
    header = read_header(path)
    recorded_cwd = header.get("cwd")
    if recorded_cwd and recorded_cwd != str(Path.cwd()):
        console.print(
            f"[yellow]· 这个会话记录于 {recorded_cwd}，当前目录是 {Path.cwd()}。"
            f"工具会按当前目录执行。[/yellow]"
        )


def _print_banner(
    console: Console, config: dict, max_steps: int, transcript: Transcript, resumed: bool
) -> None:
    tool_names = ", ".join(spec.name for spec in specs()) or "无"
    rich_label = "[green]ON[/green]" if config.get("rich") else "[dim]OFF[/dim]"
    stream_label = "[green]ON[/green]" if config.get("stream") else "[dim]OFF[/dim]"
    sep = "─" * 50

    console.print(f"[cyan]{sep}[/cyan]")
    console.print(
        f"[cyan]Model:[/cyan] [yellow]{config['model']}[/yellow]  "
        f"[cyan]Rich:[/cyan] {rich_label}  "
        f"[cyan]Stream:[/cyan] {stream_label}  "
        f"[cyan]MaxSteps:[/cyan] [yellow]{max_steps}[/yellow]"
    )
    console.print(f"[cyan]Tools:[/cyan] [yellow]{tool_names}[/yellow]")
    console.print("[dim]输入 exit 退出 | /help 查看命令 | Ctrl+C 中断当前步骤[/dim]")
    if not resumed:
        console.print(f"[dim]会话记录: {transcript.path}[/dim]")
    console.print(f"[cyan]{sep}[/cyan]")


def _plain_chat_loop(session_path: Optional[Path] = None):
    console = Console()
    config = load_config()
    if not config:
        config = DEFAULT_CONFIG.copy()
        save_config(config)
    config = {**DEFAULT_CONFIG, **config}

    service = AIService()
    permissions = PermissionManager(
        config.get("permissions"),
        ask=lambda desc: _ask_permission(console, desc),
    )
    rich_on = bool(config.get("rich"))
    stream_on = bool(config.get("stream"))

    system_prompt = (SYSTEM_PROMPT_RICH if rich_on else SYSTEM_PROMPT) + TOOL_HINT

    template = ChatRequest(
        messages=[],
        model=config["model"],
        api_key=config["api_key"],
        api_url=config["api_url"],
        stream=stream_on,
        extra_body=config.get("extra_body"),
    )
    max_steps = int(config.get("max_steps") or DEFAULT_MAX_STEPS)

    renderer = RichTurnRenderer() if rich_on else PlainTurnRenderer()
    messages, transcript, replayed = _open_session(system_prompt, session_path)
    hooks = _ChatHooks(renderer, transcript)

    history = FileHistory(str(HISTORY_PATH))
    completer = _ChatCompleter()
    completer.refresh()

    _print_banner(console, config, max_steps, transcript, resumed=session_path is not None)
    if session_path is not None:
        _announce_resume(console, session_path, replayed)
        _print_recap(console, replayed)

    while True:
        try:
            user_input = prompt(
                [("class:prompt", "You: ")],
                history=history,
                completer=completer,
                complete_while_typing=True,
            ).strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[cyan]Chat ended.[/cyan]")
            break
        except Exception as exc:
            # 终端本身出问题（prompt_toolkit 拿不到光标位置、终端不兼容等），
            # 打一整页 traceback 对用户没有价值，说清楚怎么接着用就行
            console.print(f"\n[red]终端渲染异常，已退出：{exc}[/red]")
            console.print("[dim]对话已落盘，可用 sprout -c 继续上次会话。[/dim]")
            break

        if not user_input:
            continue

        if user_input.startswith("/") or user_input.lower() in ("exit", "quit"):
            command, _, argument = user_input.partition(" ")
            command = command.lower()

            if command in ("/exit", "/quit", "/q", "exit", "quit"):
                console.print("[cyan]Chat ended.[/cyan]")
                break
            if command == "/help":
                console.print(_help_text())
                continue
            if command in ("/sessions", "/ls"):
                _print_sessions(console, list_sessions(limit=PICKER_LIMIT), current=transcript.path)
                continue
            if command == "/new":
                messages, transcript, _ = _open_session(system_prompt)
                hooks = _ChatHooks(renderer, transcript)
                completer.refresh()
                console.print(
                    f"[cyan]· 新会话已开始[/cyan] [dim]({transcript.path.stem})[/dim]"
                )
                continue
            if command == "/resume":
                target = _choose_session(console, argument.strip() or None)
                if target is None:
                    continue
                messages, transcript, replayed = _open_session(system_prompt, target)
                hooks = _ChatHooks(renderer, transcript)
                completer.refresh()
                _announce_resume(console, target, replayed)
                _print_recap(console, replayed)
                continue

            console.print(f"[yellow]未知命令 {escape(command)}，输入 /help 查看[/yellow]")
            continue

        messages.append({"role": "user", "content": user_input})
        hooks.on_message(messages[-1])

        try:
            result = run_turn(
                messages,
                template,
                service=service,
                hooks=hooks,
                max_steps=max_steps,
                permissions=permissions,
            )
        except TurnInterrupted:
            # 先清场再提示：spinner 不停掉，下一个 prompt 会和它抢终端
            renderer.abort()
            console.print("[yellow]· 已中断当前步骤，已完成的部分保留在会话里[/yellow]")
            continue
        except AIServiceError as e:
            renderer.abort()
            console.print(f"[red]Error: {e}[/red]")
            messages.pop()
        except Exception as e:
            renderer.abort()
            console.print(f"[red]Unknown error: {e}[/red]")
            messages.pop()
        else:
            if result.stop_reason == "max_steps":
                console.print(
                    f"[yellow]· 已达最大步数 {max_steps}，本轮停止。"
                    f"可用 --set 调大 max_steps[/yellow]"
                )
            elif result.stop_reason == "empty":
                console.print("[yellow]· 模型没有返回任何内容[/yellow]")

    # 客户端是复用的，退出时显式收掉，别让连接池等到 GC 才关
    service.close()


def main():
    parser = argparse.ArgumentParser(
        prog="sprout",
        description="AI chat in terminal with OpenAI-compatible API",
    )
    parser.add_argument(
        "--config", action="store_true",
        help="show config and exit",
    )
    parser.add_argument(
        "--set", "-S", action="store_true", dest="set_",
        help="interactive configuration setup",
    )
    parser.add_argument(
        "--plain", action="store_true",
        help="force the line-based interface instead of the full-screen TUI",
    )
    resume_group = parser.add_mutually_exclusive_group()
    resume_group.add_argument(
        "--continue", "-c", action="store_true", dest="continue_",
        help="continue the most recent session",
    )
    resume_group.add_argument(
        "--resume", "-r", action="store_true",
        help="pick a past session from a list",
    )
    resume_group.add_argument(
        "--session", metavar="ID",
        help="resume a specific session by id (prefix is enough)",
    )
    args = parser.parse_args()

    console = Console()
    state_config = load_config()
    if not state_config:
        state_config = DEFAULT_CONFIG.copy()

    if args.config:
        console.print("[bold cyan]AI Configuration:[/bold cyan]")
        for k, v in state_config.items():
            display = v
            if k == "api_key" and v:
                display = "*" * 12
            elif k == "extra_body" and v:
                display = json.dumps(v, ensure_ascii=False)
            console.print(f"  [cyan]{k}[/cyan]: [yellow]{display}[/yellow]")
        console.print(f"\n[dim]Config file: {CONFIG_PATH}[/dim]")
        return

    if args.set_:
        changed = interactive_setup(state_config)
        if changed:
            save_config(state_config)
            console.print("[green]✅ 配置已保存。[/green]")
        else:
            console.print("[dim]配置未变更。[/dim]")
        console.print(f"[dim]Config file: {CONFIG_PATH}[/dim]\n")
        return

    if not state_config.get("api_key"):
        console.print("[yellow]⚠ API Key 未配置，进入交互式设置...[/yellow]")
        interactive_setup(state_config)
        save_config(state_config)

        if not state_config.get("api_key"):
            console.print("[red]❌ 未设置 API Key，无法启动聊天。[/red]")
            sys.exit(1)

        console.print("[green]✅ 配置已保存，启动聊天...[/green]\n")

    session_path: Optional[Path] = None
    pick = False
    # 全屏界面需要真终端：管道、CI、以及显式 --plain 都退回行模式
    want_tui = not args.plain and sys.stdin.isatty() and sys.stdout.isatty()

    if args.continue_:
        latest = latest_session()
        if latest is None:
            console.print("[yellow]没有可恢复的会话，开一个新的。[/yellow]")
        else:
            session_path = latest.path
    elif args.resume:
        if want_tui:
            pick = True  # 全屏界面里用列表挑，不再另开一套行式提问
        else:
            session_path = _choose_session(console)
            if session_path is None:
                return
    elif args.session:
        session_path = _choose_session(console, args.session)
        if session_path is None:
            sys.exit(1)

    if want_tui:
        from .tui import run_tui

        try:
            run_tui(None if pick else session_path, state_config, pick=pick)
        except Exception as exc:  # 终端不兼容之类：别把 traceback 甩给用户
            console.print(f"[red]全屏界面启动失败（{exc}），改用行模式。[/red]")
            _plain_chat_loop(session_path)
        return

    _plain_chat_loop(session_path)