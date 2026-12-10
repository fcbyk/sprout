from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

from .textutil import clip, pad
from .transcript import SessionInfo, Transcript, load_messages

RECAP_LIMIT = 4  # 恢复会话时回显几行上文
PICKER_LIMIT = 10


def open_session(
    system_prompt: str, path: Optional[Path] = None
) -> Tuple[List[dict], Transcript, List[dict]]:
    """组装一份可用的对话状态。path 为空就是新会话。

    system prompt 一律按当前配置现拼，不从文件里恢复 —— model / rich / stream
    可能早就改了，旧 prompt 会让这轮的行为跟设置面板对不上。
    """
    if path is None:
        return [{"role": "system", "content": system_prompt}], Transcript(), []

    replayed = load_messages(path)
    messages = [{"role": "system", "content": system_prompt}, *replayed]
    return messages, Transcript(path), replayed


def one_line(text: str, width: int = 96) -> str:
    return clip(text, width)


def session_rows(sessions: List[SessionInfo], current: Optional[Path] = None) -> List[str]:
    """会话列表的等宽文本版本（TUI 用）。

    标记列单独占一列：当前会话打一个箭头，扫描时不用逐个读 id 去对。
    """
    rows = [pad("   #", 4) + pad("时间", 12) + pad("轮次", 8) + "摘要"]
    for index, info in enumerate(sessions, start=1):
        mark = "→" if current and info.path == current else " "
        rows.append(
            f" {mark}" + pad(f"{index:>2}", 3) + pad(info.when, 12)
            + pad(f"{info.turns:>2} 轮", 8) + clip(info.title, 60)
        )
    return rows
