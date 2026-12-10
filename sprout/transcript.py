from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .config import SESSIONS_DIR
from .messages import WIRE_FIELDS

JsonDict = Dict[str, Any]

# WIRE_FIELDS 直接复用 messages 那份：落盘和回填必须是同一套字段白名单，
# 各写一份迟早会漂移成「磁盘上读得出、发给服务端却被拒」。

TITLE_LIMIT = 48


class SessionNotFound(LookupError):
    """按名字找不到会话。"""


class AmbiguousSession(LookupError):
    """前缀匹配到多个会话，得让用户写得更长一点。"""

    def __init__(self, ref: str, matches: List[Path]):
        self.ref = ref
        self.matches = matches
        super().__init__(f"{ref} 匹配到 {len(matches)} 个会话")


def new_session_path() -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = SESSIONS_DIR / f"{stamp}.jsonl"
    suffix = 1
    while path.exists():  # 同一秒内连开两个会话
        path = SESSIONS_DIR / f"{stamp}-{suffix}.jsonl"
        suffix += 1
    return path


class Transcript:
    """把每个回填给模型的消息按行写盘。没有 trace 的 agent 调试就是玄学。

    懒创建：第一条消息到达时才写 session 头。聊两句就退出的空会话不该在磁盘上留下
    一个几十字节的空壳，恢复列表里全是它。
    """

    def __init__(self, path: Path | None = None):
        self.path = path or new_session_path()
        # 复用已有文件时 session 头已经在了，不能再写一次
        self._started = self.path.is_file() and self.path.stat().st_size > 0

    def _ensure_header(self) -> None:
        if self._started:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        header = {
            "type": "session",
            "id": self.path.stem,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "cwd": str(Path.cwd()),
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(header, ensure_ascii=False) + "\n")
        self._started = True

    def append(self, record: JsonDict) -> None:
        self._ensure_header()
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def message(self, message: JsonDict) -> None:
        clean = {k: v for k, v in message.items() if k in WIRE_FIELDS and v is not None}
        self.append({"type": "message", **clean})


def _records(path: Path) -> Iterable[JsonDict]:
    """逐行读会话文件。

    不能用 read_text() 一次性读进来：会话写长之后单文件可以到几 MB，
    而 `sprout -r` 要扫过 sessions 目录里的每一个文件，全量读一遍内存会被顶满。
    """
    try:
        handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # 写到一半断电的行，跳过就好
            if isinstance(record, dict):
                yield record


def sanitize(messages: List[JsonDict]) -> List[JsonDict]:
    """把回放出来的消息修成服务端一定接受的序列。

    run_turn 的回滚只回滚内存（del messages[step_mark:]），transcript 早就落盘了。
    所以被打断或报错的会话，文件里可能留下「有 tool_calls 但没有对应 tool 消息」的
    assistant —— 原样回放会让 OpenAI 兼容端点直接 400。这里从前往后扫，遇到不完整
    的工具调用簇就整簇丢掉，顺带丢掉没有 assistant 认领的孤儿 tool 消息。
    """
    out: List[JsonDict] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        role = message.get("role")

        if role == "assistant" and message.get("tool_calls"):
            wanted = [call.get("id") for call in message["tool_calls"]]
            cursor = index + 1
            answers: Dict[str, JsonDict] = {}
            while cursor < len(messages) and messages[cursor].get("role") == "tool":
                answers[messages[cursor].get("tool_call_id")] = messages[cursor]
                cursor += 1
            if all(call_id in answers for call_id in wanted):
                out.append(message)
                # 按 tool_calls 的顺序回填，保证 id 对得上
                out.extend(answers[call_id] for call_id in wanted)
            index = cursor
            continue

        if role == "tool":  # 前面没有 assistant 认领的孤儿
            index += 1
            continue

        out.append(message)
        index += 1

    return out


def load_messages(path: Path) -> List[JsonDict]:
    """回放一个会话文件，得到可以直接喂给模型的 messages（不含 system）。"""
    messages: List[JsonDict] = []
    for record in _records(path):
        if record.get("type") != "message":
            continue
        clean = {k: record[k] for k in WIRE_FIELDS if record.get(k) is not None}
        if clean.get("role"):
            messages.append(clean)
    return sanitize(messages)


def read_header(path: Path) -> JsonDict:
    """读 session 头。旧版本没有头，返回空 dict。"""
    for record in _records(path):
        if record.get("type") == "session":
            return record
        break
    return {}


def _title(content: Any) -> str:
    text = " ".join(str(content or "").split())
    if not text:
        return "(无标题)"
    return text if len(text) <= TITLE_LIMIT else text[: TITLE_LIMIT - 1] + "…"


def _stamp_from_name(path: Path) -> str:
    try:
        return datetime.strptime(path.stem[:15], "%Y%m%d-%H%M%S").isoformat(timespec="seconds")
    except ValueError:
        return ""


@dataclass(frozen=True)
class SessionInfo:
    path: Path
    id: str
    started_at: str
    title: str
    turns: int
    messages: int
    cwd: Optional[str] = None

    @property
    def when(self) -> str:
        try:
            return datetime.fromisoformat(self.started_at).strftime("%m-%d %H:%M")
        except (TypeError, ValueError):
            return "-"


def describe(path: Path) -> Optional[SessionInfo]:
    """把一个会话文件读成列表条目。没聊成的会话返回 None。

    单遍扫描：只在遍历过程中累计要展示的字段，不把整份记录摊成几个列表 ——
    原先是 list() 之后再筛三遍，长会话的峰值内存是文件大小的好几倍。
    """
    header: JsonDict = {}
    title: Optional[str] = None
    user_turns = 0
    messages = 0
    answered = False

    for index, record in enumerate(_records(path)):
        if index == 0 and record.get("type") == "session":
            header = record
            continue
        if record.get("type") != "message":
            continue

        messages += 1
        role = record.get("role")
        if role == "user":
            user_turns += 1
            if title is None:
                title = _title(record.get("content"))
        elif role == "assistant":
            answered = True

    # 只有提问没有回答（报错、或者刚打一行就退出）的会话没有恢复价值
    if not user_turns or not answered:
        return None

    return SessionInfo(
        path=path,
        id=str(header.get("id") or path.stem),
        started_at=str(header.get("started_at") or _stamp_from_name(path)),
        title=title or "(无标题)",
        turns=user_turns,
        messages=messages,
        cwd=header.get("cwd"),
    )


def _session_files() -> List[Path]:
    if not SESSIONS_DIR.is_dir():
        return []
    return sorted(SESSIONS_DIR.glob("*.jsonl"), reverse=True)


def list_sessions(limit: int | None = None) -> List[SessionInfo]:
    """可恢复的会话，最新的在前。"""
    found = [info for info in (describe(path) for path in _session_files()) if info]
    found.sort(key=lambda info: (info.started_at, info.id), reverse=True)
    return found if limit is None else found[:limit]


def latest_session() -> Optional[SessionInfo]:
    found = list_sessions(limit=1)
    return found[0] if found else None


def find_session(ref: str) -> Path:
    """按路径 / 完整 id / 后缀片段定位会话。"""
    direct = Path(ref).expanduser()
    if direct.suffix == ".jsonl" and direct.is_file():
        return direct

    files = _session_files()
    exact = [path for path in files if path.stem == ref]
    if exact:
        return exact[0]

    key = ref.lower()
    partial = [path for path in files if key in path.stem.lower()]
    if len(partial) == 1:
        return partial[0]
    if not partial:
        raise SessionNotFound(ref)
    raise AmbiguousSession(ref, partial)
