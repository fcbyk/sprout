from __future__ import annotations

import json

from sprout.tools import execute_tool_call
from tests.conftest import tool_call


def search(root, **kwargs):
    payload = json.dumps({"path": str(root), **kwargs})
    return execute_tool_call(tool_call("grep", payload))


def test_finds_hits_across_files_with_line_numbers(tmpdir):
    (tmpdir / "a.py").write_text("x = 1\ndef run_turn():\n    pass\n", encoding="utf-8")
    (tmpdir / "b.py").write_text("# nothing\ndef run_turn():\n    pass\n", encoding="utf-8")

    result = search(tmpdir, pattern=r"def run_turn")
    assert result.ok is True
    assert "2 处命中，来自 2 个文件" in result.observation
    assert "a.py:2: def run_turn():" in result.observation
    assert "b.py:2: def run_turn():" in result.observation


def test_no_match_says_so_instead_of_empty_output(tmpdir):
    (tmpdir / "a.py").write_text("hello\n", encoding="utf-8")

    result = search(tmpdir, pattern="zzz")
    assert result.ok is True
    assert "没有匹配" in result.observation


def test_invalid_regex_is_an_error_not_a_crash(tmpdir):
    result = search(tmpdir, pattern="(unclosed")
    assert result.ok is False
    assert "正则表达式无效" in result.observation


def test_gitignore_is_respected(tmpdir):
    (tmpdir / ".gitignore").write_text("secret.txt\nlogs/\n", encoding="utf-8")
    (tmpdir / "visible.txt").write_text("token\n", encoding="utf-8")
    (tmpdir / "secret.txt").write_text("token\n", encoding="utf-8")
    (tmpdir / "logs").mkdir()
    (tmpdir / "logs" / "app.log").write_text("token\n", encoding="utf-8")

    result = search(tmpdir, pattern="token")
    assert "1 处命中" in result.observation
    assert "secret" not in result.observation
    assert "app.log" not in result.observation


def test_binary_files_are_skipped(tmpdir):
    (tmpdir / "blob.bin").write_bytes(b"\x00\x01token\x00")
    (tmpdir / "a.txt").write_text("token\n", encoding="utf-8")

    result = search(tmpdir, pattern="token")
    assert "1 处命中" in result.observation
    assert "blob.bin" not in result.observation


def test_hidden_directories_are_skipped(tmpdir):
    (tmpdir / ".git").mkdir()
    (tmpdir / ".git" / "config").write_text("token\n", encoding="utf-8")
    (tmpdir / "a.txt").write_text("token\n", encoding="utf-8")

    result = search(tmpdir, pattern="token")
    assert "1 处命中" in result.observation


def test_glob_filters_by_filename(tmpdir):
    (tmpdir / "a.py").write_text("token\n", encoding="utf-8")
    (tmpdir / "a.md").write_text("token\n", encoding="utf-8")

    result = search(tmpdir, pattern="token", glob="*.py")
    assert "1 处命中" in result.observation
    assert "a.md" not in result.observation


def test_max_results_stops_early_and_explains(tmpdir):
    (tmpdir / "many.txt").write_text("\n".join("token" for _ in range(50)), encoding="utf-8")

    result = search(tmpdir, pattern="token", max_results=5)
    assert "5 处命中" in result.observation
    assert "上限" in result.observation


def test_ignore_case(tmpdir):
    (tmpdir / "a.txt").write_text("Token\n", encoding="utf-8")

    assert "没有匹配" in search(tmpdir, pattern="token").observation
    assert "1 处命中" in search(tmpdir, pattern="token", ignore_case=True).observation


def test_single_file_target(tmpdir):
    path = tmpdir / "a.py"
    path.write_text("token\n", encoding="utf-8")

    result = execute_tool_call(tool_call("grep", json.dumps({"pattern": "token", "path": str(path)})))
    assert "1 处命中" in result.observation
    assert "a.py:1: token" in result.observation


def test_missing_path_is_an_error(tmpdir):
    result = search(tmpdir / "nope", pattern="x")
    assert result.ok is False
    assert "路径不存在" in result.observation
