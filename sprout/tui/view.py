from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from prompt_toolkit.utils import get_cwidth

from ..render import render_markdown_lines
from ..textutil import clip, wrap

# prompt_toolkit 的片段类型：(样式类名, 文本)。空样式走终端默认色，
# 这样浅色/深色主题都不用另配一套配色。
Pair = Tuple[str, str]

LIVE_CURSOR = "▍"

__all__ = ["Block", "View", "clip", "wrap"]


@dataclass
class Block:
    """一条待显示的记录。assistant 存 Markdown 原文，渲染结果按宽度缓存在 _cache。

    缓存按宽度而不是「一次性渲染」：终端一拉宽就得重排，而重排整份历史只发生在
    resize 的时候，平时读缓存。
    """

    kind: str  # user | assistant | tool | note | rule | plain
    text: str = ""
    ok: bool = True
    detail: str = ""   # 工具参数
    summary: str = ""  # 工具结果一行摘要
    style: str = "class:ui.note"
    gap: bool = False
    _cache: Dict[int, List[Pair]] = field(default_factory=dict, repr=False)

    def fragments(self, width: int, rich: bool = True) -> List[Pair]:
        if width not in self._cache:
            self._cache = {width: self._render(width, rich)}
        return self._cache[width]

    # -- 各类块的排版 ---------------------------------------------------

    def _render(self, width: int, rich: bool) -> List[Pair]:
        if self.kind == "rule":
            return [("class:ui.rule", "  · · ·"), ("", "\n")]
        if self.kind == "user":
            return self._user(width)
        if self.kind == "assistant":
            return self._assistant(width, rich)
        if self.kind == "tool":
            return self._tool(width)
        return self._plain(width)

    def _user(self, width: int) -> List[Pair]:
        out: List[Pair] = []
        for index, line in enumerate(wrap(self.text, width - 2)):
            out.append(("class:ui.user.mark", "› " if index == 0 else "  "))
            out.append(("class:ui.user", line))
            out.append(("", "\n"))
        return out

    def _assistant(self, width: int, rich: bool) -> List[Pair]:
        if rich:
            # 留两列余量：rich 折算中文宽度时偶尔多出半格，窗口再二次折行会多出一行孤字
            ansi_lines = render_markdown_lines(self.text, max(20, width - 2))
        else:
            ansi_lines = wrap(self.text, width - 2)

        # 先拆成「行 → 片段」，空行要按片段判断：rich 给的空行常带一个 reset 转义，
        # 直接看字符串并不空
        rows = [_trim(_ansi_fragments(ansi) if rich else [("", ansi)]) for ansi in ansi_lines]

        # rich 会在标题/代码块前吐一个空行，和块间距叠在一起就是两行空白；
        # 顺手把连续空行压成一行，中文段落在终端里更需要紧凑的排版
        while rows and not rows[0]:
            rows.pop(0)
        while rows and not rows[-1]:
            rows.pop()
        packed: List[List[Pair]] = []
        for row in rows:
            if not row and packed and not packed[-1]:
                continue
            packed.append(row)

        out: List[Pair] = []
        for row in packed:
            if row:
                out.append(("class:ui.gutter", "  "))
                out.extend(row)
            out.append(("", "\n"))
        return out

    def _tool(self, width: int) -> List[Pair]:
        dot = ("class:ui.tool.ok" if self.ok else "class:ui.tool.err", "  ⏺ ")
        head = f"{self.text}({self.detail})" if self.detail else self.text
        one_line = head + (f" → {self.summary}" if self.summary else "")
        if get_cwidth("  ⏺ " + one_line) <= width:
            return [dot, ("class:ui.tool.name", head),
                    *([("class:ui.dim", f" → {self.summary}")] if self.summary else []),
                    ("", "\n")]

        out: List[Pair] = []
        for index, line in enumerate(wrap(head, width - 4)):
            out.append(dot if index == 0 else ("", "    "))
            out.append(("class:ui.tool.name" if index == 0 else "", line))
            out.append(("", "\n"))
        if self.summary:
            for index, line in enumerate(wrap(self.summary, width - 6)):
                out.append(("", "    "))
                out.append(("class:ui.dim", line if index else "→ " + line))
                out.append(("", "\n"))
        return out

    def _plain(self, width: int) -> List[Pair]:
        """note / help / 会话表这类纯文本行：缩进两列，note 首行带一个分隔点。"""
        is_note = self.kind == "note"
        marker = "  · " if is_note else "  "
        indent = " " * get_cwidth(marker)
        out: List[Pair] = []
        body_width = max(8, width - get_cwidth(marker))
        for index, line in enumerate(wrap(self.text, body_width)):
            if is_note:
                out.append(("class:ui.note.mark" if index == 0 else "", marker if index == 0 else indent))
            else:
                out.append(("", marker))
            out.append((self.style, line.rstrip()))
            out.append(("", "\n"))
        return out


def _ansi_fragments(line: str) -> List[Pair]:
    """ANSI → 片段，并把相邻同色字符并成一段。

    prompt_toolkit 的 ANSI 解析器是逐字符产出的，一行 200 字符会产生 200 个片段；
    合并之后通常只剩个位数，滚动长会话时差别很明显。
    """
    merged: List[Pair] = []
    for style, text, *_ in to_formatted_text(ANSI(line)):
        if not text:
            continue
        if merged and merged[-1][0] == style:
            merged[-1] = (style, merged[-1][1] + text)
        else:
            merged.append((style, text))
    return merged


def _trim(fragments: List[Pair]) -> List[Pair]:
    """去掉行尾空白（rich 会把段落补齐到整行宽）。"""
    out = list(fragments)
    while out:
        style, text = out[-1]
        stripped = text.rstrip(" \t")
        if stripped:
            out[-1] = (style, stripped)
            break
        out.pop()
    return out


class View:
    """屏幕上的对话正文。只管内容与排版，不碰键盘、不碰网络。"""

    def __init__(self, width: int = 80, rich: bool = True):
        self._width = max(20, width)
        self.rich = rich
        self.blocks: List[Block] = []
        self.live = ""
        self._cache: Optional[List[Pair]] = None
        self._live_snapshot: Optional[str] = None
        self._line_count = 0
        self._content_height = 0

    @property
    def line_count(self) -> int:
        """逻辑行数。scroll 时当作「最后一行的行号」。"""
        self.fragments()  # 缓存没建好时先建，行数是从排版结果数出来的
        return self._line_count

    @property
    def content_height(self) -> int:
        """折行之后的真实行数，滚动上限按它算。

        不能用 prompt_toolkit 的 `WindowRenderInfo.content_height`：那个是逻辑行数，
        一行折成三行时它仍然只算一行，算出来的上限会偏小，长段落就翻不到底。
        """
        self.fragments()
        return self._content_height

    @property
    def width(self) -> int:
        return self._width

    @width.setter
    def width(self, value: int) -> None:
        value = max(20, int(value))
        if value != self._width:
            # 宽度变了，flat 缓存和每个块的排版缓存都得重来（块内缓存按宽度分桶）
            self._width = value
            self._cache = None

    # -- 内容 ---------------------------------------------------------

    def add_user(self, text: str) -> None:
        self._push(Block("user", text=text.strip(), gap=True))

    def add_assistant(self, source: str) -> None:
        if not source.strip():
            return
        self._push(Block("assistant", text=source.rstrip(), gap=True))

    def add_tool(self, name: str, arguments: str, ok: bool, summary: str) -> None:
        self._push(Block(
            "tool", text=name, detail=clip(arguments, 64), ok=ok,
            summary=clip(summary, 96),
        ))

    def add_note(self, text: str, kind: str = "note") -> None:
        styles = {
            "note": "class:ui.note",
            "warn": "class:ui.warn",
            "error": "class:ui.error",
            "ok": "class:ui.ok",
        }
        self._push(Block("note", text=text, style=styles.get(kind, "class:ui.note")))

    def add_rule(self) -> None:
        self._push(Block("rule", text=""))

    def add_text(self, text: str, style: str = "class:ui.note") -> None:
        self._push(Block("plain", text=text, style=style))

    def add_help(self, lines: List[str]) -> None:
        self.add_text("\n".join(lines), "class:ui.dim")

    def add_sessions(self, rows: List[str]) -> None:
        for row in rows:
            style = "class:ui.sessions.current" if row.lstrip().startswith("→") else "class:ui.note"
            self.add_text(row, style)

    def set_live(self, text: str) -> None:
        self.live = text
        self._cache = None

    def clear_live(self) -> None:
        if self.live:
            self.live = ""
            self._cache = None

    def clear(self) -> None:
        self.blocks.clear()
        self.live = ""
        self._cache = None

    def load_history(self, messages: List[dict], limit: int = 40) -> None:
        """把恢复出来的消息回填成块。超过 limit 条只显示最近的那些。

        工具调用在协议里是「assistant 的 tool_calls + 若干 tool 消息」，回填时按顺序
        把 tool 消息配上前面声明的调用，这样一条工具结果也能显示成人看得懂的样子，
        而不是一坨 JSON。
        """
        entries = [m for m in messages if m.get("role") in ("user", "assistant", "tool")]
        dropped = max(0, len(entries) - limit)
        if dropped:
            self.add_note(f"更早的 {dropped} 条消息已省略（完整记录在会话文件里）")

        pending: List[Tuple[str, str]] = []
        for message in entries[-limit:]:
            role = message.get("role")
            if role == "user":
                self.add_user(str(message.get("content") or ""))
            elif role == "assistant":
                if message.get("content"):
                    self.add_assistant(str(message["content"]))
                for call in message.get("tool_calls") or []:
                    fn = call.get("function") or {}
                    pending.append((str(fn.get("name") or "tool"),
                                    clip(str(fn.get("arguments") or ""), 48)))
            elif role == "tool":
                name, arguments = pending.pop(0) if pending else ("tool", "")
                observation = clip(str(message.get("content") or ""), 80)
                self.add_tool(name, arguments, True, observation)

    # -- 排版 ---------------------------------------------------------

    def fragments(self) -> List[Pair]:
        if self._cache is not None and self._live_cache_ok():
            return self._cache
        out: List[Pair] = []
        for block in self.blocks:
            if block.gap and out:
                out.append(("", "\n"))
            out.extend(block.fragments(self.width, self.rich))
        if self.live.strip():
            if out:
                out.append(("", "\n"))
            out.extend(self._live_fragments())
        self._cache = out
        self._live_snapshot = self.live
        self._measure(out)
        return out

    def snapshot(self) -> Tuple[List[Pair], int]:
        """一次取出「排版结果 + 行数」，两者必须来自同一次排版。

        流式输出时工作线程随时会往里加内容，先拿片段再问行数会拿到两次不同排版的结果，
        行号可能落到 prompt_toolkit 不认识的索引上。
        """
        fragments = self.fragments()
        return fragments, self._line_count

    def _measure(self, fragments: List[Pair]) -> None:
        """数逻辑行数和折行后的真实行数。

        两条规则都跟 prompt_toolkit 对齐，否则滚动位置会差一行：
        - `split_lines()` 在结尾换行之后还会吐一个空行（所以行数 = 换行数 + 1）；
        - 折行按字符硬折，超宽就换行，占两列的汉字不会拆开。
        """
        width = max(1, self.width)
        newlines = 0
        rows = 0
        current = 0
        for _style, text in fragments:
            if text == "\n":
                newlines += 1
                rows += max(1, math.ceil(current / width))
                current = 0
                continue
            current += get_cwidth(text)
        rows += max(1, math.ceil(current / width))  # 最后一行（可能是空行，照样占一行）
        self._line_count = newlines + 1
        self._content_height = rows

    def _live_cache_ok(self) -> bool:
        return self._live_snapshot == self.live

    def _live_fragments(self) -> List[Pair]:
        lines = wrap(self.live, self.width - 4)
        lines[-1] = lines[-1] + LIVE_CURSOR
        out: List[Pair] = []
        for line in lines:
            out.append(("class:ui.gutter", "  "))
            out.append(("class:ui.live", line))
            out.append(("", "\n"))
        out.pop()
        return out

    def text(self) -> str:
        """纯文本视图，测试和「复制全文」用。"""
        chunks: List[str] = []
        for style, text in self.fragments():
            chunks.append("\n" if style == "\n" or text == "\n" else text)
        return "".join(chunks)

    # -- 内部 ---------------------------------------------------------

    def _push(self, block: Block) -> None:
        self.blocks.append(block)
        self._cache = None
