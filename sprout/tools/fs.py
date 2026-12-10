from __future__ import annotations

from .paths import decode, display, looks_binary, resolve
from .registry import JsonDict, ToolSpec, register

MAX_ENTRIES = 200

DEFAULT_READ_LINES = 200
MAX_READ_LINES = 2000
READ_CHAR_BUDGET = 20_000
MAX_LINE_CHARS = 2000
MAX_FILE_BYTES = 20 * 1024 * 1024
LINE_NUMBER_WIDTH = 6


def list_files(path: str = ".") -> str:
    root = resolve(path)
    if not root.exists():
        raise FileNotFoundError(f"路径不存在: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"不是目录: {root}")

    entries = sorted(root.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
    if not entries:
        return f"{display(root)} 是空目录"

    lines = []
    for entry in entries[:MAX_ENTRIES]:
        lines.append(f"{entry.name}/" if entry.is_dir() else entry.name)
    if len(entries) > MAX_ENTRIES:
        lines.append(f"... 共 {len(entries)} 项，仅显示前 {MAX_ENTRIES} 项")

    return f"{display(root)} ({len(entries)} 项)\n" + "\n".join(lines)


def read_file(path: str = "", offset: int = 1, limit: int = DEFAULT_READ_LINES) -> str:
    """带行号读一段文件。

    分页不是可选项：大文件一次读完既撑爆上下文，也让模型在长输出里迷失位置。
    所以这里自己算清「读到哪、还剩多少」，而不是交给 registry 的兜底截断 ——
    那种截断只会把最后一行砍成半句，模型还不知道后面有东西。
    """
    target = resolve(path)
    if not target.exists():
        raise FileNotFoundError(f"文件不存在: {target}")
    if target.is_dir():
        raise IsADirectoryError(f"{target} 是目录，看目录内容请用 list_files")

    size = target.stat().st_size
    name = display(target)
    if size > MAX_FILE_BYTES:
        raise ValueError(
            f"{name} 有 {size} 字节，超过 {MAX_FILE_BYTES} 的读取上限。"
            "先用 grep 定位行号，再用 offset/limit 读局部。"
        )

    data = target.read_bytes()
    if looks_binary(data):
        return f"{name} 是二进制文件（{size} 字节），不读取内容。"

    text, encoding = decode(data)
    lines = text.splitlines()
    total = len(lines)

    if total == 0:
        return f"{name} 是空文件（0 行）"
    if offset < 1:
        raise ValueError(f"offset 从 1 开始，收到 {offset}")
    if limit < 1:
        raise ValueError(f"limit 至少为 1，收到 {limit}")
    if offset > total:
        return f"{name} 只有 {total} 行，offset={offset} 超出范围（有效范围 1–{total}）。"

    limit = min(limit, MAX_READ_LINES)
    last_requested = min(offset + limit - 1, total)

    body: list[str] = []
    used = 0
    last = offset - 1
    clipped_line = False
    budget_hit = False

    for number in range(offset, last_requested + 1):
        line = lines[number - 1]
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + f" …（本行共 {len(line)} 字符，已截断）"
            clipped_line = True
        rendered = f"{number:>{LINE_NUMBER_WIDTH}}\t{line}"
        # 第一行无论如何都放进去，否则模型会拿到一个只有标题的空结果
        if body and used + len(rendered) + 1 > READ_CHAR_BUDGET:
            budget_hit = True
            break
        body.append(rendered)
        used += len(rendered) + 1
        last = number

    header = f"{name} 共 {total} 行"
    if encoding != "utf-8":
        header += f"，编码 {encoding}"
    if offset > 1 or last < total:
        header += f"（本次第 {offset}–{last} 行）"

    notes = []
    if budget_hit or last < total:
        notes.append(f"…… 还有 {total - last} 行，用 offset={last + 1} 继续")
    if clipped_line:
        notes.append(f"…… 有超长行被截断（单行上限 {MAX_LINE_CHARS} 字符）")

    return header + "\n" + "\n".join(body) + ("\n" + "\n".join(notes) if notes else "")


def _run_list(args: JsonDict) -> str:
    return list_files(args.get("path") or ".")


def _run_read(args: JsonDict) -> str:
    # 不能用 `or 1`：0 是假值，但它是调用方明确写下的错误参数，应该被报出来
    offset = args.get("offset")
    limit = args.get("limit")
    return read_file(
        args.get("path") or "",
        1 if offset is None else int(offset),
        DEFAULT_READ_LINES if limit is None else int(limit),
    )


register(
    ToolSpec(
        name="list_files",
        description="列出指定目录下的文件名和子目录名。需要了解项目结构或某目录内容时使用。",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "目录路径，默认为当前工作目录。",
                }
            },
            "required": [],
        },
        executor=_run_list,
    )
)

register(
    ToolSpec(
        name="read_file",
        description=(
            "读取文本文件的内容，返回带行号的行。长文件必须分页：先读一段，"
            "不够就用返回末尾提示的 offset 继续。目录请用 list_files。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "文件路径，相对当前工作目录或绝对路径。",
                },
                "offset": {
                    "type": "integer",
                    "description": "起始行号，从 1 开始，默认 1。",
                },
                "limit": {
                    "type": "integer",
                    "description": f"最多读多少行，默认 {DEFAULT_READ_LINES}，上限 {MAX_READ_LINES}。",
                },
            },
            "required": ["path"],
        },
        executor=_run_read,
    )
)
