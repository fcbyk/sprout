"""写工具与命令工具：让模型从「只能读」跨到「能改、能执行」。

和读工具一样，执行器只返回字符串、永远不抛异常（异常在 registry 里转成
observation）。真正的安全边界在 permissions.py：这里的每个工具都标了
permission="write" / "command"，registry 会在执行前过一遍权限裁决。
"""

from __future__ import annotations

import subprocess

from .paths import display, resolve
from .registry import JsonDict, ToolSpec, register

COMMAND_TIMEOUT = 30  # 秒，命令工具的默认超时
COMMAND_TIMEOUT_MAX = 120
COMMAND_OUTPUT_BUDGET = 20_000

EDIT_FILE = "edit_file"
WRITE_FILE = "write_file"
DELETE_FILE = "delete_file"
RUN_COMMAND = "run_command"


def write_file(path: str = "", content: str = "") -> str:
    """创建或覆盖一个文件，父目录不存在就一并建好。"""
    if not path:
        raise ValueError("path 不能为空")
    target = resolve(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"已写入 {display(target)}（{len(content)} 字符）"


def edit_file(path: str = "", old_string: str = "", new_string: str = "") -> str:
    """把文件里唯一出现的一段文本替换成新文本。

    要求 old_string 在文件里恰好出现一次：出现多次说明定位不唯一，模型需要把
    上下文给长一点；一次都不出现说明文件已经变了，需要先 read_file 确认现状。
    """
    if not path:
        raise ValueError("path 不能为空")
    if not old_string:
        raise ValueError("old_string 不能为空")

    target = resolve(path)
    if not target.exists():
        raise FileNotFoundError(f"文件不存在: {target}")
    if target.is_dir():
        raise IsADirectoryError(f"{target} 是目录，编辑文件请用 read_file + write_file")

    try:
        text = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{display(target)} 不是 UTF-8 编码，edit_file 暂不支持其他编码") from None

    count = text.count(old_string)
    if count == 0:
        raise ValueError("old_string 在文件中不存在，先 read_file 确认当前内容")
    if count > 1:
        raise ValueError(
            f"old_string 出现了 {count} 次，不够唯一。请带上更多上下文让它只命中一处"
        )

    target.write_text(text.replace(old_string, new_string), encoding="utf-8")
    return f"已编辑 {display(target)}（替换 1 处）"


def delete_file(path: str = "") -> str:
    if not path:
        raise ValueError("path 不能为空")
    target = resolve(path)
    if not target.exists():
        raise FileNotFoundError(f"文件不存在: {target}")
    if target.is_dir():
        raise IsADirectoryError(f"{target} 是目录，delete_file 只删文件")
    target.unlink()
    return f"已删除 {display(target)}"


def run_command(command: str = "", timeout: int = COMMAND_TIMEOUT) -> str:
    """在 shell 里跑一条命令，返回退出码和合并后的输出。

    没有 TTY、有超时上限，输出超长会截断。命令跑在启动 sprout 的那个目录里。
    """
    if not command.strip():
        raise ValueError("command 不能为空")

    timeout = max(1, min(int(timeout or COMMAND_TIMEOUT), COMMAND_TIMEOUT_MAX))
    try:
        proc = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"Error: 命令超时（>{timeout} 秒），已终止"

    stdout = (proc.stdout or "").rstrip("\n")
    stderr = (proc.stderr or "").rstrip("\n")

    body_parts = []
    if stdout:
        body_parts.append(stdout)
    if stderr:
        body_parts.append(f"[stderr]\n{stderr}")
    body = "\n".join(body_parts)

    if len(body) > COMMAND_OUTPUT_BUDGET:
        body = body[:COMMAND_OUTPUT_BUDGET] + f"\n... (输出已截断，原长 {len(body)} 字符)"

    label = "退出码 0" if proc.returncode == 0 else f"退出码 {proc.returncode}（失败）"
    return label + ("（无输出）" if not body else "\n" + body)


def _run_write(args: JsonDict) -> str:
    return write_file(args.get("path") or "", args.get("content") or "")


def _run_edit(args: JsonDict) -> str:
    return edit_file(
        args.get("path") or "",
        args.get("old_string") or "",
        args.get("new_string") or "",
    )


def _run_delete(args: JsonDict) -> str:
    return delete_file(args.get("path") or "")


def _run_command(args: JsonDict) -> str:
    timeout = args.get("timeout")
    return run_command(
        args.get("command") or "",
        COMMAND_TIMEOUT if timeout is None else int(timeout),
    )


register(
    ToolSpec(
        name=WRITE_FILE,
        permission="write",
        description=(
            "创建或覆盖一个文件。需要写新文件、或整体重写某个文件时使用；"
            "局部小改动请优先用 edit_file。父目录不存在会自动创建。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "要写入的文件路径，相对当前工作目录或绝对路径。",
                },
                "content": {
                    "type": "string",
                    "description": "完整的文件内容（UTF-8）。",
                },
            },
            "required": ["path", "content"],
        },
        executor=_run_write,
    )
)

register(
    ToolSpec(
        name=EDIT_FILE,
        permission="write",
        description=(
            "把文件里唯一出现的一段文本替换成新文本。old_string 必须恰好出现一次，"
            "不唯一就用更长的上下文让它唯一。适合小改动，避免整体重写。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "要编辑的文件路径。",
                },
                "old_string": {
                    "type": "string",
                    "description": "要被替换的原文，需与文件内容完全一致（含缩进）。",
                },
                "new_string": {
                    "type": "string",
                    "description": "替换后的新文本。",
                },
            },
            "required": ["path", "old_string", "new_string"],
        },
        executor=_run_edit,
    )
)

register(
    ToolSpec(
        name=DELETE_FILE,
        permission="write",
        description="删除一个文件（只删文件，不删目录）。",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "要删除的文件路径。",
                }
            },
            "required": ["path"],
        },
        executor=_run_delete,
    )
)

register(
    ToolSpec(
        name=RUN_COMMAND,
        permission="command",
        description=(
            "在 shell 里执行一条命令，返回退出码和输出。用于运行测试、安装依赖、"
            "查看 git 状态等。没有交互式 TTY，长跑命令有超时上限。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "要执行的 shell 命令。",
                },
                "timeout": {
                    "type": "integer",
                    "description": f"超时秒数，默认 {COMMAND_TIMEOUT}，上限 {COMMAND_TIMEOUT_MAX}。",
                },
            },
            "required": ["command"],
        },
        executor=_run_command,
    )
)