from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import List, Optional, Tuple

from .paths import (
    IGNORED_DIRS,
    decode,
    display,
    is_ignored,
    load_ignore,
    looks_binary,
    resolve,
)
from .registry import JsonDict, ToolSpec, register

DEFAULT_MAX_RESULTS = 50
MAX_RESULTS = 200
GREP_CHAR_BUDGET = 20_000
MAX_LINE_CHARS = 300
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_FILES = 5000


def _candidates(
    root: Path, patterns: List[Tuple[str, bool]], name_filter: Optional[str]
) -> Tuple[List[Path], int, bool]:
    """按确定的顺序收集候选文件，返回（文件, 被跳过数, 是否因上限截断）。

    顺序必须确定：同样的搜索两次给出不同的命中顺序，模型会以为文件变了。
    """
    files: List[Path] = []
    skipped = 0

    for current, dirnames, filenames in os.walk(root):
        base = Path(current)
        kept = []
        for name in sorted(dirnames):
            if name.startswith(".") or name in IGNORED_DIRS:
                skipped += 1
                continue
            if is_ignored(str((base / name).relative_to(root)), True, patterns):
                skipped += 1
                continue
            kept.append(name)
        dirnames[:] = kept

        for name in sorted(filenames):
            if name.startswith("."):
                skipped += 1
                continue
            if is_ignored(str((base / name).relative_to(root)), False, patterns):
                skipped += 1
                continue
            if name_filter and not fnmatch.fnmatch(name, name_filter):
                continue
            files.append(base / name)
            if len(files) >= MAX_FILES:
                return files, skipped, True

    return files, skipped, False


def grep(
    pattern: str,
    path: str = ".",
    glob: Optional[str] = None,
    ignore_case: bool = False,
    max_results: int = DEFAULT_MAX_RESULTS,
) -> str:
    """按正则搜索文件内容，输出 `路径:行号: 内容`。"""
    if not pattern:
        raise ValueError("pattern 不能为空")

    root = resolve(path)
    if not root.exists():
        raise FileNotFoundError(f"路径不存在: {root}")

    flags = re.IGNORECASE if ignore_case else 0
    try:
        regex = re.compile(pattern, flags)
    except re.error as exc:
        raise ValueError(f"正则表达式无效（{exc}）") from None

    max_results = max(1, min(int(max_results), MAX_RESULTS))
    root = root.resolve()
    single = root.is_file()

    skipped = 0
    capped = False
    if single:
        files = [root]
    else:
        files, skipped, capped = _candidates(root, load_ignore(root), glob)

    hits: List[str] = []
    matched: set[str] = set()
    scanned = 0
    used = 0
    truncated = False

    for item in files:
        try:
            data = item.read_bytes()
        except OSError:
            skipped += 1
            continue
        if len(data) > MAX_FILE_BYTES or looks_binary(data):
            skipped += 1
            continue

        scanned += 1
        # 用 cwd 相对路径而不是 root 相对路径：模型拿到命中后要接着 read_file，
        # 路径必须能直接复用。root 是子目录时，只给 "agent.py" 会读不到。
        label = display(item)
        for number, line in enumerate(decode(data)[0].splitlines(), 1):
            if not regex.search(line):
                continue
            shown = line.strip()
            if len(shown) > MAX_LINE_CHARS:
                shown = shown[:MAX_LINE_CHARS] + "…"
            rendered = f"{label}:{number}: {shown}"
            if len(hits) >= max_results or used + len(rendered) + 1 > GREP_CHAR_BUDGET:
                truncated = True
                break
            hits.append(rendered)
            matched.add(label)
            used += len(rendered) + 1
        if truncated:
            break

    where = display(root)
    if not hits:
        detail = f"，扫描 {scanned} 个文件" if scanned else ""
        detail += f"，跳过 {skipped} 项（隐藏/忽略/二进制）" if skipped else ""
        return f"在 {where} 下没有匹配 {pattern} 的内容{detail}。"

    header = f"{where}：{len(hits)} 处命中，来自 {len(matched)} 个文件"
    notes = []
    if truncated:
        notes.append(
            f"…… 命中已达上限（{len(hits)} 处），用更精确的 pattern 或加 glob/path 缩小范围"
        )
    if capped:
        notes.append(f"…… 只扫描了前 {MAX_FILES} 个文件，建议缩小 path")

    return header + "\n" + "\n".join(hits) + ("\n" + "\n".join(notes) if notes else "")


def _run(args: JsonDict) -> str:
    # max_results 同理不能用 `or`：0 会被静默换成默认值，不如让 grep 自己夹到 1
    max_results = args.get("max_results")
    return grep(
        args.get("pattern") or "",
        args.get("path") or ".",
        args.get("glob") or None,
        bool(args.get("ignore_case", False)),
        DEFAULT_MAX_RESULTS if max_results is None else int(max_results),
    )


register(
    ToolSpec(
        name="grep",
        description=(
            "按正则表达式搜索文件内容，返回 路径:行号: 内容。定位代码、查某个符号"
            "在哪定义时优先用它，比逐个 read_file 快得多。默认遵守 .gitignore，"
            "自动跳过二进制与隐藏目录。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Python 正则表达式，例如 def\\s+run_turn 或 TODO。",
                },
                "path": {
                    "type": "string",
                    "description": "搜索的目录或单个文件，默认当前工作目录。",
                },
                "glob": {
                    "type": "string",
                    "description": '只搜匹配的文件名，例如 "*.py"。',
                },
                "ignore_case": {
                    "type": "boolean",
                    "description": "是否忽略大小写，默认 false。",
                },
                "max_results": {
                    "type": "integer",
                    "description": f"最多返回多少处命中，默认 {DEFAULT_MAX_RESULTS}，上限 {MAX_RESULTS}。",
                },
            },
            "required": ["pattern"],
        },
        executor=_run,
    )
)
