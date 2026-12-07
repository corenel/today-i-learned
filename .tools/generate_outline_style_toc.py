#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "click>=8.1",
#     "loguru>=0.7",
# ]
# ///
"""
generate_outline_style_toc.py — Generate a Markdown TOC with Outline-style heading slugs.

This script creates a table of contents for Markdown files using the same slug generation
rules as Outline's rich-markdown-editor (https://github.com/outline/outline).

Usage:
  uv run .tools/generate_outline_style_toc.py path/to/file.md [--min-level 1] [--max-level 6]

Features:
- Preserves CJK characters (Chinese, Japanese, Korean) in slugs
- Removes both ASCII and Unicode quotation marks
- Handles duplicate headings by appending numeric suffixes
- Supports both ATX (#) and Setext (underline) heading styles
- Ignores headings inside CommonMark fenced code blocks
"""

from __future__ import annotations

import html
import logging
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

try:
    import click
except ImportError:  # pragma: no cover - stdlib fallback
    click = None

try:
    from loguru import logger
except ImportError:  # pragma: no cover - stdlib fallback

    class _StdlibLogger:
        def __init__(self) -> None:
            self._log = logging.getLogger("generate_outline_style_toc")

        def remove(self) -> None:
            self._log.handlers.clear()

        def add(self, sink, level: str = "WARNING", **_kwargs) -> None:
            handler = logging.StreamHandler(sink)
            self._log.setLevel(
                getattr(logging, level.upper(), logging.WARNING)
            )
            self._log.addHandler(handler)

        def debug(self, msg: str, *args) -> None:
            self._log.debug(msg.format(*args) if args else msg)

        def warning(self, msg: str, *args) -> None:
            self._log.warning(msg.format(*args) if args else msg)

    logger = _StdlibLogger()

# -----------------------------
#  Slugification (Outline port)
# -----------------------------

REMOVE_RE = re.compile(
    r'[!"#$%&\'\.()*+,/:;<=>?@\[\]\\^_`{|}~\u201C\u201D\u2018\u2019\u300C\u300D\u300E\u300F\u300A\u300B]'
)

CHARMAP = {
    "ß": "ss",
    "à": "a",
    "á": "a",
    "â": "a",
    "ã": "a",
    "ä": "a",
    "å": "a",
    "æ": "ae",
    "ç": "c",
    "è": "e",
    "é": "e",
    "ê": "e",
    "ë": "e",
    "ì": "i",
    "í": "i",
    "î": "i",
    "ï": "i",
    "ð": "d",
    "ñ": "n",
    "ò": "o",
    "ó": "o",
    "ô": "o",
    "õ": "o",
    "ö": "o",
    "ő": "o",
    "ø": "o",
    "ù": "u",
    "ú": "u",
    "û": "u",
    "ü": "u",
    "ű": "u",
    "ý": "y",
    "þ": "th",
    "ÿ": "y",
    "ẞ": "SS",
    "À": "A",
    "Á": "A",
    "Â": "A",
    "Ã": "A",
    "Ä": "A",
    "Å": "A",
    "Æ": "AE",
    "Ç": "C",
    "È": "E",
    "É": "E",
    "Ê": "E",
    "Ë": "E",
    "Ì": "I",
    "Í": "I",
    "Î": "I",
    "Ï": "I",
    "Ð": "D",
    "Ñ": "N",
    "Ò": "O",
    "Ó": "O",
    "Ô": "O",
    "Õ": "O",
    "Ö": "O",
    "Ő": "O",
    "Ø": "O",
    "Ù": "U",
    "Ú": "U",
    "Û": "U",
    "Ü": "U",
    "Ű": "U",
    "Ý": "Y",
    "Þ": "TH",
    "Ÿ": "Y",
    "Œ": "OE",
    "œ": "oe",
    "Đ": "D",
    "đ": "d",
    "Ł": "L",
    "ł": "l",
}

_safe_slug_cache: dict[str, str] = {}


def _escape_for_dom_id(s: str) -> str:
    """HTML-escape special characters for safe use in DOM IDs."""
    s = html.escape(s, quote=True)
    return s.replace("'", "&#39;")


def slugify_js_equiv(text: str) -> str:
    """Convert text to a URL-safe slug matching Outline's slugify behavior."""
    if text is None:
        text = ""

    t = "".join(CHARMAP.get(ch, ch) for ch in text)
    t = REMOVE_RE.sub("", t)
    t = re.sub(r"\s+", "-", t)

    new_parts: list[str] = []
    for ch in t:
        if ch == "-" or ch.isalnum() or (ord(ch) > 127 and not ch.isspace()):
            new_parts.append(ch)
        elif ch.isspace():
            continue
        elif new_parts and new_parts[-1] != "-":
            new_parts.append("-")

    t = "".join(new_parts).strip("-")
    t = re.sub(r"-{2,}", "-", t)
    return t.lower()


def safe_slugify(text: str) -> str:
    """Generate a DOM-safe slug from text with 'h-' prefix."""
    if text in _safe_slug_cache:
        return _safe_slug_cache[text]

    slug_core = slugify_js_equiv(text)
    escaped = _escape_for_dom_id(slug_core)
    result = f"h-{escaped}"
    _safe_slug_cache[text] = result
    return result


def heading_to_slug(text: str, index: int = 0) -> str:
    """Generate a unique slug for a heading with deduplication support."""
    base = safe_slugify(text)
    if index == 0:
        return base
    return f"{base}-{index}"


def heading_to_persistence_key(
    text: str, id_: str | None = None, pathname: str | None = None
) -> str:
    """Generate a persistence key for storing heading collapsed state."""
    slug = heading_to_slug(text, 0)
    path = id_ if id_ else (pathname or "")
    return f"rme-{path}–{slug}"


# -----------------------------
#  Markdown heading extraction
# -----------------------------

ATX = re.compile(r"^(#{1,6})[ \t]+(.+?)\s*#*\s*$")
SETEXT_H1 = re.compile(r"^[ ]{0,3}=+[ \t]*$")
SETEXT_H2 = re.compile(r"^[ ]{0,3}-+[ \t]*$")
FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")


@dataclass
class Heading:
    level: int
    text: str
    line: int
    slug: str


def iter_headings(md_lines: Iterable[str]) -> Iterable[tuple[int, str, int]]:
    """Extract ATX and Setext headings while properly ignoring fenced code."""
    in_fence = False
    fence_char = ""
    fence_len = 0
    prev_line: str | None = None
    prev_no: int = 0

    for i, raw in enumerate(md_lines, start=1):
        line = raw.rstrip("\r\n")

        if in_fence:
            stripped = line.lstrip(" ")
            indent = len(line) - len(stripped)
            if (
                indent <= 3
                and stripped.startswith(fence_char * fence_len)
                and stripped.rstrip(" \t").strip(fence_char) == ""
            ):
                in_fence = False
            prev_line = None
            prev_no = i
            continue

        fence_match = FENCE_OPEN_RE.match(line)
        if fence_match:
            marker, info = fence_match.group(1), fence_match.group(2)
            if not (marker[0] == "`" and "`" in info):
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                prev_line = None
                prev_no = i
                continue

        m = ATX.match(line)
        if m:
            level = len(m.group(1))
            text = m.group(2).strip()
            yield (level, text, i)
            prev_line = None
            prev_no = i
            continue

        if prev_line and (SETEXT_H1.match(line) or SETEXT_H2.match(line)):
            text = prev_line.strip()
            if text and not ATX.match(text):
                level = 1 if SETEXT_H1.match(line) else 2
                yield (level, text, prev_no)
                prev_line = None
                prev_no = i
                continue

        prev_line = line if line.strip() else None
        prev_no = i


def make_toc(headings_seq: Iterable[tuple[int, str, int]]) -> list[Heading]:
    """Build a table of contents with unique slugs for each heading."""
    counts: dict[str, int] = {}
    toc: list[Heading] = []

    for level, text, line_no in headings_seq:
        base = safe_slugify(text)
        idx = counts.get(base, 0)
        slug = heading_to_slug(text, idx)
        counts[base] = idx + 1
        toc.append(Heading(level=level, text=text, line=line_no, slug=slug))

    return toc


def format_toc_markdown(
    toc: list[Heading], min_level: int = 1, max_level: int = 6
) -> str:
    """Format the table of contents as a Markdown bullet list."""
    lines = []
    for h in toc:
        if h.level < min_level or h.level > max_level:
            continue
        indent = "  " * (h.level - 1)
        lines.append(f"{indent}- [{h.text}](#{h.slug})")
    return "\n".join(lines)


def _run(
    markdown_file: Path, min_level: int, max_level: int, verbose: int
) -> None:
    level_map = {0: "WARNING", 1: "INFO", 2: "DEBUG", 3: "TRACE"}
    logger.remove()
    logger.add(sys.stderr, level=level_map.get(verbose, "INFO"))

    logger.debug(f"Reading file: {markdown_file}")
    text = markdown_file.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines()

    logger.debug("Extracting headings…")
    heads = list(iter_headings(lines))
    if not heads:
        logger.warning("No headings found.")
        return

    logger.debug("Generating slugs and TOC…")
    toc = make_toc(heads)
    md_toc = format_toc_markdown(toc, min_level=min_level, max_level=max_level)

    if click is not None:
        click.echo(md_toc)
    else:
        print(md_toc)


if click is not None:

    @click.command(context_settings={"help_option_names": ["-h", "--help"]})
    @click.argument(
        "markdown_file",
        type=click.Path(exists=True, dir_okay=False, path_type=Path),
    )
    @click.option(
        "--min-level",
        type=click.IntRange(1, 6),
        default=1,
        show_default=True,
        help="Minimum heading depth to include.",
    )
    @click.option(
        "--max-level",
        type=click.IntRange(1, 6),
        default=6,
        show_default=True,
        help="Maximum heading depth to include.",
    )
    @click.option(
        "--verbose",
        "-v",
        count=True,
        help="Increase verbosity (can be used multiple times).",
    )
    def main(
        markdown_file: Path, min_level: int, max_level: int, verbose: int
    ) -> None:
        """Generate a TOC for MARKDOWN_FILE using Outline-compatible heading slugs."""
        _run(markdown_file, min_level, max_level, verbose)

else:  # pragma: no cover - stdlib fallback CLI

    def main() -> None:
        raise RuntimeError(
            "click is required to run this CLI; invoke via "
            "'uv run .tools/generate_outline_style_toc.py'."
        )


if __name__ == "__main__":
    main()
