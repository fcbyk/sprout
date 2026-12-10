from __future__ import annotations

from pathlib import Path

from .registry import JsonDict, ToolSpec, register

MAX_ENTRIES = 200


def list_files(path: str = ".") -> str:
    root = Path(path).expanduser()
    if not root.exists():
        raise FileNotFoundError(f"路径不存在: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"不是目录: {root}")

    entries = sorted(root.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
    if not entries:
        return f"{root} 是空目录"

    lines = []
    for entry in entries[:MAX_ENTRIES]:
        lines.append(f"{entry.name}/" if entry.is_dir() else entry.name)
    if len(entries) > MAX_ENTRIES:
        lines.append(f"... 共 {len(entries)} 项，仅显示前 {MAX_ENTRIES} 项")

    return f"{root} ({len(entries)} 项)\n" + "\n".join(lines)


def _run(args: JsonDict) -> str:
    return list_files(args.get("path") or ".")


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
        executor=_run,
    )
)
