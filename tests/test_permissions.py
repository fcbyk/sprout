from __future__ import annotations

from sprout.permissions import PermissionManager
from sprout.tools import execute_tool_call, schemas
from tests.conftest import tool_call


def allow_write(tmpdir):
    """写工具默认只允许写当前目录，测试里用 allow_paths 把临时目录加进沙箱。"""
    return PermissionManager({"write": "allow", "allow_paths": [str(tmpdir)]})


def test_schema_exposes_write_tools():
    names = [schema["function"]["name"] for schema in schemas()]
    assert {"write_file", "edit_file", "delete_file", "run_command"} <= set(names)


def test_write_without_permission_manager_is_rejected(tmpdir):
    result = execute_tool_call(
        tool_call("write_file", f'{{"path": "{tmpdir / "a.txt"}", "content": "x"}}')
    )
    assert result.ok is False
    assert "权限" in result.observation
    assert not (tmpdir / "a.txt").exists()


def test_write_allowed_inside_sandbox(tmpdir):
    pm = allow_write(tmpdir)
    result = execute_tool_call(
        tool_call("write_file", f'{{"path": "{tmpdir / "a.txt"}", "content": "hello"}}'),
        pm,
    )
    assert result.ok is True
    assert (tmpdir / "a.txt").read_text(encoding="utf-8") == "hello"


def test_write_outside_sandbox_is_denied(tmpdir):
    pm = allow_write(tmpdir)
    outside = tmpdir / ".." / "outside.txt"
    result = execute_tool_call(
        tool_call("write_file", f'{{"path": "{outside}", "content": "x"}}'),
        pm,
    )
    assert result.ok is False
    assert "超出允许范围" in result.observation


def test_write_ask_without_callback_is_denied(tmpdir):
    pm = PermissionManager({"write": "ask", "allow_paths": [str(tmpdir)]})
    result = execute_tool_call(
        tool_call("write_file", f'{{"path": "{tmpdir / "a.txt"}", "content": "x"}}'),
        pm,
    )
    assert result.ok is False
    assert not (tmpdir / "a.txt").exists()


def test_edit_replaces_unique_occurrence(tmpdir):
    (tmpdir / "f.txt").write_text("aa\nbb\naa\n", encoding="utf-8")
    pm = allow_write(tmpdir)
    result = execute_tool_call(
        tool_call("edit_file", f'{{"path": "{tmpdir / "f.txt"}", "old_string": "bb", "new_string": "cc"}}'),
        pm,
    )
    assert result.ok is True
    assert (tmpdir / "f.txt").read_text(encoding="utf-8") == "aa\ncc\naa\n"


def test_edit_ambiguous_old_string_is_rejected(tmpdir):
    (tmpdir / "f.txt").write_text("aa\naa\n", encoding="utf-8")
    pm = allow_write(tmpdir)
    result = execute_tool_call(
        tool_call("edit_file", f'{{"path": "{tmpdir / "f.txt"}", "old_string": "aa", "new_string": "b"}}'),
        pm,
    )
    assert result.ok is False
    assert "2 次" in result.observation


def test_run_command_allow_mode_runs():
    pm = PermissionManager({"command": "allow"})
    result = execute_tool_call(
        tool_call("run_command", '{"command": "echo hi"}'),
        pm,
    )
    assert result.ok is True
    assert "hi" in result.observation


def test_run_command_deny_commands_wins_over_ask():
    pm = PermissionManager({"command": "ask", "deny_commands": ["rm"]}, ask=lambda d: True)
    result = execute_tool_call(
        tool_call("run_command", '{"command": "rm -rf /"}'),
        pm,
    )
    assert result.ok is False
    assert "deny_commands" in result.observation


def test_run_command_allow_commands_skips_ask():
    pm = PermissionManager({"command": "ask", "allow_commands": ["git"]})
    result = execute_tool_call(
        tool_call("run_command", '{"command": "git --version"}'),
        pm,
    )
    assert result.ok is True