from __future__ import annotations

import json
from pathlib import Path

from prompt_toolkit import prompt
from prompt_toolkit.styles import Style as PtStyle
from rich.console import Console


HOME_DIR = Path.home() / ".byk" / "sprout"
CONFIG_PATH = HOME_DIR / "config.json"
SESSIONS_DIR = HOME_DIR / "sessions"
HISTORY_PATH = HOME_DIR / "history"


def ensure_home() -> None:
    """建立家目录，并把早期版本直接写在 ~/.byk/sprout 的配置文件搬进来。"""
    if HOME_DIR.is_file():
        legacy = HOME_DIR.read_bytes()
        HOME_DIR.unlink()
        HOME_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_bytes(legacy)
    HOME_DIR.mkdir(parents=True, exist_ok=True)


def load_config() -> dict:
    ensure_home()
    if not CONFIG_PATH.exists():
        return {}
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(config: dict) -> None:
    ensure_home()
    CONFIG_PATH.write_text(
        json.dumps(config, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


DEFAULT_CONFIG = {
    "model": "deepseek-flash",
    "api_url": "https://api.deepseek.com/chat/completions",
    "api_key": None,
    "stream": True,
    "rich": True,
    "extra_body": None,
    "max_steps": 8,
    # 写工具（write_file/edit_file/delete_file）与命令工具（run_command）的权限：
    # write / command 可取值 allow（放行）/ deny（拒绝）/ ask（询问，默认）。
    # allow_paths 是写操作允许的额外目录；allow_commands / deny_commands 是命令前缀名单。
    "permissions": {
        "write": "ask",
        "command": "ask",
        "allow_paths": [],
        "allow_commands": [],
        "deny_commands": [],
    },
}

SYSTEM_PROMPT = (
    "You are a helpful assistant. Respond in plain text suitable for a console environment. "
    "Avoid using Markdown, code blocks, or any rich formatting. "
    "Use simple line breaks and spaces for alignment."
)
SYSTEM_PROMPT_RICH = (
    "You are a helpful assistant. Respond using standard Markdown. "
    "Use code blocks for code, bold for emphasis, and lists where appropriate. "
    "Keep your responses concise and suitable for a terminal environment."
)

TOOL_HINT = (
    " 你可以调用工具操作本地文件系统：list_files 看目录，grep 按正则搜索内容，"
    "read_file 读文件片段；write_file 写新文件、edit_file 替换唯一一段文本、"
    "delete_file 删文件；run_command 在 shell 里执行命令（跑测试、装依赖、查 git 等）。"
    "涉及代码或文件内容的事实时，先调用工具再回答，不要猜测路径，也不要凭记忆复述文件内容。"
    "找东西的顺序是「先 grep 定位行号，再 read_file 读那一段」；长文件按返回提示的 offset"
    "分页读，不要试图一次读完。写和命令工具可能被拒绝，收到拒绝后改用别的办法或向用户说明。"
    "拿到工具结果后用中文给出简洁结论。"
)

_pt_style = PtStyle.from_dict({"prompt": "bold #ffff00"})


def interactive_setup(state_config: dict) -> bool:
    console = Console()
    console.print()
    console.print("⚙️  [bold cyan]AI 配置设置[/bold cyan]")
    console.print("[dim]按 Enter 使用方括号中的默认值，输入新值后按 Enter 更新。[/dim]\n")

    changed = False

    # Model
    current = state_config.get("model", DEFAULT_CONFIG["model"])
    value = prompt(
        [("class:prompt", f"  Model [{current}]: ")],
        default=str(current), style=_pt_style,
    ).strip()
    if value and value != str(current):
        state_config["model"] = value
        changed = True

    # API Key
    has_key = bool(state_config.get("api_key"))
    if has_key:
        console.print(
            f'  [bold yellow]API Key:[/bold yellow] [dim][{"*" * 12}][/dim]  '
            f'[dim](按 Enter 保持不变)[/dim]'
        )
    else:
        console.print("  [bold yellow]API Key:[/bold yellow] [dim][(未设置)][/dim]")
    value = prompt(
        [("class:prompt", "  > ")],
        is_password=True, style=_pt_style,
    ).strip()
    if value:
        state_config["api_key"] = value
        changed = True

    # API URL
    current = state_config.get("api_url", DEFAULT_CONFIG["api_url"])
    value = prompt(
        [("class:prompt", f"  API URL [{current}]: ")],
        default=str(current), style=_pt_style,
    ).strip()
    if value and value != str(current):
        state_config["api_url"] = value
        changed = True

    # Stream
    current = state_config.get("stream", DEFAULT_CONFIG["stream"])
    if isinstance(current, str):
        current = current.lower() in ("1", "true")
    current_bool = bool(current)
    suffix = "[Y/n]" if current_bool else "[y/N]"
    answer = prompt(
        [("class:prompt",
          f'  Stream（流式输出，当前：{"ON" if current_bool else "OFF"}） {suffix}: ')],
        style=_pt_style,
    ).strip().lower()
    value = current_bool if not answer else answer in ("y", "yes")
    if value != current_bool:
        state_config["stream"] = value
        changed = True

    # Rich
    current = state_config.get("rich", DEFAULT_CONFIG["rich"])
    if isinstance(current, str):
        current = current.lower() in ("1", "true")
    current_bool = bool(current)
    suffix = "[Y/n]" if current_bool else "[y/N]"
    answer = prompt(
        [("class:prompt",
          f'  Rich（富文本渲染，当前：{"ON" if current_bool else "OFF"}） {suffix}: ')],
        style=_pt_style,
    ).strip().lower()
    value = current_bool if not answer else answer in ("y", "yes")
    if value != current_bool:
        state_config["rich"] = value
        changed = True

    # Extra body
    current = state_config.get("extra_body")
    current_display = json.dumps(current, ensure_ascii=False) if current else ""
    value = prompt(
        [("class:prompt",
          f"  Extra body（JSON，可选） [{current_display}]: " if current_display
          else "  Extra body（JSON，可选）: ")],
        default=current_display, style=_pt_style,
    ).strip()
    if value:
        try:
            parsed = json.loads(value)
            state_config["extra_body"] = parsed
            changed = True
        except json.JSONDecodeError:
            console.print("  [yellow]⚠ JSON 格式无效，保持当前值不变。[/yellow]")
    elif current is not None:
        state_config["extra_body"] = None
        changed = True

    console.print()
    return changed