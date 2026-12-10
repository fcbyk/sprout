from __future__ import annotations

from typing import List

from prompt_toolkit.utils import get_cwidth

ELLIPSIS = "…"


def clip(text: str, limit: int) -> str:
    """压成一行并截断。工具参数动辄几百字符，一行摘要才是人要看的东西。"""
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[: max(1, limit - 1)] + ELLIPSIS


def pad(text: str, width: int) -> str:
    """按终端显示宽度补空格（中文占两列）。"""
    gap = width - get_cwidth(text)
    return text + " " * gap if gap > 0 else text


def wrap(text: str, width: int) -> List[str]:
    """按显示宽度折行。

    textwrap 数的是字符，不是列：一行 20 个汉字在 textwrap 眼里只有 20，在终端里
    却占 40 列。所以这里自己按 get_cwidth 走，顺便把断点尽量留在空格上。
    """
    width = max(8, width)
    lines: List[str] = []
    for paragraph in (text or "").split("\n"):
        if not paragraph:
            lines.append("")
            continue
        current = ""
        current_width = 0
        last_break = -1  # 空格位置，用来做软换行
        for char in paragraph:
            char_width = get_cwidth(char)
            if current_width + char_width > width and current:
                if last_break > 0 and last_break > len(current) * 0.4:
                    lines.append(current[:last_break].rstrip())
                    current = current[last_break:].lstrip()
                else:
                    lines.append(current)
                    current = ""
                current_width = get_cwidth(current)
                last_break = -1
            current += char
            current_width += char_width
            if char == " ":
                last_break = len(current)
        lines.append(current)
    return lines or [""]
