#!/usr/bin/env python3
"""Pure-stdlib LLM and NotebookLM Markdown exporter for today-i-learned.

Emits ``llms.txt``, ``llms-index.md``, per-page ``index.md``, word-budgeted
NotebookLM shards, ``til-notebooklm-zh.zip``, and ``manifest.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import stat
import sys
import tempfile
import urllib.parse
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

_SITE_DIR = str(Path(__file__).resolve().parent)
if _SITE_DIR not in sys.path:
    sys.path.insert(0, _SITE_DIR)

import til_corpus as tc

DEFAULT_BASE_URL = "https://www.yuthon.com/today-i-learned/"
DEFAULT_MAX_WORDS = 380_000
MIN_MAX_WORDS = 1_000
ZIP_FILENAME = "til-notebooklm-zh.zip"
ZIP_DATE_TIME = (2025, 1, 1, 0, 0, 0)
MANIFEST_SCHEMA_VERSION = 1
_PROTECTED_SITE_SUBDIRS = frozenset(
    {"assets", "i18n", "layouts", "static", "tests", "themes"}
)
_EXT_SCHEMES = ("http://", "https://", "mailto:", "data:", "blob:", "#", "/")


@dataclass(frozen=True)
class ShardRecord:
    """A single word-budgeted Markdown export shard."""

    rel_path: str
    group: str
    notes: tuple[str, ...]
    date_range: tuple[str, str]
    word_units: int
    content: str


@dataclass(frozen=True)
class _AtomicBlock:
    """A prose paragraph, fenced code block, or display math block."""

    open_delim: str | None
    cont_open: str
    close_delim: str
    cont_prefix: str
    lines: tuple[str, ...]


@dataclass(frozen=True)
class _PackedUnit:
    """One bin-packed or split shard payload with precomputed word count."""

    notes: tuple[str, ...]
    slugs: tuple[str, ...]
    dates: tuple[str, ...]
    content: str
    word_units: int
    part_index: int | None


@dataclass(frozen=True)
class _NoteDoc:
    entry: tc.NoteEntry
    lang: str
    title: str
    header_lines: tuple[str, ...]
    body_lines: tuple[str, ...]
    markdown: str
    word_units: int
    articles: tuple[tc.WeeklyArticle, ...]
    description: str
    article_blocks: dict[tc.WeeklyArticle, list[str]]


@dataclass(frozen=True)
class _ExportBundle:
    base_url: str
    group_by: str
    max_words: int
    zh_notes: list[_NoteDoc]
    en_notes: list[_NoteDoc]
    shards: list[ShardRecord]
    total_articles: int


def _normalize_base_url(base_url: str) -> str:
    cleaned = base_url.strip()
    if not cleaned:
        raise ValueError("base_url must not be empty")
    return cleaned.rstrip("/") + "/"


def _page_url(
    base_url: str, rel_dir: Path, lang: str, suffix: str = ""
) -> str:
    prefix = f"{base_url}en/" if lang == "en" else base_url
    subpath = (
        "" if rel_dir == Path(".") else f"{rel_dir.as_posix().strip('/')}/"
    )
    return f"{prefix}{subpath}{suffix}"


def build_source_routes(
    repo_root: Path, notes: list[tc.NoteEntry]
) -> dict[Path, tuple[str, Path]]:
    """Map tracked source Markdown files to ``(lang, bundle_rel_dir)``."""
    return tc.build_source_routes(repo_root, notes)[0]


def _format_doc(header: Sequence[str], body: Sequence[str]) -> str:
    trimmed_header = "\n".join(tc.trim_blank_edges(header))
    trimmed_body = tc.trim_blank_edges(body)
    if trimmed_body:
        return f"{trimmed_header}\n\n" + "\n".join(trimmed_body) + "\n"
    return f"{trimmed_header}\n"


def _normalize_note(
    raw_text: str,
    repo_root: Path,
    source_file: Path,
    entry: tc.NoteEntry,
    lang: str,
    base_url: str,
    source_routes: dict[Path, tuple[str, Path]],
    slice_articles: bool = False,
) -> _NoteDoc:
    """Canonical note normalization pipeline shared by tests and exports."""
    base = _normalize_base_url(base_url)
    title, lines = tc.extract_title_and_normalize_h1(
        raw_text.splitlines(), fallback=entry.slug
    )
    lines = tc.strip_embedded_note_toc(tc.strip_language_switcher(lines))
    is_weekly = entry.category == "weekly"
    all_weekly_spans = (
        tc.extract_weekly_structure(
            "\n".join(lines), entry=entry, include_unheaded=slice_articles
        )
        if is_weekly
        else ()
    )
    articles = tuple(
        article for article in all_weekly_spans if not article.is_unheaded
    )
    page_url = _page_url(base, entry.rel_dir, lang)
    src_dir = source_file.parent
    resolved_src_dir = src_dir.resolve()

    def _rewrite(match: re.Match[str]) -> str:
        wikilink_raw = match.group("wikilink")
        if wikilink_raw is not None:
            wikilink_inner = wikilink_raw.strip()
            if wikilink_inner:
                return tc.parse_wikilink_target(wikilink_inner)[1]
            return match[0]
        text = match["text"]
        dest = match["dest"]
        title_part = match["title"] or ""
        if match["bang"] == "!":
            if dest.lower().startswith(_EXT_SCHEMES):
                return match[0]
            parsed = urllib.parse.urlsplit(dest)
            decoded = urllib.parse.unquote(parsed.path)
            rel_asset = Path(decoded)
            candidate = src_dir / rel_asset
            if (
                decoded.endswith("/")
                or rel_asset.is_absolute()
                or any(
                    part == ".." or part.startswith(".")
                    for part in rel_asset.parts
                )
                or not tc._is_safe_repo_path(candidate, src_dir)
                or not candidate.is_file()
            ):
                return match[0]
            quoted_asset = urllib.parse.quote(
                candidate.resolve().relative_to(resolved_src_dir).as_posix(),
                safe="/",
            )
            query = f"?{parsed.query}" if parsed.query else ""
            fragment = f"#{parsed.fragment}" if parsed.fragment else ""
            return f"![{text}]({page_url}{quoted_asset}{query}{fragment}{title_part})"
        if dest.startswith("#"):
            return f"[{text}]({page_url}{dest}{title_part})"
        resolution = tc.resolve_repo_link(
            dest,
            repo_root=repo_root,
            source_file=source_file,
            source_routes=source_routes,
        )
        if resolution.kind == "route" and resolution.route:
            target_lang, target_dir = resolution.route
            target_url = _page_url(
                base, target_dir, target_lang, resolution.suffix
            )
            return f"[{text}]({target_url}{title_part})"
        if resolution.kind == "github" and resolution.rel_path:
            quoted_rel = urllib.parse.quote(
                resolution.rel_path.as_posix(), safe="/"
            )
            return (
                f"[{text}]({tc.REPO_GITHUB_URL}/blob/master/"
                f"{quoted_rel}{resolution.suffix}{title_part})"
            )
        return match[0]

    normalized_lines = [
        tc.transform_inline_prose(
            line,
            lambda segment: (
                tc.INLINE_TOKEN_RE.sub(_rewrite, segment)
                if "[" in segment
                else segment
            ),
            math_mode="keep",
        )
        if is_prose
        else line
        for line, is_prose in tc.iter_markdown_lines(lines)
    ]
    date_text = entry.date_iso or "unknown"
    article_blocks: dict[tc.WeeklyArticle, list[str]] = {}
    if slice_articles:
        for article in all_weekly_spans:
            slice_lines = normalized_lines[
                article.start_line : article.end_line
            ]
            if not slice_lines:
                continue
            tail_lines = tc.trim_blank_edges(slice_lines[1:])
            article_url = (
                f"{page_url}#{article.anchor}" if article.anchor else page_url
            )
            # Contract with _pack_units: [heading, "", "> Source: ...", ...]
            # so split topic articles can hoist line[2] onto every split part.
            article_blocks[article] = [
                slice_lines[0].rstrip(),
                "",
                f"> Source: {article_url} ({date_text})",
                *(("", *tail_lines) if tail_lines else ()),
            ]

    body_lines = tc.trim_blank_edges(normalized_lines)
    if body_lines and body_lines[0].strip().startswith("# "):
        body_lines = tc.trim_blank_edges(body_lines[1:])
    resolved_src = source_file.resolve()
    resolved_root = repo_root.resolve()
    rel_src = (
        resolved_src.relative_to(resolved_root)
        if resolved_src.is_relative_to(resolved_root)
        else entry.rel_dir / source_file.name
    )
    quoted_src = urllib.parse.quote(rel_src.as_posix(), safe="/")
    category_name = tc.category_label(entry.category, lang)
    header_lines = [
        f"# {title}",
        "",
        f"> Source: {page_url}",
        f"> Date: {date_text} | Category: {category_name} | Language: {lang}",
        f"> Repository: {tc.REPO_GITHUB_URL}/blob/master/{quoted_src}",
    ]
    markdown = _format_doc(header_lines, body_lines)
    description = tc.extract_description(
        body_lines,
        is_weekly=is_weekly,
        outline=articles,
        lang=lang,
        fallback_to_outline=False,
    )
    word_units = tc.count_word_units(markdown)
    return _NoteDoc(
        entry=entry,
        lang=lang,
        title=title,
        header_lines=tuple(header_lines),
        body_lines=tuple(body_lines),
        markdown=markdown,
        word_units=word_units,
        articles=articles,
        description=description,
        article_blocks=article_blocks,
    )


def normalize_markdown_for_llm(
    raw_text: str,
    *,
    repo_root: Path,
    source_file: Path,
    entry: tc.NoteEntry,
    lang: str,
    base_url: str,
    source_routes: dict[Path, tuple[str, Path]],
) -> tuple[str, str]:
    """Normalize a source Markdown note into standalone LLM-ready Markdown."""
    doc = _normalize_note(
        raw_text, repo_root, source_file, entry, lang, base_url, source_routes
    )
    return doc.title, doc.markdown


def _split_heading(
    lines: list[str], level: int
) -> tuple[list[str], list[tuple[str, list[str]]]]:
    preamble: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current_heading: str | None = None
    current_body: list[str] = []
    for line, is_prose in tc.iter_markdown_lines(lines):
        match = tc.HEADING_RE.match(line) if is_prose else None
        if match is not None and len(match[1]) == level:
            if current_heading is not None:
                sections.append(
                    (current_heading, tc.trim_blank_edges(current_body))
                )
            current_heading = line.strip()
            current_body = []
        elif current_heading is None:
            preamble.append(line)
        else:
            current_body.append(line)
    if current_heading is not None:
        sections.append((current_heading, tc.trim_blank_edges(current_body)))
    return tc.trim_blank_edges(preamble), sections


def _iter_atomic_blocks(lines: list[str]) -> list[_AtomicBlock]:
    """Partition lines into prose paragraphs, fenced code, and ``$$`` blocks."""
    blocks: list[_AtomicBlock] = []
    prose_lines: list[str] = []
    block_lines: list[str] = []
    mode: str | None = None
    fence_char = ""
    fence_len = 0
    bq_depth = 0
    indent_cols = 0
    open_delim = ""
    cont_open = ""
    close_delim = ""
    cont_prefix = ""

    def _flush_prose() -> None:
        if prose_lines:
            blocks.append(
                _AtomicBlock(
                    open_delim=None,
                    cont_open="",
                    close_delim="",
                    cont_prefix="",
                    lines=tuple(prose_lines),
                )
            )
            prose_lines.clear()

    for line in lines:
        raw = line.rstrip("\r\n")
        if mode is not None:
            after = tc.strip_container_prefix(raw, bq_depth, indent_cols)
            stripped_after = after.rstrip(" \t")
            if mode == "fence":
                closed = tc.is_closing_fence(after, fence_char, fence_len)
            else:
                closed = stripped_after.endswith("$$") and not tc._is_escaped(
                    stripped_after, len(stripped_after) - 2
                )
            if closed:
                if mode == "math":
                    lead = stripped_after[:-2].rstrip()
                    if lead:
                        block_lines.append(f"{cont_prefix}{lead}")
                blocks.append(
                    _AtomicBlock(
                        open_delim=open_delim,
                        cont_open=cont_open,
                        close_delim=close_delim,
                        cont_prefix=cont_prefix,
                        lines=tuple(block_lines),
                    )
                )
                mode = None
                block_lines = []
            else:
                block_lines.append(raw)
            continue

        open_pfx, cont_pfx, open_bq, open_ind, rest = tc.parse_block_prefix(
            raw
        )
        stripped = rest.rstrip(" \t")
        fence_match = tc.FENCE_DELIM_RE.match(stripped)
        if fence_match and not (
            fence_match[1][0] == "`" and "`" in fence_match[2]
        ):
            _flush_prose()
            fence_char = fence_match[1][0]
            fence_len = len(fence_match[1])
            bq_depth = open_bq
            indent_cols = open_ind
            cont_prefix = cont_pfx
            open_delim = f"{open_pfx}{fence_match[1]}{fence_match[2]}"
            cont_open = f"{cont_pfx}{fence_match[1]}{fence_match[2]}"
            close_delim = f"{cont_pfx}{fence_char * fence_len}"
            mode = "fence"
            block_lines = []
        elif stripped.startswith("$$") and "$$" not in stripped[2:]:
            _flush_prose()
            bq_depth = open_bq
            indent_cols = open_ind
            cont_prefix = cont_pfx
            open_delim = f"{open_pfx}$$"
            cont_open = f"{cont_pfx}$$"
            close_delim = f"{cont_pfx}$$"
            inline_lead = stripped[2:].lstrip()
            block_lines = [f"{cont_pfx}{inline_lead}"] if inline_lead else []
            mode = "math"
        elif not stripped:
            _flush_prose()
        else:
            prose_lines.append(raw)

    if mode is not None:
        blocks.append(
            _AtomicBlock(
                open_delim=open_delim,
                cont_open=cont_open,
                close_delim=close_delim,
                cont_prefix=cont_prefix,
                lines=tuple(block_lines),
            )
        )
    else:
        _flush_prose()
    return blocks


def _pack_lines(
    lines: Sequence[str],
    budget: int,
    prefix: str = "",
    keep_indent: bool = False,
    *,
    count_words: Callable[[str], int] = tc.count_word_units,
) -> list[list[str]]:
    expanded: list[str] = []
    for line in lines:
        if count_words(line) <= budget:
            expanded.append(line)
            continue
        has_prefix = line.startswith(prefix)
        body = line[len(prefix) :] if has_prefix else line
        indent = body[: len(body) - len(body.lstrip(" \t"))]
        line_prefix = (
            f"{prefix}{indent}" if keep_indent and has_prefix else prefix
        )
        current_tokens: list[str] = []
        token_words_sum = 0
        for token in tc.TOKEN_SPLIT_RE.findall(body[len(indent) :]):
            token_words = count_words(token)
            if current_tokens and token_words_sum + token_words > budget:
                chunk_text = "".join(current_tokens).strip()
                if chunk_text:
                    expanded.append(f"{line_prefix}{chunk_text}")
                current_tokens = [token.lstrip()] if token.strip() else []
                token_words_sum = token_words if current_tokens else 0
            else:
                current_tokens.append(token)
                token_words_sum += token_words
        tail_text = "".join(current_tokens).strip()
        if tail_text:
            expanded.append(f"{line_prefix}{tail_text}")

    groups: list[list[str]] = []
    current_group: list[str] = []
    current_words = 0
    for line in expanded:
        line_words = count_words(line)
        if current_group and current_words + line_words > budget:
            groups.append(current_group)
            current_group = [line]
            current_words = line_words
        else:
            current_group.append(line)
            current_words += line_words
    if current_group:
        groups.append(current_group)
    return groups


def _decompose(
    header_words: int,
    lines: list[str],
    max_words: int,
    *,
    count_words: Callable[[str], int] = tc.count_word_units,
) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
    """Recursively decompose lines via H2 -> H3 -> H4 -> atomic blocks."""

    def _step(
        context: tuple[str, ...], seg_lines: list[str], level: int
    ) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
        trimmed = tc.trim_blank_edges(seg_lines)
        if not trimmed:
            return []
        context_words = sum(count_words(heading) for heading in context)
        remaining = max_words - header_words - context_words
        if sum(count_words(line) for line in trimmed) <= remaining:
            return [(context, tuple(trimmed))]

        if level <= 4:
            preamble, sections = _split_heading(trimmed, level)
            if not sections:
                return _step(context, trimmed, level + 1)
            units = _step(context, preamble, level + 1) if preamble else []
            for heading, body in sections:
                full_section = [heading, "", *body] if body else [heading]
                if (
                    sum(count_words(line) for line in full_section)
                    <= remaining
                ):
                    units.append((context, tuple(full_section)))
                elif (
                    body
                    and header_words + context_words + count_words(heading)
                    < max_words
                ):
                    units.extend(_step((*context, heading), body, level + 1))
                else:
                    units.extend(_step(context, [heading], 5))
                    if body:
                        units.extend(_step(context, body, level + 1))
            return units

        units = []
        for block in _iter_atomic_blocks(trimmed):
            if block.open_delim is None:
                fits = (
                    sum(count_words(line) for line in block.lines) <= remaining
                )
                chunks = (
                    [list(block.lines)]
                    if fits
                    else _pack_lines(
                        block.lines, remaining, count_words=count_words
                    )
                )
            elif (
                count_words(block.open_delim)
                + sum(count_words(line) for line in block.lines)
                <= remaining
            ):
                chunks = [[block.open_delim, *block.lines, block.close_delim]]
            else:
                first_open = (
                    block.close_delim
                    if count_words(block.open_delim) >= remaining
                    else block.open_delim
                )
                cont_open = (
                    block.close_delim
                    if count_words(block.cont_open) >= remaining
                    else block.cont_open
                )
                inner_budget = remaining - max(
                    count_words(first_open), count_words(cont_open)
                )
                keep_indent = not block.close_delim.endswith("$")
                sub_chunks = (
                    _pack_lines(
                        block.lines,
                        inner_budget,
                        prefix=block.cont_prefix,
                        keep_indent=keep_indent,
                        count_words=count_words,
                    )
                    if block.lines
                    else [[]]
                )
                chunks = [
                    [
                        cont_open if idx else first_open,
                        *chunk,
                        block.close_delim,
                    ]
                    for idx, chunk in enumerate(sub_chunks)
                ]
            units.extend((context, tuple(chunk)) for chunk in chunks)
        return units

    return _step((), lines, 2)


def _split_document_with_counts(
    header_lines: list[str], body_lines: list[str], *, max_words: int
) -> list[tuple[str, int]]:
    """Split a document into ``(markdown, word_units)`` parts within budget."""
    if max_words <= 0:
        raise ValueError(f"max_words must be positive, got {max_words}")

    line_word_cache: dict[str, int] = {}

    def _count_line(line: str) -> int:
        if not line:
            return 0
        cached = line_word_cache.get(line)
        if cached is None:
            cached = tc.count_word_units(line)
            line_word_cache[line] = cached
        return cached

    header_words = sum(_count_line(line) for line in header_lines)
    if header_words >= max_words:
        raise ValueError(
            f"max_words ({max_words}) must exceed header word count ({header_words})"
        )
    trimmed = tc.trim_blank_edges(body_lines)
    body_words = sum(_count_line(line) for line in trimmed)
    total_words = header_words + body_words
    if total_words <= max_words:
        return [(_format_doc(header_lines, trimmed), total_words)]

    parts: list[tuple[str, int]] = []
    current_body: list[str] = []
    current_context: tuple[str, ...] = ()
    current_words = header_words
    for context, unit_lines in _decompose(
        header_words, trimmed, max_words, count_words=_count_line
    ):
        for attempt in range(2):
            common_len = 0
            limit = min(len(current_context), len(context))
            while (
                common_len < limit
                and current_context[common_len] == context[common_len]
            ):
                common_len += 1
            extra_headings = [
                item
                for heading in context[common_len:]
                for item in (heading, "")
            ]
            delta = (
                ([""] if current_body else [])
                + extra_headings
                + list(unit_lines)
            )
            added_words = sum(
                _count_line(line)
                for line in (*context[common_len:], *unit_lines)
            )
            if (
                attempt == 0
                and current_body
                and current_words + added_words > max_words
            ):
                parts.append(
                    (_format_doc(header_lines, current_body), current_words)
                )
                current_body = []
                current_context = ()
                current_words = header_words
                continue
            current_body.extend(delta)
            current_context = context
            current_words += added_words
            break
    if current_body:
        parts.append((_format_doc(header_lines, current_body), current_words))
    return parts


def split_document_to_budget(
    header_lines: list[str], body_lines: list[str], *, max_words: int
) -> list[str]:
    """Split a document into parts each guaranteed ``<= max_words`` word-units."""
    return [
        text
        for text, _ in _split_document_with_counts(
            header_lines, body_lines, max_words=max_words
        )
    ]


def _pack_units(
    items: Sequence[_NoteDoc | tuple[str, str, list[str], int]],
    max_words: int,
    shared_header: list[str] | None = None,
) -> list[_PackedUnit]:
    """Greedily bin-pack notes or topic blocks under ``max_words``."""
    base_words = (
        tc.count_word_units("\n".join(shared_header)) if shared_header else 0
    )
    if shared_header and base_words >= max_words:
        raise ValueError(
            f"max_words ({max_words}) must exceed header word count ({base_words})"
        )
    packed: list[_PackedUnit] = []
    chunks: list[list[str] | str] = []
    notes: list[str] = []
    slugs: list[str] = []
    dates: list[str] = []
    current_words = base_words

    def _flush() -> None:
        nonlocal chunks, notes, slugs, dates, current_words
        if not chunks:
            return
        if shared_header is not None:
            joined = [
                line
                for idx, chunk in enumerate(chunks)
                for line in ((["", "---", ""] if idx else []) + list(chunk))
            ]
            content = _format_doc(shared_header, joined)
        else:
            content = (
                "\n\n---\n\n".join(str(chunk).rstrip("\n") for chunk in chunks)
                + "\n"
            )
        packed.append(
            _PackedUnit(
                notes=tuple(notes),
                slugs=tuple(slugs),
                dates=tuple(dates),
                content=content,
                word_units=current_words,
                part_index=None,
            )
        )
        chunks = []
        notes = []
        slugs = []
        dates = []
        current_words = base_words

    for item in items:
        if isinstance(item, _NoteDoc):
            rel_dir = item.entry.rel_dir.as_posix()
            slug = item.entry.slug
            date_iso = item.entry.date_iso or ""
            header = list(item.header_lines)
            body = list(item.body_lines)
            payload: list[str] | str = item.markdown
            words = item.word_units
        else:
            rel_dir, date_iso, body, words = item
            slug = ""
            header = shared_header or []
            payload = body
        if base_words + words <= max_words:
            if chunks and current_words + words > max_words:
                _flush()
            chunks.append(payload)
            notes.append(rel_dir)
            slugs.append(slug)
            dates.append(date_iso)
            current_words += words
        else:
            _flush()
            split_header = shared_header or header
            # Matches _normalize_note's [heading, "", "> Source: ...", ...]
            # slice layout so every split topic part repeats article provenance.
            if (
                shared_header
                and body[2:3]
                and body[2].startswith("> Source: ")
            ):
                split_header = [*shared_header, body[2]]
                body = [body[0], *body[3:]]
            split_parts = _split_document_with_counts(
                split_header, body, max_words=max_words
            )
            packed.extend(
                _PackedUnit(
                    notes=(rel_dir,),
                    slugs=(slug,),
                    dates=(date_iso,),
                    content=part_text,
                    word_units=part_words,
                    part_index=part_index,
                )
                for part_index, (part_text, part_words) in enumerate(
                    split_parts, 1
                )
            )
    _flush()
    return packed


def _shard(
    rel_path: str,
    group: str,
    notes: Sequence[str],
    dates: Sequence[str],
    content: str,
    word_units: int,
) -> ShardRecord:
    valid_dates = [date_str for date_str in dates if date_str]
    date_range = (
        (min(valid_dates), max(valid_dates)) if valid_dates else ("", "")
    )
    return ShardRecord(
        rel_path=rel_path,
        group=group,
        notes=tuple(dict.fromkeys(notes)),
        date_range=date_range,
        word_units=word_units,
        content=content,
    )


def _split_weeklies_essays(
    notes: list[_NoteDoc],
) -> tuple[list[_NoteDoc], list[_NoteDoc]]:
    weeklies = [note for note in notes if note.entry.category == "weekly"]
    essays = [note for note in notes if note.entry.category != "weekly"]
    return weeklies, essays


def _pack_essays(essays: list[_NoteDoc], max_words: int) -> list[ShardRecord]:
    ordered = sorted(
        essays,
        key=lambda note: (
            note.entry.category,
            note.entry.date_iso or "",
            note.entry.slug,
        ),
    )
    packed_units = _pack_units(ordered, max_words)
    is_multi_part = len(packed_units) > 1
    return [
        _shard(
            f"essays-part{idx}.md" if is_multi_part else "essays.md",
            "essays",
            unit.notes,
            unit.dates,
            unit.content,
            unit.word_units,
        )
        for idx, unit in enumerate(packed_units, 1)
    ]


def _group_by_year(weeklies: list[_NoteDoc]) -> dict[str, list[_NoteDoc]]:
    by_year: dict[str, list[_NoteDoc]] = {}
    for note in weeklies:
        year = note.entry.year or (note.entry.date_iso or "")[:4] or "misc"
        by_year.setdefault(year, []).append(note)
    return by_year


def pack_chronological_shards(
    notes: list[_NoteDoc], *, max_words: int
) -> list[ShardRecord]:
    """Pack Chinese notes chronologically by year plus ``essays.md``."""
    weeklies, essays = _split_weeklies_essays(notes)
    by_year = _group_by_year(weeklies)
    shards: list[ShardRecord] = []
    for year in sorted(by_year):
        ordered = sorted(
            by_year[year],
            key=lambda note: (note.entry.date_iso or "", note.entry.slug),
        )
        for seq, unit in enumerate(_pack_units(ordered, max_words), 1):
            span = (
                unit.slugs[0]
                if len(unit.slugs) == 1
                else f"{unit.slugs[0]}-{unit.slugs[-1]}"
            )
            suffix = (
                f"{unit.slugs[0]}-part{unit.part_index}"
                if unit.part_index is not None
                else span
            )
            shards.append(
                _shard(
                    f"{year}/til-zh-{year}-{seq:02d}-{suffix}.md",
                    year,
                    unit.notes,
                    unit.dates,
                    unit.content,
                    unit.word_units,
                )
            )
    return [*shards, *_pack_essays(essays, max_words)]


def pack_topic_shards(
    notes: list[_NoteDoc], *, base_url: str, max_words: int
) -> list[ShardRecord]:
    """Group sliced weekly articles by canonical topic slug plus ``essays.md``."""
    base = _normalize_base_url(base_url)
    weeklies, essays = _split_weeklies_essays(notes)
    article_blocks = {
        article: block_lines
        for note in weeklies
        for article, block_lines in note.article_blocks.items()
    }
    shards: list[ShardRecord] = []
    for bucket in tc.build_topic_buckets(article_blocks):
        headed_count = sum(
            not article.is_unheaded for article in bucket.articles
        )
        source_url = (
            f"{base}topics/{bucket.slug}/"
            if headed_count
            else f"{base}weekly/"
        )
        header_lines = [
            f"# {bucket.label}",
            "",
            f"> Source: {source_url}",
            f"> Topic: {bucket.label} ({bucket.slug}) | Articles: {headed_count}",
        ]
        items = [
            (
                article.rel_dir.as_posix(),
                article.date_iso,
                block_lines,
                sum(map(tc.count_word_units, block_lines)),
            )
            for article in bucket.articles
            if (block_lines := article_blocks.get(article))
        ]
        packed_units = _pack_units(
            items, max_words, shared_header=header_lines
        )
        is_multi_part = len(packed_units) > 1
        for idx, unit in enumerate(packed_units, 1):
            shard_path = f"topics/{bucket.slug}" + (
                f"/part-{idx:02d}.md" if is_multi_part else ".md"
            )
            shards.append(
                _shard(
                    shard_path,
                    f"topic:{bucket.slug}",
                    unit.notes,
                    unit.dates,
                    unit.content,
                    unit.word_units,
                )
            )
    return [*shards, *_pack_essays(essays, max_words)]


def _build_catalogs(
    bundle: _ExportBundle, local: bool = False
) -> tuple[str, str]:
    """Build ``llms.txt`` and ``llms-index.md`` in one shared pass."""
    zh_notes = bundle.zh_notes
    en_notes = bundle.en_notes
    base_url = bundle.base_url
    max_words = bundle.max_words
    total_articles = bundle.total_articles
    catalog_prefix = "" if local else base_url
    export_prefix = "" if local else f"{base_url}exports/"
    zh_weeklies, zh_essays = _split_weeklies_essays(zh_notes)
    en_weeklies, en_essays = _split_weeklies_essays(en_notes)
    escape_label = tc.escape_markdown_link_label

    def _sort_key(note: _NoteDoc) -> tuple[int, str]:
        entry = note.entry
        return (
            entry.weight,
            entry.slug
            if entry.category == "weekly"
            else entry.rel_dir.as_posix(),
        )

    txt_lines = [
        f"""# Today I Learned

> Bilingual technical knowledge archive and weekly reading digest (Chinese primary archive with selected English essays) covering generative AI, LLMs, robotics, autonomous driving, computer vision, machine learning, and computer systems.
> Canonical site: {base_url} | Chinese notes: {len(zh_notes)} ({len(zh_weeklies)} weekly digests, {total_articles} articles, {len(zh_essays)} topic essays) | English translations: {len(en_notes)}

## Machine-Readable Endpoints

- [Full Article Catalog (all {total_articles} weekly entries + essays)]({catalog_prefix}llms-index.md): Single-file Markdown index of every essay and weekly article with canonical anchors.
- [NotebookLM Sharded Markdown Pack (ZIP)]({export_prefix}{ZIP_FILENAME}): Word-budgeted Chinese Markdown shards (<= {max_words:,} word-units per file) for NotebookLM and Gemini upload.
- [Export Pack Manifest (JSON)]({export_prefix}manifest.json): Deterministic shard inventory, word-unit counts, and SHA-256 checksums.
- [RSS 2.0 Feed]({base_url}index.xml): Site-wide RSS 2.0 feed.
- [Atom 1.0 Feed]({base_url}atom.xml): Site-wide Atom 1.0 feed.

## Topic Essays
"""
    ]

    def _append_notes(
        group: list[_NoteDoc], is_weekly: bool, lang_tag: str = ""
    ) -> None:
        for note in sorted(group, key=_sort_key):
            md_url = _page_url(
                base_url, note.entry.rel_dir, note.lang, "index.md"
            )
            date_text = note.entry.date_iso or "unknown"
            desc_suffix = f": {note.description}" if note.description else ""
            if is_weekly:
                tag_suffix = f", {lang_tag}" if lang_tag else ""
                meta = f"{date_text}, {len(note.articles)} items{tag_suffix}"
            else:
                cat_label = tc.category_label(note.entry.category, note.lang)
                meta = f"{date_text}, {cat_label}, {note.lang}"
            txt_lines.append(
                f"- [{escape_label(note.title)}]({md_url}) ({meta}){desc_suffix}"
            )

    _append_notes(zh_essays, is_weekly=False)
    if en_essays:
        txt_lines.extend(["", "### English Translations", ""])
        _append_notes(en_essays, is_weekly=False)
    txt_lines.extend(["", "## Weekly Technical Reading Digests"])
    by_year = _group_by_year(zh_weeklies)
    for year in sorted(by_year, reverse=True):
        txt_lines.extend(["", f"### {year}", ""])
        _append_notes(by_year[year], is_weekly=True)
    if en_weeklies:
        txt_lines.extend(["", "### English Weekly Digests", ""])
        _append_notes(en_weeklies, is_weekly=True, lang_tag="en")

    idx_lines = [
        f"""# Today I Learned — Full Article Catalog

> Site: {base_url} | Overview: {catalog_prefix}llms.txt
> Topic essays: {len(zh_essays)} ZH / {len(en_essays)} EN | Weekly digests: {len(zh_weeklies)} ZH ({total_articles} items)

## Topic Essays
"""
    ]
    for group, lang_suffix in ((zh_essays, ""), (en_essays, " / EN")):
        for note in sorted(group, key=_sort_key):
            page_url = _page_url(base_url, note.entry.rel_dir, note.lang)
            cat_label = tc.category_label(note.entry.category, note.lang)
            date_text = note.entry.date_iso or "unknown"
            idx_lines.append(
                f"- [{cat_label}{lang_suffix}] "
                f"[{escape_label(note.title)}]({page_url}) "
                f"([Markdown]({page_url}index.md)) ({date_text})"
            )
    for section_heading, group, is_en in (
        ("## Weekly Digests", zh_weeklies, False),
        ("## English Weekly Digests", en_weeklies, True),
    ):
        if not group and is_en:
            continue
        idx_lines.extend(["", section_heading])
        fallback_label = "Other" if is_en else "其他"
        lang_tag = ", EN" if is_en else ""
        for note in sorted(group, key=_sort_key):
            page_url = _page_url(base_url, note.entry.rel_dir, note.lang)
            date_text = note.entry.date_iso or "unknown"
            idx_lines.append(
                f"\n### {note.entry.slug} ({date_text}{lang_tag}) — "
                f"{len(note.articles)} items\n"
                f"\nSource: [{escape_label(note.title)}]({page_url}) "
                f"| [Markdown]({page_url}index.md)\n"
            )
            for article in note.articles:
                primary_topic = (
                    article.h2_title
                    if article.h3_title == article.title
                    else article.h3_title
                )
                topic_tag = primary_topic or article.h2_title or fallback_label
                idx_lines.append(
                    f"- [{topic_tag}] [{escape_label(article.title)}]"
                    f"({page_url}#{article.anchor})"
                )
    return "\n".join(txt_lines) + "\n", "\n".join(idx_lines) + "\n"


def _build_pack_readme(
    *,
    base_url: str,
    group_by: str,
    max_words: int,
    max_shard_words: int,
    total_notes: int,
    total_articles: int,
    total_shards: int,
) -> str:
    """Build accurate README.txt bundled inside the NotebookLM ZIP archive."""
    folder_hint = (
        "one year folder per notebook"
        if group_by == "chronological"
        else "selected topics/ files"
    )
    source_note = (
        f"   (all {total_shards} shards fit within a single 50-source notebook, or upload {folder_hint})."
        if total_shards <= 50
        else f"   (this pack has {total_shards} shards, exceeding a single 50-source notebook; upload by subfolder or split across multiple notebooks)."
    )
    word_note = (
        f"3. Conservative word-unit estimate stays below NotebookLM's 500,000-word per-source cap (largest shard: {max_shard_words:,} word-units; default 380,000 leaves ~24% headroom) and preserves canonical source links and LaTeX math ($...$)."
        if max_shard_words <= 500_000
        else f"3. Largest shard is {max_shard_words:,} word-units, exceeding NotebookLM's 500,000-word per-source cap (re-export with --max-words <= 380000 for NotebookLM). Canonical source links and LaTeX math ($...$) are preserved."
    )
    return f"""Today I Learned — NotebookLM & LLM Markdown Pack
================================================

Canonical site : {base_url}
Grouping mode  : {group_by}
Word budget    : <= {max_words:,} conservative Unicode word-units / shard (largest: {max_shard_words:,})
Notes included : {total_notes} Chinese notes ({total_articles} weekly articles)
Total shards   : {total_shards} Markdown files

Usage with NotebookLM:
1. Unzip this archive locally.
2. Create a new notebook in NotebookLM and upload the .md shards
{source_note}
{word_note}

Usage with Gemini Web:
1. Upload llms-index.md (from the site root) for full-archive search, or individual year/topic .md shards.
2. See manifest.json for exact shard paths, date ranges, word counts, and SHA-256 checksums.
"""


def _write_safe(root: Path, rel_path: Path, data: str | bytes) -> None:
    """Write text or bytes under root while rejecting symlink dirs and files."""
    cur = root
    for part in rel_path.parent.parts:
        cur = cur / part
        if cur.is_symlink() or (cur.exists() and not cur.is_dir()):
            raise ValueError(f"Unsafe or symlinked directory: {cur}")
        cur.mkdir(exist_ok=True)
    target = cur / rel_path.name
    if target.is_symlink() or (target.exists() and target.is_dir()):
        raise ValueError(f"Refusing to overwrite symlink or dir: {target}")
    target.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)


def _write_zip_and_manifest(
    root: Path, subdir: Path, bundle: _ExportBundle
) -> dict[str, object]:
    """Build ZIP in memory, hash it, and safely write ZIP + manifest.json."""
    shard_entries: list[dict[str, object]] = []
    archive_files: dict[str, bytes] = {}
    total_words = 0
    max_shard_words = 0
    for shard in bundle.shards:
        if shard.rel_path in archive_files:
            raise ValueError(f"Duplicate shard path: {shard.rel_path}")
        raw_bytes = shard.content.encode("utf-8")
        total_words += shard.word_units
        max_shard_words = max(max_shard_words, shard.word_units)
        shard_entries.append(
            {
                "path": shard.rel_path,
                "group": shard.group,
                "notes": list(shard.notes),
                "date_range": [*shard.date_range],
                "word_units": shard.word_units,
                "bytes": len(raw_bytes),
                "sha256": hashlib.sha256(raw_bytes).hexdigest(),
            }
        )
        archive_files[shard.rel_path] = raw_bytes

    meta: dict[str, object] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "base_url": bundle.base_url,
        "language": "zh-cn",
        "group_by": bundle.group_by,
        "max_words": bundle.max_words,
        "total_notes": len(bundle.zh_notes),
        "total_articles": bundle.total_articles,
        "total_shards": len(bundle.shards),
        "total_word_units": total_words,
        "zip_filename": ZIP_FILENAME,
    }
    archive_files["README.txt"] = _build_pack_readme(
        base_url=bundle.base_url,
        group_by=bundle.group_by,
        max_words=bundle.max_words,
        max_shard_words=max_shard_words,
        total_notes=len(bundle.zh_notes),
        total_articles=bundle.total_articles,
        total_shards=len(bundle.shards),
    ).encode("utf-8")

    def _dump_json(obj: dict[str, object]) -> str:
        return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"

    archive_files["manifest.json"] = _dump_json(
        {**meta, "shards": shard_entries}
    ).encode("utf-8")
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(
        zip_buf, "w", compression=zipfile.ZIP_DEFLATED
    ) as zip_file:
        for name in sorted(archive_files):
            info = zipfile.ZipInfo(name, ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            zip_file.writestr(info, archive_files[name])
    zip_bytes = zip_buf.getvalue()
    external_manifest: dict[str, object] = {
        **meta,
        "zip_sha256": hashlib.sha256(zip_bytes).hexdigest(),
        "zip_bytes": len(zip_bytes),
        "shards": shard_entries,
    }
    llms_txt, llms_index = _build_catalogs(bundle, local=(subdir == Path(".")))
    _write_safe(root, Path("llms.txt"), llms_txt)
    _write_safe(root, Path("llms-index.md"), llms_index)
    _write_safe(root, subdir / ZIP_FILENAME, zip_bytes)
    _write_safe(root, subdir / "manifest.json", _dump_json(external_manifest))
    return external_manifest


def _prepare_bundle(
    repo_root: Path, base_url: str, max_words: int, group_by: str
) -> _ExportBundle:
    if max_words < MIN_MAX_WORDS:
        raise ValueError(
            f"max_words must be >= {MIN_MAX_WORDS}, got {max_words}"
        )
    if group_by not in ("chronological", "topic"):
        raise ValueError(f"Invalid group_by: {group_by!r}")
    base = _normalize_base_url(base_url)
    errors: list[str] = []
    notes = tc.discover_notes(repo_root, errors=errors)
    if errors:
        raise ValueError("; ".join(errors))
    routes = build_source_routes(repo_root, notes)
    zh_notes: list[_NoteDoc] = []
    en_notes: list[_NoteDoc] = []
    slice_for_topic = group_by == "topic"

    def _load_note(
        entry: tc.NoteEntry,
        source_file: Path,
        lang: str,
        slice_articles: bool = False,
    ) -> _NoteDoc:
        raw_text = source_file.read_text(encoding="utf-8")
        return _normalize_note(
            raw_text,
            repo_root,
            source_file,
            entry,
            lang,
            base,
            routes,
            slice_articles,
        )

    for entry in notes:
        if entry.zh_source is not None:
            zh_notes.append(
                _load_note(entry, entry.zh_source, "zh-cn", slice_for_topic)
            )
        if entry.en_source is not None and not entry.en_is_stub:
            en_notes.append(_load_note(entry, entry.en_source, "en"))
    if not (zh_notes or en_notes):
        raise ValueError("No publishable notes were discovered")
    total_articles = sum(
        len(note.articles)
        for note in zh_notes
        if note.entry.category == "weekly"
    )
    shards = (
        pack_chronological_shards(zh_notes, max_words=max_words)
        if group_by == "chronological"
        else pack_topic_shards(zh_notes, base_url=base, max_words=max_words)
    )
    return _ExportBundle(
        base_url=base,
        group_by=group_by,
        max_words=max_words,
        zh_notes=zh_notes,
        en_notes=en_notes,
        shards=shards,
        total_articles=total_articles,
    )


def _prepare_output_dir(path: Path, repo_root: Path, label: str) -> Path:
    return tc.validate_repo_output_dir(
        path, repo_root, label, protected_site_subdirs=_PROTECTED_SITE_SUBDIRS
    )


def _ensure_owned_exports_dir(dst_dir: Path) -> None:
    """Refuse to wipe a non-empty dir not created by ``export_local_pack``."""
    if not dst_dir.exists() or (
        dst_dir.is_dir() and not any(dst_dir.iterdir())
    ):
        return
    manifest_path = dst_dir / "manifest.json"
    shards_dir = dst_dir / "shards"
    try:
        is_owned = (
            dst_dir.is_dir()
            and not (manifest_path.is_symlink() or shards_dir.is_symlink())
            and manifest_path.is_file()
            and shards_dir.is_dir()
            and isinstance(
                data := json.loads(manifest_path.read_text("utf-8")), dict
            )
            and data.get("schema_version") == MANIFEST_SCHEMA_VERSION
            and data.get("zip_filename") == ZIP_FILENAME
            and isinstance(data.get("shards"), list)
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        is_owned = False
    if not is_owned:
        raise ValueError(
            f"Refusing to overwrite unowned exports dir: {dst_dir}"
        )


def export_site_llm_assets(
    *,
    repo_root: Path,
    site_out: Path,
    base_url: str = DEFAULT_BASE_URL,
    max_words: int = DEFAULT_MAX_WORDS,
    group_by: str = "chronological",
) -> dict[str, object]:
    """Emit all static LLM & NotebookLM assets directly into ``site_out``."""
    out_dir = _prepare_output_dir(site_out, repo_root, "Site output directory")
    out_dir.mkdir(parents=True, exist_ok=True)
    bundle = _prepare_bundle(repo_root, base_url, max_words, group_by)
    for note in bundle.zh_notes:
        _write_safe(out_dir, note.entry.rel_dir / "index.md", note.markdown)
    for note in bundle.en_notes:
        _write_safe(
            out_dir,
            Path("en") / note.entry.rel_dir / "index.md",
            note.markdown,
        )
    return _write_zip_and_manifest(out_dir, Path("exports"), bundle)


def export_local_pack(
    *,
    repo_root: Path,
    exports_dir: Path,
    base_url: str = DEFAULT_BASE_URL,
    max_words: int = DEFAULT_MAX_WORDS,
    group_by: str = "chronological",
) -> dict[str, object]:
    """Atomically stage and swap local shards, ZIP, manifest, and catalogs."""
    dst_dir = _prepare_output_dir(exports_dir, repo_root, "Exports directory")
    _ensure_owned_exports_dir(dst_dir)
    bundle = _prepare_bundle(repo_root, base_url, max_words, group_by)
    dst_dir.parent.mkdir(parents=True, exist_ok=True)
    dir_mode = (
        stat.S_IMODE(dst_dir.stat().st_mode) if dst_dir.is_dir() else 0o755
    )
    tmp_dir = Path(
        tempfile.mkdtemp(prefix=f".{dst_dir.name}.tmp.", dir=dst_dir.parent)
    )
    try:
        tmp_dir.chmod(dir_mode)
        shards_dir = tmp_dir / "shards"
        shards_dir.mkdir()
        for shard in bundle.shards:
            _write_safe(shards_dir, Path(shard.rel_path), shard.content)
        manifest = _write_zip_and_manifest(tmp_dir, Path("."), bundle)
        tc.locked_swap_directory(
            tmp_dir, dst_dir, validate_dst=_ensure_owned_exports_dir
        )
    except BaseException:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return manifest


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for site/export_llm.py."""
    parser = argparse.ArgumentParser(
        description="Export LLM Markdown & shards."
    )
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1]
    )
    output_group = parser.add_mutually_exclusive_group(required=True)
    output_group.add_argument("--site-out", type=Path)
    output_group.add_argument("--exports-dir", type=Path)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument(
        "--group-by",
        choices=("chronological", "topic"),
        default="chronological",
    )
    parser.add_argument("--max-words", type=int, default=DEFAULT_MAX_WORDS)
    args = parser.parse_args(argv)
    if args.max_words < MIN_MAX_WORDS:
        parser.error(
            f"--max-words must be >= {MIN_MAX_WORDS}, got {args.max_words}"
        )
    return args


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for exporting LLM and NotebookLM Markdown assets."""
    args = parse_args(argv)
    export_kwargs = {
        "repo_root": args.root.resolve(),
        "base_url": args.base_url,
        "max_words": args.max_words,
        "group_by": args.group_by,
    }
    try:
        if args.site_out is not None:
            manifest = export_site_llm_assets(
                site_out=args.site_out, **export_kwargs
            )
            target_label = f"site-out={args.site_out}"
        else:
            manifest = export_local_pack(
                exports_dir=args.exports_dir, **export_kwargs
            )
            target_label = f"exports-dir={args.exports_dir}"
    except (OSError, ValueError) as exc:
        print(f"[EXPORT] ERROR: {exc}", file=sys.stderr)
        return 1
    shards = manifest["shards"] if isinstance(manifest["shards"], list) else []
    max_shard_words = max(
        (int(shard["word_units"]) for shard in shards), default=0
    )
    print(
        f"[EXPORT] OK ({target_label}, group_by={manifest['group_by']}, "
        f"notes={manifest['total_notes']}, articles={manifest['total_articles']}, "
        f"shards={manifest['total_shards']}, max_shard_words={max_shard_words}, "
        f"zip_sha256={str(manifest['zip_sha256'])[:12]})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
