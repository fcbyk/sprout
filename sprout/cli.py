from __future__ import annotations

import argparse
import json
import sys

from prompt_toolkit import prompt
from rich.console import Console
from rich.status import Status

from .ai import AIService, AIServiceError, ChatRequest, extract_assistant_reply
from .config import (
    CONFIG_PATH,
    DEFAULT_CONFIG,
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_RICH,
    interactive_setup,
    load_config,
    save_config,
)
from .render import print_plain_chunks, print_streaming_chunks, render_non_streaming_reply


def _chat_loop():
    console = Console()
    config = load_config()
    if not config:
        config = DEFAULT_CONFIG.copy()
        save_config(config)

    service = AIService()
    system_prompt = SYSTEM_PROMPT_RICH if config.get("rich") else SYSTEM_PROMPT
    messages: list[dict] = [{"role": "system", "content": system_prompt}]

    model = config.get("model", "unknown")
    rich_on = bool(config.get("rich", True))
    stream_on = bool(config.get("stream", True))

    rich_label = "[green]ON[/green]" if rich_on else "[dim]OFF[/dim]"
    stream_label = "[green]ON[/green]" if stream_on else "[dim]OFF[/dim]"

    sep = "─" * 50
    console.print(f"[cyan]{sep}[/cyan]")
    console.print(
        f"[cyan]Model:[/cyan] [yellow]{model}[/yellow]  "
        f"[cyan]Rich:[/cyan] {rich_label}  "
        f"[cyan]Stream:[/cyan] {stream_label}"
    )
    console.print("[dim]输入 exit 退出 | Ctrl+C 中断[/dim]")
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

        req = ChatRequest(
            messages=messages,
            model=config["model"],
            api_key=config["api_key"],
            api_url=config["api_url"],
            stream=bool(config["stream"]),
            extra_body=config.get("extra_body"),
        )

        try:
            if config.get("rich"):
                if req.stream:
                    resp_or_chunks = service.chat(req)
                    reply = print_streaming_chunks(resp_or_chunks)
                else:
                    with Status("[bold blue]正在思考...[/bold blue]", spinner="dots"):
                        resp_or_chunks = service.chat(req)
                    reply = extract_assistant_reply(resp_or_chunks)
                    render_non_streaming_reply(reply)
            else:
                if not req.stream:
                    console.print("[blue]AI:[/blue] 正在思考...", end="")
                resp_or_chunks = service.chat(req)
                if req.stream:
                    reply = print_plain_chunks(resp_or_chunks)
                else:
                    reply = extract_assistant_reply(resp_or_chunks)
                    print("\r", end="")
                    console.print(f"[blue]AI:[/blue] {reply}")

            messages.append({"role": "assistant", "content": reply})

        except AIServiceError as e:
            console.print(f"[red]Error: {e}[/red]")
            messages.pop()
        except Exception as e:
            console.print(f"[red]Unknown error: {e}[/red]")
            messages.pop()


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
