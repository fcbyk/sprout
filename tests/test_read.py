from __future__ import annotations

import json

from sprout.tools import execute_tool_call
from sprout.tools.fs import MAX_LINE_CHARS
from tests.conftest import tool_call


def read(path, **kwargs):
    return execute_tool_call(tool_call("read_file", json.dumps({"path": str(path), **kwargs})))


def lines_of(observation):
    """把 '   1\\t内容' 拆回 [(行号, 内容)]，顺便验证行号格式没跑偏。"""
    out = []
    for line in observation.splitlines():
        number, tab, content = line.partition("\t")
        if tab:
            out.append((int(number.strip()), content))
    return out


def test_reads_with_line_numbers(tmpdir):
    path = tmpdir / "a.py"
    path.write_text("first\nsecond\nthird\n", encoding="utf-8")

    result = read(path)
    assert result.ok is True
    assert "共 3 行" in result.observation
    assert lines_of(result.observation) == [(1, "first"), (2, "second"), (3, "third")]


def test_long_file_pages_and_says_what_is_left(tmpdir):
    path = tmpdir / "big.txt"
    path.write_text("\n".join(f"line {i}" for i in range(1, 251)), encoding="utf-8")

    result = read(path)
    assert "本次第 1–200 行" in result.observation
    assert "还有 50 行，用 offset=201 继续" in result.observation
    assert len(lines_of(result.observation)) == 200


def test_offset_reads_the_tail(tmpdir):
    path = tmpdir / "big.txt"
    path.write_text("\n".join(f"line {i}" for i in range(1, 251)), encoding="utf-8")

    result = read(path, offset=201)
    parsed = lines_of(result.observation)
    assert parsed[0] == (201, "line 201")
    assert len(parsed) == 50
    assert "还有" not in result.observation


def test_offset_past_the_end_is_reported_not_crashed(tmpdir):
    path = tmpdir / "a.txt"
    path.write_text("a\nb\n", encoding="utf-8")

    result = read(path, offset=99)
    assert result.ok is True
    assert "只有 2 行" in result.observation
    assert "超出范围" in result.observation


def test_char_budget_stops_before_the_line_limit(tmpdir):
    # 400 行 × 200 字符，远超读取预算，应该按字符而不是按行停下
    path = tmpdir / "wide.txt"
    path.write_text("\n".join("y" * 200 for _ in range(400)), encoding="utf-8")

    result = read(path)
    parsed = lines_of(result.observation)
    assert 0 < len(parsed) < 200
    assert "offset=" in result.observation


def test_missing_file(tmpdir):
    result = read(tmpdir / "nope.txt")
    assert result.ok is False
    assert "文件不存在" in result.observation


def test_directory_is_rejected_with_a_hint(tmpdir):
    result = read(tmpdir)
    assert result.ok is False
    assert "是目录" in result.observation
    assert "list_files" in result.observation


def test_binary_file_is_not_dumped(tmpdir):
    path = tmpdir / "blob.bin"
    path.write_bytes(b"\x00\x01\x02binary\x00stuff")

    result = read(path)
    assert result.ok is True
    assert "二进制文件" in result.observation


def test_empty_file(tmpdir):
    path = tmpdir / "empty.txt"
    path.write_text("", encoding="utf-8")
    assert "空文件" in read(path).observation


def test_overlong_line_is_clipped_not_swallowed(tmpdir):
    path = tmpdir / "min.js"
    path.write_text("x" * (MAX_LINE_CHARS + 500), encoding="utf-8")

    result = read(path)
    assert "已截断" in result.observation
    assert len(result.observation) < MAX_LINE_CHARS + 200


def test_gbk_file_is_decoded_not_mangled(tmpdir):
    path = tmpdir / "gbk.txt"
    path.write_bytes("中文内容\n第二行\n".encode("gbk"))

    result = read(path)
    assert "中文内容" in result.observation
    assert "gb18030" in result.observation


def test_invalid_offset_is_an_error(tmpdir):
    path = tmpdir / "a.txt"
    path.write_text("a\n", encoding="utf-8")

    result = read(path, offset=0)
    assert result.ok is False
    assert "offset" in result.observation
