from __future__ import annotations

import argparse
import json
import sys

from prompt_toolkit import prompt
from rich.console import Console

from .agent import DEFAULT_MAX_STEPS, Hooks, TurnInterrupted, run_turn
from .ai import AIService, AIServiceError, ChatRequest
from .config import (
    CONFIG_PATH,
    DEFAULT_CONFIG,
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_RICH,
    TOOL_HINT,
    interactive_setup,
    load_config,
    save_config,
)
from .render import PlainTurnRenderer, RichTurnRenderer
from .tools import specs
from .transcript import Transcript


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


def _chat_loop():
    console = Console()
    config = load_config()
    if not config:
        config = DEFAULT_CONFIG.copy()
        save_config(config)
    config = {**DEFAULT_CONFIG, **config}

    service = AIService()
    rich_on = bool(config.get("rich"))
    stream_on = bool(config.get("stream"))

    system_prompt = (SYSTEM_PROMPT_RICH if rich_on else SYSTEM_PROMPT) + TOOL_HINT
    messages: list[dict] = [{"role": "system", "content": system_prompt}]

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
    transcript = Transcript()
    hooks = _ChatHooks(renderer, transcript)

    tool_names = ", ".join(spec.name for spec in specs()) or "无"
    rich_label = "[green]ON[/green]" if rich_on else "[dim]OFF[/dim]"
    stream_label = "[green]ON[/green]" if stream_on else "[dim]OFF[/dim]"

    sep = "─" * 50
    console.print(f"[cyan]{sep}[/cyan]")
    console.print(
        f"[cyan]Model:[/cyan] [yellow]{config['model']}[/yellow]  "
        f"[cyan]Rich:[/cyan] {rich_label}  "
        f"[cyan]Stream:[/cyan] {stream_label}  "
        f"[cyan]MaxSteps:[/cyan] [yellow]{max_steps}[/yellow]"
    )
    console.print(f"[cyan]Tools:[/cyan] [yellow]{tool_names}[/yellow]")
    console.print("[dim]输入 exit 退出 | Ctrl+C 中断当前步骤[/dim]")
    console.print(f"[dim]会话记录: {transcript.path}[/dim]")
    console.print(f"[cyan]{sep}[/cyan]")

    while True:
        try:
            user_input = prompt([("class:prompt", "You: ")]).strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[cyan]Chat ended.[/cyan]")
            break

        if user_input.lower() == "exit":
            break
        if not user_input:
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
            )
        except TurnInterrupted:
            console.print("[yellow]· 已中断当前步骤，已完成的部分保留在会话里[/yellow]")
            continue
        except AIServiceError as e:
            console.print(f"[red]Error: {e}[/red]")
            messages.pop()
        except Exception as e:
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


def main():
    parser = argparse.ArgumentParser(
        prog="sprout",
        description="AI chat in terminal with OpenAI-compatible API",
    )
    parser.add_argument(
        "--config", "-c", action="store_true",
        help="show config and exit",
    )
    parser.add_argument(
        "--set", "-S", action="store_true", dest="set_",
        help="interactive configuration setup",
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

    _chat_loop()
