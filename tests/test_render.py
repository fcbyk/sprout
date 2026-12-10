from __future__ import annotations

from sprout.render import MarkdownRenderer, PlainTurnRenderer, RichTurnRenderer


def test_abort_stops_spinner_and_drops_partial_markdown():
    md = MarkdownRenderer()
    md.feed("## 半截标题\n正文还没说完")
    assert md.buffer

    md.abort()

    assert md.status is None
    assert md.buffer == ""
    assert md.block_lines == []
    assert md.state == "NORMAL"


def test_abort_resets_an_unclosed_code_fence():
    md = MarkdownRenderer()
    md.feed("```python\nprint(1)\n")
    assert md.state == "CODE"

    md.abort()

    assert md.state == "NORMAL"


def test_plain_abort_closes_the_open_line():
    renderer = PlainTurnRenderer()
    renderer.on_text("半句话")
    assert renderer._open is True

    renderer.abort()

    assert renderer._open is False


def test_text_after_abort_does_not_continue_the_partial_line(capsys):
    renderer = RichTurnRenderer()
    renderer.on_text("旧的一段没说完")
    renderer.abort()

    renderer.on_text("新的一段\n")
    renderer.on_step_end(1)

    output = capsys.readouterr().out
    assert "新的一段" in output
    assert "旧的一段" not in output
