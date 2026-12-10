"""工具权限与沙箱：决定一次工具调用能不能执行。

设计目标不是做一个生产级的安全边界，而是把「允许 / 拒绝 / 询问」这条最小链路
亲手走一遍，正好接上写工具与命令工具带来的新风险面。三个原则：

1. 只读永远放行：读工具的观察值不会改变磁盘，保持原来的零摩擦。
2. 写工具先过路径沙箱：写操作被限定在当前目录和显式配置的 allow_paths 里，
   越界直接拒绝，不问。
3. 命令工具走名单：deny_commands 命中的一律拒绝，allow_commands 命中的直接放行，
   两者都不命中的才落到「询问」。

「询问」需要调用方给一个 ask 回调（返回 True 表示用户放行）。没有回调的环境
（单测、无头脚本）默认拒绝 —— 宁可不让它做，也不能静默放行。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

JsonDict = dict

# 工具权限类别。ToolSpec.permission 用这些字符串标记自己属于哪一类。
READ = "read"
WRITE = "write"
COMMAND = "command"

DEFAULT_PERMISSIONS = {
    "write": "ask",
    "command": "ask",
    "allow_paths": [],
    "allow_commands": [],
    "deny_commands": [],
}

# 模式只认这三个词，其余（含大小写/空白）一律当成 ask，倾向更保守。
_MODES = ("allow", "deny", "ask")


@dataclass(frozen=True)
class PermissionResult:
    """一次权限裁决的结果。allowed 为 False 时 reason 是回填给模型的解释。"""

    allowed: bool
    reason: str = ""


def _normalize_mode(value) -> str:
    mode = str(value or "ask").strip().lower()
    return mode if mode in _MODES else "ask"


class PermissionManager:
    """按类别对工具调用做裁决。

    config 是配置里的 permissions 段（可能为空或部分缺失），缺的键用
    DEFAULT_PERMISSIONS 补。ask 是可选的用户确认回调。
    """

    def __init__(
        self,
        config: Optional[dict] = None,
        ask: Optional[Callable[[str], bool]] = None,
    ) -> None:
        perms = dict(DEFAULT_PERMISSIONS)
        if config:
            perms.update(config)

        self.ask = ask
        self.write_mode = _normalize_mode(perms.get("write"))
        self.command_mode = _normalize_mode(perms.get("command"))
        self.allow_commands = [str(c).strip() for c in (perms.get("allow_commands") or []) if str(c).strip()]
        self.deny_commands = [str(c).strip() for c in (perms.get("deny_commands") or []) if str(c).strip()]

        # 写操作的沙箱根：当前目录 + 显式配置的额外目录。相对路径也在这里折算成绝对路径，
        # 免得模型用 ../ 逃出当前目录。
        roots = [Path.cwd()]
        for raw in perms.get("allow_paths") or []:
            roots.append(Path(raw).expanduser().resolve())
        self.roots = roots

    def resolve(
        self, category: str, args: JsonDict, description: str = ""
    ) -> PermissionResult:
        """裁决一次工具调用。返回 PermissionResult。

        只有 WRITE / COMMAND 会走到这里；READ 由 execute_tool_call 直接短路放行。
        """
        decision, reason = self._decide(category, args)
        if decision == "allow":
            return PermissionResult(True)
        if decision == "deny":
            return PermissionResult(False, reason)

        # 剩下的就是「询问」。没有回调就拒绝：无界面环境宁可少做，也不能静默放行。
        if self.ask is None:
            return PermissionResult(False, "需要授权，但当前环境没有交互确认能力")
        if self.ask(description):
            return PermissionResult(True)
        return PermissionResult(False, "用户拒绝了该操作")

    def _decide(self, category: str, args: JsonDict) -> tuple[str, str]:
        if category == WRITE:
            return self._decide_write(args)
        if category == COMMAND:
            return self._decide_command(args)
        return "deny", f"未知的权限类别 {category!r}"

    def _decide_write(self, args: JsonDict) -> tuple[str, str]:
        raw = args.get("path")
        if not raw:
            return "deny", "写操作缺少 path"

        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        path = path.resolve()

        inside = any(path == root or path.is_relative_to(root) for root in self.roots)
        if not inside:
            return "deny", f"路径 {path} 超出允许范围（当前目录与 allow_paths）"
        return self.write_mode, ""

    def _decide_command(self, args: JsonDict) -> tuple[str, str]:
        command = str(args.get("command") or "").strip()
        if not command:
            return "deny", "命令为空"

        for pattern in self.deny_commands:
            if command.startswith(pattern):
                return "deny", f"命令命中 deny_commands：{pattern}"
        for pattern in self.allow_commands:
            if command.startswith(pattern):
                return "allow", ""
        return self.command_mode, ""