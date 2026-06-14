# textbook-creator

An [Open Notebook](https://open-notebook.ai) **creator** plugin: turns notebook
content into a multi-chapter **textbook**, rendered by [Quarto](https://quarto.org)
to a self-contained **HTML** page plus downloadable **PDF** and **EPUB**.

Emits the `textbook.v1` artifact schema.

## How it works

1. The LLM drafts an outline (book title + chapters) as structured JSON.
2. It writes one Markdown chapter at a time, grounded in the notebook sources.
3. Chapters are sanitized (emoji / fill-in-the-blank runs / raw `<details>` that
   break LaTeX are neutralized) and assembled into a single `.qmd`.
4. `quarto render` produces HTML / PDF / EPUB. PDF uses the **tectonic** engine, so
   no full TeX Live install is required.

## Runtime requirements

The host machine/image running the creator (the Open Notebook worker) needs:

- [`quarto`](https://quarto.org/docs/get-started/) on `PATH` (Pandoc is bundled).
- [`tectonic`](https://tectonic-typesetting.github.io/) on `PATH` (only for PDF).

HTML and EPUB need only Quarto; PDF additionally needs tectonic.

## Config

| field | default | notes |
| --- | --- | --- |
| `num_chapters` | `6` | 1–20 |
| `audience` | `undergraduate` | `high_school` \| `undergraduate` \| `graduate` \| `general` |
| `include_exercises` | `true` | append practice exercises per chapter |
| `formats` | `["html","pdf","epub"]` | subset to render |

## Development

```bash
uv sync --extra dev
uv run pytest
```
