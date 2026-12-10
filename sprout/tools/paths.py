"""文件系统的底层原语：解析路径、识别二进制、解码、读 .gitignore。

工具本身只负责「把结果排版成模型能读的字符串」，脏活都收在这里，
因为 read_file 和 grep 需要完全一致的文件判断口径 —— 两处各写一份，
迟早会出现「读得出来但搜不到」这种诡异行为。
"""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import List, Optional, Tuple

# 遍历时直接剪掉的目录：几乎不可能是用户想搜的代码
IGNORED_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", ".idea", ".vscode",
        "node_modules", "__pycache__", "site-packages",
        ".venv", "venv", "env", ".tox",
        ".mypy_cache", ".pytest_cache", ".ruff_cache",
        "dist", "build", ".byk_deps",
    }
)

SNIFF_BYTES = 8192

# 控制字符（0-8、14-31）。用 translate 一次删干净再比长度，是 C 里的一趟扫描；
# 原先逐字节跑 Python 循环，grep 对 5000 个文件就是 4000 万次迭代。
_CONTROL_BYTES = bytes(b for b in range(256) if b < 9 or 13 < b < 32)


def resolve(path: Optional[str]) -> Path:
    return Path(path or ".").expanduser()


def display(path: Path) -> str:
    """尽量给相对 cwd 的路径：省 token，也更像人话。"""
    try:
        text = str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)
    return text or "."


def looks_binary(data: bytes) -> bool:
    """NUL 字节是铁证；控制字符占比过高是旁证（图片、压缩包的常见特征）。"""
    if not data:
        return False
    sample = data[:SNIFF_BYTES]
    if b"\x00" in sample:
        return True
    control = len(sample) - len(sample.translate(None, _CONTROL_BYTES))
    return control > len(sample) * 0.15


def decode(data: bytes) -> Tuple[str, str]:
    """返回（文本，编码名）。

    顺序是 utf-8 → gb18030 → 带替换的 utf-8。加 gb18030 是因为中文旧文件
    大量是 GBK 编码，直接按 utf-8 读会整篇炸成乱码；而 gb18030 几乎不会失败，
    所以它排在最后一道「严格解码」的位置，兜不住的才走有损替换。
    """
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding), "utf-8" if encoding == "utf-8-sig" else encoding
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8(有损)"


def load_ignore(root: Path) -> List[Tuple[str, bool]]:
    """读 root/.gitignore，返回 (模式, 是否只匹配目录)。

    只实现最常用的子集：注释、目录尾斜杠、按 basename 或相对路径匹配。
    反选（!）和嵌套 .gitignore 不处理 —— 宁可少忽略几个文件，
    也不要错误地把用户要的文件藏起来。
    """
    try:
        text = (root / ".gitignore").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    patterns: List[Tuple[str, bool]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("!"):
            continue
        dir_only = line.endswith("/")
        line = line.strip("/")
        if line:
            patterns.append((line, dir_only))
    return patterns


def is_ignored(relative: str, is_dir: bool, patterns: List[Tuple[str, bool]]) -> bool:
    name = relative.rsplit("/", 1)[-1]
    for pattern, dir_only in patterns:
        if dir_only and not is_dir:
            continue
        target = relative if "/" in pattern else name
        if fnmatch.fnmatch(target, pattern):
            return True
    return False
