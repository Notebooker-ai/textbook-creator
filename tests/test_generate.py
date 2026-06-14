"""End-to-end generate() test with a fake LLM. The Quarto render is exercised for
real when the `quarto` binary is available; otherwise we still assert the .qmd was
assembled and sanitized and that the creator fails gracefully.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest
from open_notebook_creator_sdk import ContentBundle, CreationRequest, ModelRole

from textbook_creator import TextbookCreator

HAS_QUARTO = shutil.which("quarto") is not None


class _FakeLLM:
    def __init__(self, content: str):
        self._content = content

    async def ainvoke(self, _prompt):
        return type("Resp", (), {"content": self._content})()


class _FakeRole(ModelRole):
    """A ModelRole subclass that returns canned LLM responses (no provider calls)."""

    def create_language(self, **kwargs):
        if "structured" in kwargs:  # outline call
            return _FakeLLM(
                json.dumps(
                    {
                        "title": "Test Book",
                        "subtitle": "A subtitle",
                        "chapters": [
                            {"title": "Introduction", "summary": "Sets the stage."},
                            {"title": "Going Deeper", "summary": "Builds on it."},
                        ],
                    }
                )
            )
        # chapter call: includes an emoji and a long fill-in-the-blank to verify
        # the sanitizer runs before the markdown reaches the .qmd.
        return _FakeLLM(
            "## A Section\n\nSome **content** 🎉 with a blank ____________________ here.\n"
        )


def _request(output_dir: str, formats: list[str]) -> CreationRequest:
    return CreationRequest(
        content=ContentBundle(text="Photosynthesis converts light to chemical energy.", token_count=8),
        config={"num_chapters": 2, "audience": "undergraduate", "formats": formats},
        models={"text": _FakeRole(provider="fake", model="fake")},
        output_dir=output_dir,
        artifact_id="artifact-test-1",
    )


@pytest.mark.asyncio
async def test_assembles_and_sanitizes_qmd():
    with tempfile.TemporaryDirectory() as d:
        await TextbookCreator().generate(_request(d, ["html"]))
        qmd = (Path(d) / "textbook.qmd").read_text(encoding="utf-8")
        # outline title + both chapters present as level-1 headers
        assert "# Introduction" in qmd and "# Going Deeper" in qmd
        assert "pdf-engine: tectonic" not in qmd  # pdf not requested -> not declared
        # sanitizer applied: no emoji, blank run collapsed to 10 underscores
        assert "🎉" not in qmd
        assert "____________________" not in qmd
        assert "__________" in qmd


@pytest.mark.skipif(not HAS_QUARTO, reason="quarto not installed")
@pytest.mark.asyncio
async def test_renders_html_and_epub():
    with tempfile.TemporaryDirectory() as d:
        result = await TextbookCreator().generate(_request(d, ["html", "epub"]))
        assert result.status == "SUCCESS", (result.user_message, result.errors)
        assert result.schema_id == "textbook.v1"
        assert set(result.data["formats"]) == {"html", "epub"}
        assert (Path(d) / "textbook.html").stat().st_size > 0
        assert (Path(d) / "textbook.epub").stat().st_size > 0
        # HTML file is listed first for inline preview.
        assert result.files[0].content_type == "text/html"
