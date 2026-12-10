from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from .config import SESSIONS_DIR

JsonDict = Dict[str, Any]


def new_session_path() -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return SESSIONS_DIR / f"{stamp}.jsonl"


class Transcript:
    """把每个回填给模型的消息按行写盘。没有 trace 的 agent 调试就是玄学。"""

    def __init__(self, path: Path | None = None):
        self.path = path or new_session_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {"type": "session", "started_at": datetime.now().isoformat(timespec="seconds")},
                    ensure_ascii=False,
                )
                + "\n"
            )

    def append(self, record: JsonDict) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def message(self, message: JsonDict) -> None:
        self.append({"type": "message", **message})
