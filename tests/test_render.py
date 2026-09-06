"""Post-generation editing: generate() attaches the .qmd as a ``source`` file and
render() re-runs Quarto on an edited .qmd without touching the LLM. ``_quarto_render``
is monkeypatched to a fake that writes the expected output file so the tests do not
depend on the ``quarto`` binary.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from open_notebook_creator_sdk import RenderRequest, SourceDoc
from test_generate import _request

import textbook_creator
from textbook_creator import TextbookCreator

EDITED_QMD = (
    '---\ntitle: "Edited Book"\nformat:\n  html:\n    embed-resources: true\n---\n\n'
    "# Introduction\n\nHand-edited chapter.\n"
)


def _fake_quarto(rendered: list[str], fail: set[str] | None = None):
    """Fake ``_quarto_render``: records calls and writes ``textbook.<fmt>``."""

    async def fake(output_dir: Path, fmt: str) -> None:
        assert (output_dir / "textbook.qmd").exists()
        rendered.append(fmt)
        if fail and fmt in fail:
            raise RuntimeError(f"boom {fmt}")
        (output_dir / f"textbook.{fmt}").write_text(f"<{fmt}>", encoding="utf-8")

    return fake


def _render_request(output_dir: str, sources: list[SourceDoc], formats: list[str]) -> RenderRequest:
    return RenderRequest(
        sources=sources,
        config={"num_chapters": 2, "audience": "undergraduate", "formats": formats},
        data={
            "title": "Test Book",
            "subtitle": "A subtitle",
            "chapters": [{"title": "Introduction", "summary": "Sets the stage."}],
            "formats": ["html"],
        },
        output_dir=output_dir,
        artifact_id="artifact-test-1",
    )


def test_manifest_declares_editable_source():
    assert TextbookCreator().manifest.editable_source is True


@pytest.mark.asyncio
async def test_generate_attaches_qmd_as_source(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(textbook_creator, "_quarto_render", _fake_quarto(calls))
    with tempfile.TemporaryDirectory() as d:
        result = await TextbookCreator().generate(_request(d, ["html", "epub"]))
        assert result.status == "SUCCESS", (result.user_message, result.errors)
        sources = [f for f in result.files if f.role == "source"]
        assert len(sources) == 1
        src = sources[0]
        assert src.filename == "textbook.qmd" and src.path == "textbook.qmd"
        assert src.content_type == "text/markdown"
        assert (Path(d) / src.path).exists()
        outputs = [f for f in result.files if f.role == "output"]
        assert [f.filename for f in outputs] == ["textbook.html", "textbook.epub"]
        # Outputs come first, HTML first among them; the source trails.
        assert result.files[0].content_type == "text/html"
        assert result.files[-1].role == "source"


@pytest.mark.asyncio
async def test_render_rerenders_edited_qmd(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(textbook_creator, "_quarto_render", _fake_quarto(calls))
    with tempfile.TemporaryDirectory() as d:
        req = _render_request(
            d,
            [SourceDoc(filename="textbook.qmd", content_type="text/markdown", content=EDITED_QMD)],
            ["html", "pdf"],
        )
        result = await TextbookCreator().render(req)
        assert result.status == "SUCCESS", (result.user_message, result.errors)
        assert result.schema_id == "textbook.v1"
        assert calls == ["html", "pdf"]
        # The edited source was what got rendered.
        assert (Path(d) / "textbook.qmd").read_text(encoding="utf-8") == EDITED_QMD
        outputs = [f for f in result.files if f.role == "output"]
        assert [f.filename for f in outputs] == ["textbook.html", "textbook.pdf"]
        assert result.files[0].content_type == "text/html"
        sources = [f for f in result.files if f.role == "source"]
        assert [f.filename for f in sources] == ["textbook.qmd"]
        # data: formats reflect this render; everything else carried forward.
        assert result.data["formats"] == ["html", "pdf"]
        assert result.data["title"] == "Test Book"
        assert result.data["subtitle"] == "A subtitle"
        assert result.data["chapters"][0]["title"] == "Introduction"


@pytest.mark.asyncio
async def test_render_partial_when_one_format_fails(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(textbook_creator, "_quarto_render", _fake_quarto(calls, fail={"pdf"}))
    with tempfile.TemporaryDirectory() as d:
        req = _render_request(
            d,
            [SourceDoc(filename="textbook.qmd", content_type="text/markdown", content=EDITED_QMD)],
            ["html", "pdf"],
        )
        result = await TextbookCreator().render(req)
        assert result.status == "PARTIAL"
        assert result.data["formats"] == ["html"]
        assert any(e.phase == "render" and "pdf" in e.message for e in result.errors)
        assert [f.filename for f in result.files if f.role == "output"] == ["textbook.html"]
        assert [f.filename for f in result.files if f.role == "source"] == ["textbook.qmd"]


@pytest.mark.asyncio
async def test_render_without_qmd_source_is_failure(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(textbook_creator, "_quarto_render", _fake_quarto(calls))
    with tempfile.TemporaryDirectory() as d:
        req = _render_request(
            d,
            [SourceDoc(filename="other.md", content_type="text/markdown", content="# nope")],
            ["html"],
        )
        result = await TextbookCreator().render(req)
        assert result.status == "FAILURE"
        assert result.errors[0].phase == "render"
        assert "textbook.qmd" in result.errors[0].message
        assert calls == []


@pytest.mark.asyncio
async def test_render_when_quarto_missing_is_failure(monkeypatch):
    async def missing(_output_dir: Path, _fmt: str) -> None:
        raise FileNotFoundError("quarto")

    monkeypatch.setattr(textbook_creator, "_quarto_render", missing)
    with tempfile.TemporaryDirectory() as d:
        req = _render_request(
            d,
            [SourceDoc(filename="textbook.qmd", content_type="text/markdown", content=EDITED_QMD)],
            ["html", "pdf"],
        )
        result = await TextbookCreator().render(req)
        assert result.status == "FAILURE"
        assert result.errors[0].message == "quarto not installed"
