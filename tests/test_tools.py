from __future__ import annotations

from sprout.tools import execute_tool_call, schemas
from tests.conftest import tool_call


def test_schema_exposes_registered_tools():
    names = [schema["function"]["name"] for schema in schemas()]
    assert "list_files" in names


def test_list_files_outputs_names(tmpdir):
    (tmpdir / "a.txt").write_text("x")
    (tmpdir / "sub").mkdir()

    result = execute_tool_call(tool_call("list_files", f'{{"path": "{tmpdir}"}}'))
    assert result.ok is True
    assert "a.txt" in result.observation
    assert "sub/" in result.observation


def test_unknown_tool_is_rejected_not_executed():
    result = execute_tool_call(tool_call("delete_everything", '{"path": "/"}'))
    assert result.ok is False
    assert result.observation.startswith("Error:")
    assert "delete_everything" in result.observation
    # 要告诉模型有哪些工具可用，它才有机会纠正
    assert "list_files" in result.observation


def test_broken_json_arguments():
    result = execute_tool_call(tool_call("list_files", '{"path": '))
    assert result.ok is False
    assert "JSON" in result.observation


def test_unknown_argument_is_rejected():
    result = execute_tool_call(tool_call("list_files", '{"pth": "."}'))
    assert result.ok is False
    assert "pth" in result.observation


def test_wrong_argument_type():
    result = execute_tool_call(tool_call("list_files", '{"path": 3}'))
    assert result.ok is False
    assert "string" in result.observation


def test_executor_exception_becomes_observation():
    result = execute_tool_call(tool_call("list_files", '{"path": "/definitely-not-here"}'))
    assert result.ok is False
    assert result.observation.startswith("Error: FileNotFoundError")


def test_long_output_is_truncated(tmpdir):
    # 200 项（list_files 上限内）但每项名字很长，总量超过 registry 的 8k 截断线
    for index in range(200):
        (tmpdir / (f"{'x' * 100}-{index:04d}.txt")).write_text("")
    result = execute_tool_call(tool_call("list_files", f'{{"path": "{tmpdir}"}}'))
    assert "已截断" in result.observation
    assert len(result.observation) < 8200
