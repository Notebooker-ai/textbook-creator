"""textbook-creator: an Open Notebook creator that turns notebook content into a
multi-chapter **textbook**, rendered by Quarto to a self-contained HTML page plus
downloadable PDF and EPUB (emitted as ``textbook.v1``).

The LLM writes an outline then one markdown chapter at a time; the chapters are
assembled into a single ``.qmd`` and handed to the ``quarto`` CLI. PDF uses the
``tectonic`` engine (a small, self-contained LaTeX toolchain) so no full TeX Live
install is needed. The HTML uses ``embed-resources`` so it is a single file the host
can serve/view inline.

The assembled ``.qmd`` is attached to the result as a ``source`` file so the host
can let users edit it and re-render (``render``) without another LLM pass.
"""

from __future__ import annotations

import asyncio
import json
import re
from importlib import resources
from pathlib import Path
from typing import ClassVar, List, Literal

from ai_prompter import Prompter
from loguru import logger
from open_notebook_creator_sdk import (
    BaseCreator,
    CreationError,
    CreationFile,
    CreationRequest,
    CreationResult,
    CreatorManifest,
    ModelRoleSpec,
    RenderRequest,
)
from open_notebook_creator_sdk.schemas import TextbookV1
from pydantic import BaseModel, Field

from .sanitize import sanitize_markdown

__version__ = "0.2.0"

_QMD_NAME = "textbook.qmd"
_QMD_STEM = "textbook"

# format key -> (file extension, MIME type, UI label)
_FORMAT_META: dict[str, tuple[str, str, str]] = {
    "html": ("html", "text/html", "HTML"),
    "pdf": ("pdf", "application/pdf", "PDF"),
    "epub": ("epub", "application/epub+zip", "EPUB"),
}

# quarto's first render can be slow (tectonic may fetch packages); cap per format.
_RENDER_TIMEOUT_S = 600


class TextbookConfig(BaseModel):
    """Per-generation config; its JSON Schema drives the host's generate form."""

    num_chapters: int = Field(default=6, ge=1, le=20, description="Number of chapters")
    audience: Literal["high_school", "undergraduate", "graduate", "general"] = Field(
        default="undergraduate", description="Reading level / target audience"
    )
    include_exercises: bool = Field(
        default=True, description="End each chapter with practice exercises"
    )
    formats: List[Literal["html", "pdf", "epub"]] = Field(
        default=["html", "pdf", "epub"], description="Output formats to render"
    )


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n", "", text)
        text = re.sub(r"\n```$", "", text)
    return text.strip()


def _render_prompt(name: str, ctx: dict) -> str:
    template = resources.files("textbook_creator.prompts").joinpath(name).read_text()
    return Prompter(template_text=template).render(ctx)


def _build_front_matter(title: str, subtitle: str | None, formats: List[str]) -> str:
    # json.dumps yields a double-quoted, escaped scalar that is valid YAML.
    lines = ["---", f"title: {json.dumps(title)}"]
    if subtitle:
        lines.append(f"subtitle: {json.dumps(subtitle)}")
    lines += ["toc: true", "number-sections: true", "format:"]
    if "html" in formats:
        lines += ["  html:", "    embed-resources: true"]
    if "pdf" in formats:
        lines += [
            "  pdf:",
            "    pdf-engine: tectonic",
            "    documentclass: report",
            "    geometry:",
            "      - margin=1in",
        ]
    if "epub" in formats:
        lines += ["  epub:", "    toc: true"]
    lines.append("---")
    return "\n".join(lines)


async def _quarto_render(output_dir: Path, fmt: str) -> None:
    """Render ``textbook.qmd`` to one format in-place. Raises on failure."""
    proc = await asyncio.create_subprocess_exec(
        "quarto",
        "render",
        _QMD_NAME,
        "--to",
        fmt,
        cwd=str(output_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=_RENDER_TIMEOUT_S)
    if proc.returncode != 0:
        detail = (err.decode(errors="replace") or out.decode(errors="replace")).strip()
        raise RuntimeError(detail[-2000:] or f"quarto exited {proc.returncode}")


async def _render_formats(
    output_dir: Path, formats: list[str]
) -> tuple[list[CreationFile], list[str], list[CreationError], list[str]]:
    """Render ``textbook.qmd`` (already in ``output_dir``) to each requested format.

    Best-effort: one format failing is non-fatal; a missing ``quarto`` binary
    aborts the loop. Returns ``(files, warnings, errors, rendered_formats)`` with
    the HTML output (the inline-viewable file) sorted first.
    """
    files: list[CreationFile] = []
    warnings: list[str] = []
    errors: list[CreationError] = []
    rendered: list[str] = []
    for fmt in formats:
        ext, content_type, label = _FORMAT_META[fmt]
        out_name = f"{_QMD_STEM}.{ext}"
        try:
            await _quarto_render(output_dir, fmt)
            if not (output_dir / out_name).exists():
                raise RuntimeError("quarto reported success but produced no output file")
            files.append(
                CreationFile(filename=out_name, content_type=content_type, path=out_name, label=label)
            )
            rendered.append(fmt)
        except FileNotFoundError:
            logger.error("textbook: 'quarto' binary not found on PATH")
            errors.append(CreationError(phase="render", message="quarto not installed"))
            warnings.append("Quarto is not installed on the server; cannot render the textbook.")
            break
        except Exception as e:  # noqa: BLE001 - one format failing is non-fatal
            logger.warning(f"textbook: {fmt} render failed: {e}")
            warnings.append(f"{label} export failed.")
            errors.append(CreationError(phase="render", message=f"{fmt}: {e}"))

    # HTML (the inline-viewable file) first, then the rest.
    files.sort(key=lambda f: 0 if f.content_type == "text/html" else 1)
    return files, warnings, errors, rendered


def _source_file() -> CreationFile:
    """The ``.qmd`` as a ``role="source"`` file: the host shows it in its source
    editor and hands the edited text back through :meth:`TextbookCreator.render`."""
    return CreationFile(
        filename=_QMD_NAME,
        content_type="text/markdown",
        path=_QMD_NAME,
        role="source",
        label="Source",
    )


class TextbookCreator(BaseCreator):
    config_model: ClassVar[type] = TextbookConfig

    @property
    def manifest(self) -> CreatorManifest:
        return self.build_manifest(
            key="textbooks",
            name="Textbooks",
            version=__version__,
            description="LLM-written textbook rendered to HTML, PDF, and EPUB via Quarto.",
            sdk_compat=">=0.2,<1",
            emits=["textbook.v1"],
            model_roles=[
                ModelRoleSpec(
                    key="text",
                    kind="language",
                    requires=["structured_json"],
                    description="LLM that writes the textbook.",
                )
            ],
            icon="book-open",
            editable_source=True,
            suggestion_hint=(
                "the chapter progression, the depth to aim for, and which topics need "
                "worked examples or exercises"
            ),
        )

    async def generate(self, request: CreationRequest) -> CreationResult:
        cfg = TextbookConfig.model_validate(request.config)
        role = request.models.get("text")
        if role is None:
            return CreationResult(
                status="FAILURE",
                schema_id="textbook.v1",
                data={},
                errors=[CreationError(phase="setup", message="missing 'text' model role")],
                user_message="No language model was provided for textbook generation.",
            )

        # 1. Outline (structured JSON).
        outline_prompt = _render_prompt(
            "outline.jinja",
            {
                "content": request.content.text,
                "num_chapters": cfg.num_chapters,
                "audience": cfg.audience,
                "instructions": request.instructions,
            },
        )
        llm = role.create_language(structured={"type": "json"}, max_tokens=2000)
        resp = await llm.ainvoke(outline_prompt)
        raw = resp.content if hasattr(resp, "content") else str(resp)
        try:
            outline = json.loads(_strip_fences(raw))
        except json.JSONDecodeError as e:
            logger.error(f"textbook: outline was non-JSON: {e}")
            return CreationResult(
                status="FAILURE",
                schema_id="textbook.v1",
                data={},
                errors=[CreationError(phase="parse", message=f"invalid JSON: {e}", retryable=True)],
                user_message="The model returned an unparseable outline. Please retry.",
            )

        book_title = (outline.get("title") or "").strip() if isinstance(outline, dict) else ""
        subtitle = outline.get("subtitle") if isinstance(outline, dict) else None
        if isinstance(subtitle, str):
            subtitle = subtitle.strip() or None
        else:
            subtitle = None
        chapters_in = outline.get("chapters", []) if isinstance(outline, dict) else []
        chapters_meta = [
            {"title": (c.get("title") or "").strip(), "summary": (c.get("summary") or "").strip()}
            for c in chapters_in
            if isinstance(c, dict) and (c.get("title") or "").strip()
        ]
        if not book_title or not chapters_meta:
            return CreationResult(
                status="FAILURE",
                schema_id="textbook.v1",
                data={},
                errors=[CreationError(phase="generate", message="no usable outline produced")],
                user_message="No textbook outline could be generated from this content.",
            )

        # 2. One chapter body per outline entry (sequential; the host wraps
        # generate() in context-overflow condense/retry).
        chapter_llm = role.create_language(max_tokens=4000)
        chapter_bodies: list[str] = []
        for i, ch in enumerate(chapters_meta, start=1):
            prompt = _render_prompt(
                "chapter.jinja",
                {
                    "content": request.content.text,
                    "book_title": book_title,
                    "audience": cfg.audience,
                    "include_exercises": cfg.include_exercises,
                    "instructions": request.instructions,
                    "chapter_number": i,
                    "total_chapters": len(chapters_meta),
                    "chapter_title": ch["title"],
                    "chapter_summary": ch["summary"],
                    "outline": chapters_meta,
                },
            )
            cresp = await chapter_llm.ainvoke(prompt)
            body = cresp.content if hasattr(cresp, "content") else str(cresp)
            chapter_bodies.append(sanitize_markdown(_strip_fences(body)))

        # 3. Assemble the single-document .qmd.
        output_dir = Path(request.output_dir)
        parts = [_build_front_matter(book_title, subtitle, cfg.formats), ""]
        for ch, body in zip(chapters_meta, chapter_bodies):
            parts.append(f"\n# {ch['title']}\n")
            parts.append(body)
            parts.append("")
        (output_dir / _QMD_NAME).write_text("\n".join(parts), encoding="utf-8")

        # 4. Render each requested format (best-effort: one failure -> PARTIAL).
        files, warnings, errors, rendered = await _render_formats(output_dir, cfg.formats)
        if not rendered:
            return CreationResult(
                status="FAILURE",
                schema_id="textbook.v1",
                data={},
                warnings=warnings,
                errors=errors or [CreationError(phase="render", message="no formats rendered")],
                user_message="The textbook could not be rendered to any format.",
            )

        # Outputs first (HTML leading), then the editable source for the host's editor.
        files.append(_source_file())

        data = TextbookV1(
            title=book_title,
            subtitle=subtitle,
            chapters=[{"title": c["title"], "summary": c["summary"] or None} for c in chapters_meta],
            formats=rendered,
        ).model_dump()

        return CreationResult(
            status="PARTIAL" if errors else "SUCCESS",
            schema_id="textbook.v1",
            data=data,
            files=files,
            warnings=warnings,
            errors=errors,
        )

    async def render(self, request: RenderRequest) -> CreationResult:
        """Re-render the (possibly user-edited) ``textbook.qmd``. Deterministic: no LLM."""
        cfg = TextbookConfig.model_validate(request.config)
        output_dir = Path(request.output_dir)

        # The host already restored every source/asset into output_dir; write the
        # sources again anyway so render() is self-contained given only the request.
        for doc in request.sources:
            target = output_dir / doc.filename
            if not target.resolve().is_relative_to(output_dir.resolve()):
                return CreationResult(
                    status="FAILURE",
                    schema_id="textbook.v1",
                    data=request.data,
                    errors=[
                        CreationError(
                            phase="render", message=f"source path escapes output_dir: {doc.filename}"
                        )
                    ],
                    user_message="The textbook source could not be written.",
                )
            target.write_text(doc.content, encoding="utf-8")
        if not any(doc.filename == _QMD_NAME for doc in request.sources):
            return CreationResult(
                status="FAILURE",
                schema_id="textbook.v1",
                data=request.data,
                errors=[CreationError(phase="render", message=f"missing source file {_QMD_NAME}")],
                user_message="The textbook source is missing; nothing to render.",
            )

        files, warnings, errors, rendered = await _render_formats(output_dir, cfg.formats)
        if not rendered:
            return CreationResult(
                status="FAILURE",
                schema_id="textbook.v1",
                data=request.data,
                warnings=warnings,
                errors=errors or [CreationError(phase="render", message="no formats rendered")],
                user_message="The textbook could not be rendered to any format.",
            )

        # Carry forward what the source does not encode (title, chapters) and
        # replace what this render decided. Validating against the schema makes a
        # stale/garbage previous ``data`` fail loudly instead of being persisted.
        data = TextbookV1.model_validate({**request.data, "formats": rendered}).model_dump()
        files.append(_source_file())
        return CreationResult(
            status="PARTIAL" if errors else "SUCCESS",
            schema_id="textbook.v1",
            data=data,
            files=files,
            warnings=warnings,
            errors=errors,
        )
