#!/usr/bin/env python3
"""Prepare repository Markdown notes into Hugo-ready per-language content trees.

Reads the GitHub-native repository layout without mutating any source files and
emits Hugo Leaf/Branch bundles under ``site/.build/content.{zh-cn,en}/``.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import html
import os
import re
import shutil
import sys
import tempfile
import unicodedata
import urllib.parse
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

REPO_GITHUB_URL = "https://github.com/corenel/today-i-learned"

NON_PUBLIC_TOP_DIRS = frozenset(
    {
        ".agents",
        ".git",
        ".venv",
        ".ruff_cache",
        ".pytest_cache",
        ".idea",
        ".vscode",
        "__pycache__",
        "exports",
        "htmlcov",
        "node_modules",
        "dist",
        "build",
    }
)
NON_PUBLIC_SITE_DIRS = frozenset(
    {".build", "public", "themes", ".bin", "resources"}
)

# Public tracked directories that are not TIL note categories.
EXCLUDED_TOP_DIRS = NON_PUBLIC_TOP_DIRS | {"site", "tests"}

CATEGORY_LABELS: dict[str, tuple[str, str]] = {
    "weekly": ("技术阅读汇总", "Technical Reading Summary"),
    "computer-system": ("计算机系统", "Computer System"),
    "generative-ai": ("生成式人工智能", "Generative AI"),
    "machine-learning": ("机器学习", "Machine Learning"),
    "robotics": ("机器人", "Robotics"),
}

STUB_MARKER = "> no translation available yet."

LANG_SWITCHER_LINES = frozenset(
    {
        "[English](README.md) | 简体中文",
        "English | [简体中文](README.zh-CN.md)",
    }
)

WEEKLY_YEAR_RE = re.compile(r"^\d{4}$")
WEEKLY_SLUG_RE = re.compile(r"^(?P<year>\d{4})W(?P<week>\d{2})$")
DATE_SLUG_RE = re.compile(
    r"^(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})(?:-|$)"
)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
TOC_HEADING_RE = re.compile(r"^##\s+(目录|Table of Contents)\s*$")
ANCHOR_LIST_ITEM_RE = re.compile(
    r"^[ \t]*[-*+]\s+"
    r"\[(?:[^\[\]\\\n]|\\.|\[(?:[^\[\]\\\n]|\\.)*\](?!\())+\]"
    r"\(#(?:[^)\\\n]|\\.)+\)\s*$"
)
LIST_ITEM_PREFIX_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
THEMATIC_BREAK_RE = re.compile(
    r"^[ ]{0,3}(?:-[ \t]*){3,}$"
    r"|^[ ]{0,3}(?:\*[ \t]*){3,}$"
    r"|^[ ]{0,3}(?:_[ \t]*){3,}$"
)
BLOCK_PREFIX_RE = re.compile(r"^[ \t>]*(?:[-*+]|\d+[.)])?[ \t]*")
FENCE_DELIM_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
MD_LINK_RE = re.compile(
    r"(?P<bang>!?)"
    r"\[(?P<text>(?:[^\[\]\\\n]|\\.|\[(?:[^\[\]\\\n]|\\.)*\](?!\())*)\]"
    r"\((?P<dest>(?:[^()\s\x00]|\([^()\s\x00]*\))+)"
    r"(?P<title>[ \t]+(?:\"(?:[^\"\\\n\x00]|\\[^\n\x00])*\"|'(?:[^'\\\n\x00]|\\[^\n\x00])*'))?\)"
)
WIKILINK_RE = re.compile(
    r"(?<![A-Za-z0-9_!\[\]])\[\[(?P<wikilink>[^\[\]\n\x00]+)\]\]"
)
INLINE_TOKEN_RE = re.compile(f"{MD_LINK_RE.pattern}|{WIKILINK_RE.pattern}")
LINK_DEST_SUFFIX_RE = re.compile(
    r"\((?P<dest>(?:[^()\s\x00]|\([^()\s\x00]*\))+)"
    r"(?P<title>[ \t]+(?:\"(?:[^\"\\\n\x00]|\\[^\n\x00])*\"|'(?:[^'\\\n\x00]|\\[^\n\x00])*'))?\)"
)
MALFORMED_SCHEME_RE = re.compile(
    r"^(?:ttps?|htps?|htpp|htp)://", re.IGNORECASE
)
WEEKLY_RUBRIC_HEADINGS = frozenset(
    {
        "专题",
        "有趣的事与物",
        "摘录",
        "学术研究",
        "技术与互联网",
        "软件与开发",
        "生成式人工智能",
        "人工智能",
        "计算机系统",
        "机器学习",
        "机器人",
        "播客",
        "其他",
        "Topics",
        "Interesting Things",
        "Academic Research",
        "Excerpts",
    }
)
BYLINE_RE = re.compile(r"^by\s+(?:@|\[@)", re.IGNORECASE)
_DEFAULT_SPAN_TOKEN_RE = re.compile(r"\x00:(\d+):\x00")


@dataclass(frozen=True)
class NoteEntry:
    """A single bilingual note directory discovered in the repository."""

    category: str
    rel_dir: Path  # Relative to repo root, e.g. weekly/2026/2026W48
    slug: str
    year: str | None  # Set for weekly notes, e.g. "2026"
    zh_source: Path | None
    en_source: Path | None
    en_is_stub: bool
    date_iso: str | None
    weight: int


@dataclass
class CheckReport:
    """Aggregated validation results from staging and source checks."""

    zh_notes: int = 0
    en_notes: int = 0
    en_stubs_omitted: int = 0
    categories: list[str] = field(default_factory=list)
    assets_linked: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class StageContext:
    """Shared repository state and error collector across document staging."""

    repo_root: Path
    source_routes: dict[Path, tuple[str, Path]]
    unpublished_stubs: set[Path]
    errors: list[str]


def category_label(slug: str, lang: str) -> str:
    """Return display title for a top-level category slug."""
    if slug in CATEGORY_LABELS:
        zh_label, en_label = CATEGORY_LABELS[slug]
        return zh_label if lang == "zh-cn" else en_label
    return slug.replace("-", " ").replace("_", " ").title()


def is_translation_stub(text: str) -> bool:
    """Return True if an English note file is an untranslated placeholder stub."""
    return any(
        line.strip().lower() == STUB_MARKER for line in text.splitlines()
    )


def parse_date_and_weight(
    slug: str, is_weekly: bool
) -> tuple[str | None, int]:
    """Deterministically derive ISO date and newest-first weight from directory slug."""
    if is_weekly:
        match = WEEKLY_SLUG_RE.match(slug)
        if match:
            year = int(match.group("year"))
            week = int(match.group("week"))
            try:
                monday = datetime.date.fromisocalendar(year, week, 1)
            except ValueError:
                return None, 0
            return monday.isoformat(), -int(monday.strftime("%Y%m%d"))
        return None, 0

    match = DATE_SLUG_RE.match(slug)
    if match:
        year = int(match.group("year"))
        month = int(match.group("month"))
        day = int(match.group("day"))
        try:
            iso_date = datetime.date(year, month, day).isoformat()
        except ValueError:
            iso_date = None
        return iso_date, -(year * 10000 + month * 100 + day)
    return None, 0


def _is_safe_repo_path(path: Path, root: Path) -> bool:
    """Return True if path stays within root with no symlink components."""
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
    return path.resolve().is_relative_to(root.resolve())


def _iter_safe_subdirs(
    parent: Path,
    repo_root: Path,
    label: str,
    errors: list[str] | None,
    *,
    exclude: frozenset[str] = frozenset(),
    name_re: re.Pattern[str] | None = None,
    skip_root_files: bool = False,
) -> Iterator[Path]:
    """Yield safe non-symlink subdirectories under parent, recording violations."""
    for child in sorted(parent.iterdir(), key=lambda p: p.name):
        if child.name.startswith(".") or child.name in exclude:
            continue
        if name_re is not None and not name_re.match(child.name):
            continue
        if not (child.is_dir() or child.is_symlink()):
            continue
        if skip_root_files and child.is_file():
            continue
        if not _is_safe_repo_path(child, repo_root):
            if errors is not None:
                errors.append(f"Symlinked {label} is not allowed: {child}")
            continue
        yield child


def discover_notes(
    repo_root: Path, *, errors: list[str] | None = None
) -> list[NoteEntry]:
    """Dynamically discover all weekly and topic note directories under repo_root."""
    notes: list[NoteEntry] = []

    for child in _iter_safe_subdirs(
        repo_root,
        repo_root,
        "category directory",
        errors,
        exclude=EXCLUDED_TOP_DIRS,
        skip_root_files=True,
    ):
        if child.name == "weekly":
            for year_dir in _iter_safe_subdirs(
                child,
                repo_root,
                "weekly year directory",
                errors,
                name_re=WEEKLY_YEAR_RE,
            ):
                for week_dir in _iter_safe_subdirs(
                    year_dir,
                    repo_root,
                    "note directory",
                    errors,
                ):
                    if WEEKLY_SLUG_RE.match(week_dir.name) is None:
                        if (
                            any(
                                p.exists() or p.is_symlink()
                                for p in (
                                    week_dir / "README.zh-CN.md",
                                    week_dir / "README.md",
                                )
                            )
                            and errors is not None
                        ):
                            errors.append(
                                "Malformed weekly directory name "
                                "(expected YYYYWww): "
                                f"{week_dir.relative_to(repo_root)}"
                            )
                        continue
                    entry = _build_note_entry(
                        repo_root=repo_root,
                        category="weekly",
                        note_dir=week_dir,
                        year=year_dir.name,
                        errors=errors,
                    )
                    if entry is not None:
                        notes.append(entry)
        else:
            for item_dir in _iter_safe_subdirs(
                child,
                repo_root,
                "note directory",
                errors,
            ):
                entry = _build_note_entry(
                    repo_root=repo_root,
                    category=child.name,
                    note_dir=item_dir,
                    year=None,
                    errors=errors,
                )
                if entry is not None:
                    notes.append(entry)

    return notes


def _build_note_entry(
    repo_root: Path,
    category: str,
    note_dir: Path,
    year: str | None,
    errors: list[str] | None = None,
) -> NoteEntry | None:
    sources: list[Path | None] = []
    for name in ("README.zh-CN.md", "README.md"):
        path = note_dir / name
        if not _is_safe_repo_path(path, repo_root):
            if errors is not None:
                errors.append(f"Symlinked note file is not allowed: {path}")
            sources.append(None)
        else:
            sources.append(path if path.is_file() else None)
    zh_source, en_source = sources

    if zh_source is None and en_source is None:
        return None

    en_is_stub = False
    if en_source is not None:
        en_is_stub = is_translation_stub(en_source.read_text(encoding="utf-8"))

    date_iso, weight = parse_date_and_weight(
        note_dir.name, is_weekly=(category == "weekly")
    )
    return NoteEntry(
        category=category,
        rel_dir=note_dir.relative_to(repo_root),
        slug=note_dir.name,
        year=year,
        zh_source=zh_source,
        en_source=en_source,
        en_is_stub=en_is_stub,
        date_iso=date_iso,
        weight=weight,
    )


def github_heading_slug(text: str) -> str:
    """Compute a GitHub / Hugo Goldmark (`autoHeadingIDType = "github"`) heading slug."""
    # Unescape common Markdown backslash escapes such as `let\_ros` -> `let_ros`.
    cleaned = re.sub(r"\\([\\`*_{}\[\]()#+\-.!])", r"\1", text.strip())
    # Strip inline code backticks and simple emphasis wrappers.
    cleaned = cleaned.replace("`", "")
    out: list[str] = []
    for ch in cleaned:
        if ch == " " or ch == "-":
            out.append("-")
        elif ch == "_":
            out.append("_")
        else:
            cat = unicodedata.category(ch)
            if cat[0] in ("L", "N"):
                out.append(ch.lower())
    return "".join(out)


def _is_escaped(text: str, idx: int) -> bool:
    """Return True if text[idx] is preceded by an odd number of backslashes."""
    backslashes = 0
    pos = idx - 1
    while pos >= 0 and text[pos] == "\\":
        backslashes += 1
        pos -= 1
    return backslashes % 2 == 1


def iter_markdown_lines(
    lines: Iterable[str],
) -> Iterator[tuple[str, bool]]:
    """Yield (line, is_prose) skipping fenced code and multi-line $$ blocks.

    Strips optional blockquote and list prefixes so nested fences (e.g.
    ``> ```shell`` or indented fences inside lists) are tracked accurately.
    """
    in_fence = False
    fence_char = ""
    fence_len = 0
    in_math = False

    for line in lines:
        raw_line = line.rstrip("\r\n")
        stripped = BLOCK_PREFIX_RE.sub("", raw_line).rstrip(" \t")

        if in_fence:
            if (
                stripped.startswith(fence_char * fence_len)
                and stripped.strip(fence_char) == ""
            ):
                in_fence = False
            yield line, False
            continue

        if in_math:
            if stripped.endswith("$$") and not _is_escaped(
                stripped, len(stripped) - 2
            ):
                in_math = False
            yield line, False
            continue

        m_fence = FENCE_DELIM_RE.match(stripped)
        if m_fence and not (
            m_fence.group(1)[0] == "`" and "`" in m_fence.group(2)
        ):
            in_fence = True
            fence_char = m_fence.group(1)[0]
            fence_len = len(m_fence.group(1))
            yield line, False
            continue

        if stripped.startswith("$$") and "$$" not in stripped[2:]:
            in_math = True
            yield line, False
            continue

        yield line, True


def collect_heading_slugs(markdown_text: str) -> dict[str, str]:
    """Map raw heading text (and stripped variants) to Goldmark GitHub heading IDs."""
    heading_map: dict[str, str] = {}
    seen_counts: dict[str, int] = {}

    for line, is_prose in iter_markdown_lines(markdown_text.splitlines()):
        if not is_prose:
            continue
        m_heading = HEADING_RE.match(line)
        if not m_heading:
            continue
        raw_title = m_heading.group(2).strip()
        base_slug = github_heading_slug(raw_title)
        if not base_slug:
            continue
        count = seen_counts.get(base_slug, 0)
        seen_counts[base_slug] = count + 1
        final_slug = base_slug if count == 0 else f"{base_slug}-{count}"
        heading_map.setdefault(raw_title, final_slug)
        normalized_key = re.sub(r"\s+", " ", raw_title)
        heading_map.setdefault(normalized_key, final_slug)

    return heading_map


def _clean_plain_text(text: str) -> str:
    """Strip lightweight inline Markdown syntax into clean single-line text."""
    cleaned = MD_LINK_RE.sub(
        lambda m: "" if m.group("bang") == "!" else m.group("text"),
        text,
    )
    cleaned = WIKILINK_RE.sub(
        lambda m: m.group("wikilink").split("|")[-1].lstrip("#").strip(),
        cleaned,
    )
    cleaned = re.sub(r"\\([\\`*_{}\[\]()#+\-.!])", r"\1", cleaned)
    cleaned = cleaned.replace("`", "")
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"__([^_]+)__", r"\1", cleaned)
    cleaned = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def extract_feed_outline(
    markdown_text: str,
    *,
    limit: int = 25,
) -> list[tuple[str, str]]:
    """Extract bounded weekly article outline items with deduplicated slugs.

    Prefers H4 (``####``) article headings used across weekly digests and falls
    back to non-rubric H3 headings only when a document has no H4 headings.
    """
    seen_counts: dict[str, int] = {}
    h4_items: list[tuple[str, str]] = []
    h3_fallback: list[tuple[str, str]] = []

    for line, is_prose in iter_markdown_lines(markdown_text.splitlines()):
        if not is_prose:
            continue
        m_heading = HEADING_RE.match(line)
        if not m_heading:
            continue
        level = len(m_heading.group(1))
        raw_title = m_heading.group(2).strip()
        base_slug = github_heading_slug(raw_title)
        if not base_slug:
            continue
        count = seen_counts.get(base_slug, 0)
        seen_counts[base_slug] = count + 1
        final_slug = base_slug if count == 0 else f"{base_slug}-{count}"

        clean_title = _clean_plain_text(raw_title)
        if not clean_title:
            continue
        if level == 4:
            h4_items.append((clean_title, final_slug))
        elif level == 3 and clean_title not in WEEKLY_RUBRIC_HEADINGS:
            h3_fallback.append((clean_title, final_slug))

    items = h4_items if h4_items else h3_fallback
    return items[:limit]


def _truncate_text(text: str, max_len: int) -> str:
    """Truncate text cleanly to at most max_len characters."""
    if len(text) <= max_len:
        return text
    if max_len <= 1:
        return text[:max_len]
    cut = text[: max_len - 1]
    if cut[-1].isascii() and cut[-1].isalnum() and " " in cut:
        last_space = cut.rfind(" ")
        if last_space >= max(0, len(cut) - 30):
            cut = cut[:last_space]
    return cut.rstrip(" 、,;；:：-—") + "…"


def extract_description(
    lines: list[str],
    *,
    is_weekly: bool,
    outline: list[tuple[str, str]],
    lang: str,
    max_len: int = 180,
) -> str:
    """Derive a clean single-line summary for HTML meta tags and feeds."""
    if is_weekly and outline:
        sep = "、" if lang == "zh-cn" else ", "
        suffix = " 等技术阅读汇总" if lang == "zh-cn" else ", and more."
        picked: list[str] = []
        budget = max_len - len(suffix)
        for text, _ in outline:
            candidate = sep.join([*picked, text])
            if picked and len(candidate) > budget:
                break
            picked.append(text)
            if len(candidate) >= budget:
                break
        summary = sep.join(picked)
        if len(outline) > len(picked):
            summary = _truncate_text(summary, max(1, budget)) + suffix
        return _truncate_text(summary, max_len)

    paragraph_parts: list[str] = []
    for line, is_prose in iter_markdown_lines(lines):
        if not is_prose:
            if paragraph_parts:
                break
            continue
        stripped = line.strip()
        if not stripped:
            if paragraph_parts:
                break
            continue
        if (
            HEADING_RE.match(stripped)
            or BYLINE_RE.match(stripped)
            or stripped.startswith((">", "|", "<", "!["))
            or THEMATIC_BREAK_RE.match(stripped)
            or LIST_ITEM_PREFIX_RE.match(stripped)
        ):
            if paragraph_parts:
                break
            continue
        paragraph_parts.append(stripped)

    if paragraph_parts:
        plain = _clean_plain_text(" ".join(paragraph_parts))
        if plain:
            return _truncate_text(plain, max_len)

    if outline:
        sep = "、" if lang == "zh-cn" else ", "
        return _truncate_text(sep.join(t for t, _ in outline[:5]), max_len)
    return ""


def extract_title_and_normalize_h1(
    lines: list[str], fallback: str
) -> tuple[str, list[str]]:
    """Extract document title and ensure the leading title heading is an H1."""
    out = list(lines)
    for idx, line in enumerate(out):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("# "):
            title = stripped[2:].strip()
            return title, out
        if stripped.startswith("## "):
            title = stripped[3:].strip()
            out[idx] = f"# {title}"
            return title, out
        break

    # Fallback scan for first H1 anywhere outside code fences and math blocks.
    for line, is_prose in iter_markdown_lines(out):
        if is_prose and line.startswith("# "):
            return line[2:].strip(), out
    return fallback, out


def strip_language_switcher(lines: list[str]) -> list[str]:
    """Remove the uniform line-3 repository language switcher near the top of a file."""
    out = list(lines)
    limit = min(len(out), 10)
    for idx in range(limit):
        if out[idx].strip() in LANG_SWITCHER_LINES:
            del out[idx]
            # Collapse duplicate blank lines left behind.
            if (
                idx < len(out)
                and out[idx].strip() == ""
                and idx > 0
                and out[idx - 1].strip() == ""
            ):
                del out[idx]
            break
    return out


def _consume_complete_anchor_list(
    lines: list[str], prose_flags: list[bool], list_start: int
) -> int | None:
    """Return end index of a complete top-level anchor list, or None if partial."""
    n = len(lines)
    if list_start >= n or not prose_flags[list_start]:
        return None
    first_line = lines[list_start]
    leading = first_line[: len(first_line) - len(first_line.lstrip(" \t"))]
    if "\t" in leading or len(leading) >= 4:
        return None
    if not ANCHOR_LIST_ITEM_RE.match(first_line):
        return None

    end = list_start
    while (
        end < n
        and prose_flags[end]
        and (ANCHOR_LIST_ITEM_RE.match(lines[end]) or lines[end].strip() == "")
    ):
        end += 1

    if end == n:
        return end
    if prose_flags[end] and HEADING_RE.match(lines[end]):
        return end
    if (
        lines[end - 1].strip() == ""
        and not lines[end].startswith(("  ", "\t"))
        and (
            THEMATIC_BREAK_RE.match(lines[end])
            or not LIST_ITEM_PREFIX_RE.match(lines[end])
        )
    ):
        return end
    return None


def _can_start_bare_anchor_list(lines: list[str], idx: int) -> bool:
    """Return True if line idx can start a standalone top-of-note anchor list."""
    if idx == 0:
        return True
    if lines[idx - 1].strip() != "":
        return False
    prev = idx - 2
    while prev >= 0 and lines[prev].strip() == "":
        prev -= 1
    if prev < 0:
        return True
    prev_line = lines[prev]
    if prev_line.startswith(("  ", "\t")):
        return False
    return bool(
        THEMATIC_BREAK_RE.match(prev_line)
        or not LIST_ITEM_PREFIX_RE.match(prev_line)
    )


def strip_embedded_note_toc(lines: list[str]) -> list[str]:
    """Strip duplicate top-of-note inline TOC blocks (both headed and bare anchor lists)."""
    out = list(lines)
    n = len(out)
    scan_limit = min(n, 35)
    prose_flags = [is_prose for _, is_prose in iter_markdown_lines(out)]

    # Pattern 1: Explicit `## 目录` or `## Table of Contents` followed by anchor list.
    for idx in range(scan_limit):
        if not prose_flags[idx]:
            continue
        if TOC_HEADING_RE.match(out[idx].strip()):
            list_start = idx + 1
            while (
                list_start < n
                and prose_flags[list_start]
                and out[list_start].strip() == ""
            ):
                list_start += 1
            end = _consume_complete_anchor_list(out, prose_flags, list_start)
            if end is not None:
                # Trim trailing blank lines cleanly, leaving at most one separator.
                while end < n and prose_flags[end] and out[end].strip() == "":
                    end += 1
                return out[:idx] + out[end:]
            break

    # Pattern 2: Bare `- [Title](#anchor)` list near top (before any H2 section).
    for idx in range(min(n, 20)):
        if not prose_flags[idx]:
            continue
        stripped = out[idx].strip()
        if stripped.startswith("## "):
            break
        if not _can_start_bare_anchor_list(out, idx):
            continue
        end = _consume_complete_anchor_list(out, prose_flags, idx)
        if end is not None:
            return out[:idx] + out[end:]

    return out


def transform_prose_only(
    markdown_text: str, transform_fn: Callable[[str], str]
) -> str:
    """Normalize inline math and apply transform_fn only to prose segments."""
    result: list[str] = []
    for line, is_prose in iter_markdown_lines(
        markdown_text.splitlines(keepends=True)
    ):
        if not is_prose:
            result.append(line)
        else:
            result.append(_transform_inline_segments(line, transform_fn))
    return "".join(result)


def _find_unescaped_token(line: str, start: int, token: str) -> int:
    """Return index of the next unescaped occurrence of token, or -1."""
    pos = start
    while True:
        idx = line.find(token, pos)
        if idx == -1 or not _is_escaped(line, idx):
            return idx
        pos = idx + 1


def _transform_inline_segments(
    line: str, prose_fn: Callable[[str], str]
) -> str:
    """Transform prose in one line while protecting code spans and math.

    Protects multi-backtick code spans, single-line ``$$...$$``, and existing
    ``\\(...\\)`` verbatim. Disambiguates inline ``$...$`` using Pandoc's
    ``tex_math_dollars`` rules with nearest-unescaped-``$`` abort so currency
    figures and stray ``$`` tokens stay literal while valid inline math is
    rewritten to ``\\(...\\)`` and shielded from ``prose_fn``.
    """
    if "`" not in line and "$" not in line and r"\(" not in line:
        return prose_fn(line)

    sentinel = "\x00"
    while sentinel in line:
        sentinel += "\x00"

    masked: list[str] = []
    protected: list[str] = []
    pos = 0
    length = len(line)
    prose_start = 0

    def _stash(span: str) -> None:
        idx = len(protected)
        protected.append(span)
        masked.append(f"{sentinel}:{idx}:{sentinel}")

    while pos < length:
        ch = line[pos]

        # 1. Multi-backtick inline code spans.
        if ch == "`" and not _is_escaped(line, pos):
            run_end = pos
            while run_end < length and line[run_end] == "`":
                run_end += 1
            tick_len = run_end - pos
            delim = "`" * tick_len
            search_pos = run_end
            close_idx = -1
            while search_pos < length:
                found = line.find(delim, search_pos)
                if found == -1:
                    break
                before_ok = found == run_end or line[found - 1] != "`"
                after_pos = found + tick_len
                after_ok = after_pos == length or line[after_pos] != "`"
                if before_ok and after_ok:
                    close_idx = found
                    break
                search_pos = found + 1
            if close_idx != -1:
                if prose_start < pos:
                    masked.append(line[prose_start:pos])
                code_end = close_idx + tick_len
                _stash(line[pos:code_end])
                pos = prose_start = code_end
                continue
            pos = run_end
            continue

        # 1b. Skip Markdown link/image destinations & titles `(dest "title")`
        # so `$...$` inside URLs or titles is never rewritten or masked.
        if (
            ch == "]"
            and not _is_escaped(line, pos)
            and pos + 1 < length
            and line[pos + 1] == "("
        ):
            m_dest = LINK_DEST_SUFFIX_RE.match(line, pos + 1)
            if m_dest:
                pos = m_dest.end()
                continue

        # 2. Existing \(...\) inline math spans.
        if line.startswith(r"\(", pos) and not _is_escaped(line, pos):
            close_idx = _find_unescaped_token(line, pos + 2, r"\)")
            if close_idx != -1:
                if prose_start < pos:
                    masked.append(line[prose_start:pos])
                math_end = close_idx + 2
                _stash(line[pos:math_end])
                pos = prose_start = math_end
                continue
            pos += 2
            continue

        # 3. Single-line $$...$$ display math or disambiguated inline $...$.
        if ch == "$" and not _is_escaped(line, pos):
            if line.startswith("$$", pos):
                close_idx = _find_unescaped_token(line, pos + 2, "$$")
                if close_idx != -1:
                    if prose_start < pos:
                        masked.append(line[prose_start:pos])
                    math_end = close_idx + 2
                    _stash(line[pos:math_end])
                    pos = prose_start = math_end
                    continue
                pos += 2
                continue

            # Opening $ cannot be followed by whitespace or end-of-line.
            if pos + 1 >= length or line[pos + 1].isspace():
                pos += 1
                continue

            close_idx = _find_unescaped_token(line, pos + 1, "$")
            if close_idx == -1:
                pos += 1
                continue

            # Abort if an unescaped backtick lies between the two `$` tokens,
            # or if the next $ is $$, preceded by whitespace, or followed by a
            # digit so code spans and currency figures stay literal.
            crosses_backtick = any(
                line[i] == "`" and not _is_escaped(line, i)
                for i in range(pos + 1, close_idx)
            )
            is_double = close_idx + 1 < length and line[close_idx + 1] == "$"
            preceded_by_ws = line[close_idx - 1].isspace()
            followed_by_digit = (
                close_idx + 1 < length and "0" <= line[close_idx + 1] <= "9"
            )
            if (
                crosses_backtick
                or is_double
                or preceded_by_ws
                or followed_by_digit
            ):
                pos += 1
                continue

            if prose_start < pos:
                masked.append(line[prose_start:pos])
            _stash(r"\(" + line[pos + 1 : close_idx] + r"\)")
            pos = prose_start = close_idx + 1
            continue

        pos += 1

    if not protected:
        return prose_fn(line)

    if prose_start < length:
        masked.append(line[prose_start:])

    transformed = prose_fn("".join(masked))
    token_re = (
        _DEFAULT_SPAN_TOKEN_RE
        if sentinel == "\x00"
        else re.compile(rf"{re.escape(sentinel)}:(\d+):{re.escape(sentinel)}")
    )
    return token_re.sub(lambda m: protected[int(m.group(1))], transformed)


def compute_relative_site_url(
    source_rel_dir: Path | None,
    source_lang: str,
    target_rel_dir: Path,
    target_lang: str,
    fragment: str = "",
) -> str:
    """Compute a subpath-safe relative URL between two Hugo bundle directories."""
    src_parts: list[str] = []
    if source_lang == "en":
        src_parts.append("en")
    if source_rel_dir is not None and source_rel_dir != Path("."):
        src_parts.extend(source_rel_dir.parts)

    tgt_parts: list[str] = []
    if target_lang == "en":
        tgt_parts.append("en")
    if target_rel_dir != Path("."):
        tgt_parts.extend(target_rel_dir.parts)

    src_virtual = "/" + "/".join(src_parts) if src_parts else "/"
    tgt_virtual = "/" + "/".join(tgt_parts) if tgt_parts else "/"
    rel = os.path.relpath(tgt_virtual, src_virtual)
    rel_posix = rel.replace(os.sep, "/")
    if rel_posix == ".":
        url = "./"
    else:
        url = rel_posix.rstrip("/") + "/"
    return f"{url}{fragment}"


def build_source_routes(
    repo_root: Path, notes: list[NoteEntry]
) -> tuple[dict[Path, tuple[str, Path]], set[Path]]:
    """Map staged source Markdown files to ``(lang, bundle_rel_dir)`` routes."""
    source_routes: dict[Path, tuple[str, Path]] = {}
    unpublished_stubs: set[Path] = set()

    for root_name, lang in (("README.zh-CN.md", "zh-cn"), ("README.md", "en")):
        root_file = repo_root / root_name
        if _is_safe_repo_path(root_file, repo_root) and root_file.is_file():
            source_routes[Path(root_name)] = (lang, Path("."))

    for entry in notes:
        if entry.zh_source is not None:
            source_routes[entry.rel_dir / "README.zh-CN.md"] = (
                "zh-cn",
                entry.rel_dir,
            )
        if entry.en_source is not None:
            en_rel = entry.rel_dir / "README.md"
            if not entry.en_is_stub:
                source_routes[en_rel] = ("en", entry.rel_dir)
            elif entry.zh_source is not None:
                source_routes[en_rel] = ("zh-cn", entry.rel_dir)
            else:
                unpublished_stubs.add(en_rel)

    return source_routes, unpublished_stubs


def _is_non_public_repo_path(rel_path: Path) -> bool:
    """Return True if a repo-relative path belongs to a local or ignored tree."""
    parts = rel_path.parts
    if not parts:
        return False
    if parts[0] in NON_PUBLIC_TOP_DIRS:
        return True
    if (
        parts[0] == "site"
        and len(parts) > 1
        and parts[1] in NON_PUBLIC_SITE_DIRS
    ):
        return True
    return "__pycache__" in parts


def _validate_local_image(
    dest: str,
    *,
    source_file: Path,
    source_rel_dir: Path | None,
    rel_source: Path,
    broken_links_out: list[str],
) -> None:
    """Validate a local relative image path in a staged Markdown document."""
    if MALFORMED_SCHEME_RE.match(dest):
        broken_links_out.append(f"{rel_source}: malformed URL scheme `{dest}`")
        return

    if dest.lower().startswith(
        ("http://", "https://", "data:", "blob:", "#", "/")
    ):
        return

    if source_rel_dir is None or source_rel_dir == Path("."):
        broken_links_out.append(
            "Local relative image is not supported on root landing "
            f"page {rel_source}: {dest}"
        )
        return

    path_part = urllib.parse.urlsplit(dest).path
    unquoted = urllib.parse.unquote(path_part)
    rel_path = Path(unquoted)
    candidate = source_file.parent / rel_path
    parts = rel_path.parts
    is_valid_asset = (
        not unquoted.endswith("/")
        and not rel_path.is_absolute()
        and not any(part == ".." for part in parts)
        and len(parts) >= 2
        and parts[0].endswith(".assets")
        and not any(part.startswith(".") for part in parts)
        and _is_safe_repo_path(candidate, source_file.parent)
        and candidate.is_file()
    )
    if not is_valid_asset:
        broken_links_out.append(
            f"{rel_source}: broken or invalid relative image `{dest}`"
        )


def _replace_wikilink(
    match: re.Match[str], heading_slugs: dict[str, str]
) -> str:
    """Rewrite an Obsidian [[wikilink]] match into an anchor or styled span."""
    inner = match.group("wikilink").strip()
    if not inner:
        return match.group(0)

    # Intra-page heading wikilink: [[#Heading]] or [[#Heading|Alias]]
    if inner.startswith("#"):
        target_heading, has_pipe, alias = inner[1:].partition("|")
        target_heading = target_heading.strip()
        display = (
            alias.strip() if has_pipe and alias.strip() else target_heading
        )
        slug = heading_slugs.get(target_heading) or heading_slugs.get(
            re.sub(r"\s+", " ", target_heading)
        )
        escaped = html.escape(display)
        if slug:
            return (
                f'<a class="til-anchor-wikilink" href="#{slug}">{escaped}</a>'
            )
        return f'<span class="til-wikilink">{escaped}</span>'

    # External Obsidian note link: [[Target]] or [[path/to/Note|Alias]]
    if "|" in inner:
        left, right = inner.split("|", 1)
        # Only treat `|` as an alias separator when the target contains `/`;
        # Chinese podcast episode titles often contain a literal `|`.
        if "/" in left and right.strip():
            display = right.strip()
        else:
            display = inner
    else:
        display = inner

    return f'<span class="til-wikilink">{html.escape(display)}</span>'


def rewrite_links_and_wikilinks(
    markdown_text: str,
    *,
    repo_root: Path,
    source_file: Path,
    source_rel_dir: Path | None,
    source_lang: str,
    source_routes: dict[Path, tuple[str, Path]],
    unpublished_stubs: set[Path],
    heading_slugs: dict[str, str],
    broken_links_out: list[str],
) -> str:
    """Rewrite relative links, Obsidian [[wikilinks]], and inline $...$ math in prose."""
    resolved_root = repo_root.resolve()
    try:
        rel_source = source_file.resolve().relative_to(resolved_root)
    except ValueError:
        rel_source = source_file

    def _replace_md_link(match: re.Match[str]) -> str:
        bang = match.group("bang")
        text = match.group("text")
        dest = match.group("dest")
        title_part = match.group("title") or ""

        # Validate local relative image links without rewriting their syntax.
        if bang == "!":
            _validate_local_image(
                dest,
                source_file=source_file,
                source_rel_dir=source_rel_dir,
                rel_source=rel_source,
                broken_links_out=broken_links_out,
            )
            return match.group(0)

        # Reject obvious typo URL schemes such as `ttps://` or `htp://`.
        if MALFORMED_SCHEME_RE.match(dest):
            broken_links_out.append(
                f"{rel_source}: malformed URL scheme `{dest}`"
            )
            return match.group(0)

        # Never rewrite external/anchor/mailto links.
        if dest.startswith(("http://", "https://", "mailto:", "#", "/")):
            return match.group(0)

        parsed = urllib.parse.urlsplit(dest)
        path_part = parsed.path
        query = f"?{parsed.query}" if parsed.query else ""
        fragment = f"#{parsed.fragment}" if parsed.fragment else ""
        suffix = f"{query}{fragment}"
        decoded_path = urllib.parse.unquote(path_part)
        if not (
            path_part.lower().endswith(".md")
            or Path(decoded_path).name == "LICENSE"
        ):
            return match.group(0)

        raw_candidate = source_file.parent / decoded_path
        norm_root = Path(os.path.normpath(repo_root))
        norm_candidate = Path(os.path.normpath(raw_candidate))
        has_raw_symlink = False
        cur_step = source_file.parent
        for part in Path(decoded_path).parts:
            cur_step = cur_step / part
            if part not in (".", "..") and cur_step.is_symlink():
                has_raw_symlink = True
                break
        if has_raw_symlink or not _is_safe_repo_path(
            norm_candidate, norm_root
        ):
            broken_links_out.append(
                f"{rel_source}: symlinked or escaping link target `{dest}`"
            )
            return match.group(0)

        resolved = norm_candidate.resolve()
        try:
            rel_resolved = resolved.relative_to(resolved_root)
        except ValueError:
            broken_links_out.append(
                f"{rel_source}: broken relative link `{dest}`"
            )
            return match.group(0)

        if not resolved.is_file():
            broken_links_out.append(
                f"{rel_source}: broken relative link `{dest}`"
            )
            return match.group(0)

        if rel_resolved in source_routes:
            target_lang, target_dir = source_routes[rel_resolved]
            new_url = compute_relative_site_url(
                source_rel_dir=source_rel_dir,
                source_lang=source_lang,
                target_rel_dir=target_dir,
                target_lang=target_lang,
                fragment=suffix,
            )
            return f"[{text}]({new_url}{title_part})"

        if rel_resolved in unpublished_stubs or _is_non_public_repo_path(
            rel_resolved
        ):
            broken_links_out.append(
                f"{rel_source}: invalid link target `{dest}`"
            )
            return match.group(0)

        quoted_path = urllib.parse.quote(rel_resolved.as_posix(), safe="/")
        return (
            f"[{text}]({REPO_GITHUB_URL}/blob/master/"
            f"{quoted_path}{suffix}{title_part})"
        )

    def _replace_token(match: re.Match[str]) -> str:
        if match.group("wikilink") is not None:
            return _replace_wikilink(match, heading_slugs)
        return _replace_md_link(match)

    def _transform_segment(segment: str) -> str:
        if "[" not in segment:
            return segment
        return INLINE_TOKEN_RE.sub(_replace_token, segment)

    return transform_prose_only(markdown_text, _transform_segment)


def yaml_quote(value: str) -> str:
    """Safely format a single-line scalar string for YAML frontmatter."""
    cleaned = (
        value.replace("\r", " ")
        .replace("\n", " ")
        .replace("\t", " ")
        .replace("\u2028", " ")
        .replace("\u2029", " ")
    )
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def build_frontmatter(
    *,
    title: str,
    link_title: str | None = None,
    description: str | None = None,
    date_iso: str | None = None,
    weight: int | None = None,
    translation_key: str | None = None,
    source_path: str | None = None,
    category_label_value: str | None = None,
    year: str | None = None,
    feed_outline: list[tuple[str, str]] | None = None,
    book_collapse_section: bool | None = None,
) -> str:
    """Serialize deterministic YAML frontmatter."""
    lines = ["---", f"title: {yaml_quote(title)}"]
    if link_title:
        lines.append(f"linkTitle: {yaml_quote(link_title)}")
    if description:
        lines.append(f"description: {yaml_quote(description)}")
    if date_iso:
        lines.append(f"date: {date_iso}")
    if weight is not None:
        lines.append(f"weight: {weight}")
    if translation_key:
        lines.append(f"translationKey: {yaml_quote(translation_key)}")
    if source_path:
        lines.append(f"sourcePath: {yaml_quote(source_path)}")
    if category_label_value:
        lines.append(f"categoryLabel: {yaml_quote(category_label_value)}")
    if year:
        lines.append(f"year: {yaml_quote(year)}")
    if feed_outline:
        lines.append("feedOutline:")
        for item_text, item_anchor in feed_outline:
            lines.append(f"  - text: {yaml_quote(item_text)}")
            lines.append(f"    anchor: {yaml_quote(item_anchor)}")
    if book_collapse_section is not None:
        lines.append(
            f"bookCollapseSection: {'true' if book_collapse_section else 'false'}"
        )
    lines.append("---")
    return "\n".join(lines) + "\n\n"


def link_note_assets(
    source_dir: Path,
    dest_dir: Path,
    *,
    errors: list[str] | None = None,
) -> int:
    """Hardlink (with copy fallback) sibling *.assets/ files while rejecting symlinks."""
    linked = 0
    for asset_dir in sorted(source_dir.iterdir(), key=lambda p: p.name):
        if not asset_dir.name.endswith(".assets"):
            continue
        if not _is_safe_repo_path(asset_dir, source_dir):
            if errors is not None:
                errors.append(
                    f"Symlinked asset directory is not allowed: {asset_dir}"
                )
            continue
        if not asset_dir.is_dir():
            continue

        target_asset_dir = dest_dir / asset_dir.name
        for item in sorted(asset_dir.rglob("*")):
            rel_item = item.relative_to(asset_dir)
            if any(part.startswith(".") for part in rel_item.parts):
                continue
            if not _is_safe_repo_path(item, asset_dir):
                if errors is not None:
                    errors.append(
                        f"Symlinked or escaping asset is not allowed: {item}"
                    )
                continue
            if item.is_dir() or not item.is_file():
                continue
            out_file = target_asset_dir / rel_item
            out_file.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(item, out_file)
            except OSError:
                shutil.copy2(item, out_file)
            linked += 1
    return linked


def stage_single_document(
    ctx: StageContext,
    *,
    source_file: Path,
    dest_file: Path,
    source_rel_dir: Path | None,
    lang: str,
    is_root_home: bool,
    fallback_title: str,
    translation_key: str,
    link_title: str | None = None,
    date_iso: str | None = None,
    weight: int | None = None,
    category_label_value: str | None = None,
    year: str | None = None,
    is_weekly: bool = False,
) -> str:
    """Transform and write one Markdown document into the staged Hugo content tree."""
    raw_text = source_file.read_text(encoding="utf-8")
    lines = raw_text.splitlines()

    title, lines = extract_title_and_normalize_h1(
        lines, fallback=fallback_title
    )
    lines = strip_language_switcher(lines)
    if not is_root_home:
        lines = strip_embedded_note_toc(lines)

    body = "\n".join(lines).lstrip("\n") + "\n"
    heading_slugs = collect_heading_slugs(body)
    outline = extract_feed_outline(body) if is_weekly else []
    description = extract_description(
        lines,
        is_weekly=is_weekly,
        outline=outline,
        lang=lang,
    )
    body = rewrite_links_and_wikilinks(
        body,
        repo_root=ctx.repo_root,
        source_file=source_file,
        source_rel_dir=source_rel_dir,
        source_lang=lang,
        source_routes=ctx.source_routes,
        unpublished_stubs=ctx.unpublished_stubs,
        heading_slugs=heading_slugs,
        broken_links_out=ctx.errors,
    )

    try:
        source_path = (
            source_file.resolve()
            .relative_to(ctx.repo_root.resolve())
            .as_posix()
        )
    except ValueError:
        source_path = None

    frontmatter = build_frontmatter(
        title=title,
        link_title=link_title,
        description=description or None,
        date_iso=date_iso,
        weight=weight,
        translation_key=translation_key,
        source_path=source_path,
        category_label_value=category_label_value,
        year=year,
        feed_outline=outline or None,
    )
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    dest_file.write_text(frontmatter + body, encoding="utf-8")
    return title


def _stage_note_variant(
    ctx: StageContext,
    *,
    entry: NoteEntry,
    source_file: Path,
    content_dir: Path,
    lang: str,
) -> tuple[str, int]:
    """Stage one language variant of a note bundle and link its assets."""
    dest_bundle = content_dir / entry.rel_dir
    note_year = entry.year or (entry.date_iso[:4] if entry.date_iso else None)
    title = stage_single_document(
        ctx,
        source_file=source_file,
        dest_file=dest_bundle / "index.md",
        source_rel_dir=entry.rel_dir,
        lang=lang,
        is_root_home=False,
        fallback_title=entry.slug,
        link_title=entry.slug if entry.category == "weekly" else None,
        date_iso=entry.date_iso,
        weight=entry.weight,
        translation_key=entry.rel_dir.as_posix(),
        category_label_value=category_label(entry.category, lang),
        year=note_year,
        is_weekly=(entry.category == "weekly"),
    )
    if not title.strip():
        ctx.errors.append(f"Empty title extracted for {source_file}")
    linked = link_note_assets(
        ctx.repo_root / entry.rel_dir,
        dest_bundle,
        errors=ctx.errors,
    )
    return title, linked


def write_section_indexes(
    *,
    content_dir: Path,
    lang: str,
    staged_entries: list[tuple[NoteEntry, str]],
) -> None:
    """Generate clean branch-bundle _index.md files for all populated sections and years."""
    by_category: dict[str, list[tuple[NoteEntry, str]]] = {}
    for entry, title in staged_entries:
        by_category.setdefault(entry.category, []).append((entry, title))

    non_weekly_cats = sorted(cat for cat in by_category if cat != "weekly")
    cat_weights: dict[str, int] = {"weekly": 10}
    for idx, cat in enumerate(non_weekly_cats):
        cat_weights[cat] = 20 + idx * 10

    for cat, items in by_category.items():
        cat_title = category_label(cat, lang)
        if cat == "weekly":
            by_year: dict[str, list[tuple[NoteEntry, str]]] = {}
            for entry, title in items:
                if entry.year:
                    by_year.setdefault(entry.year, []).append((entry, title))

            sorted_years = sorted(by_year.keys(), reverse=True)
            latest_year = sorted_years[0] if sorted_years else None

            # Top-level weekly/_index.md
            weekly_lines = [f"# {cat_title}", ""]
            for yr in sorted_years:
                yr_count = len(by_year[yr])
                label = (
                    f"{yr} 年（{yr_count} 篇）"
                    if lang == "zh-cn"
                    else f"{yr} ({yr_count} notes)"
                )
                weekly_lines.append(f"- [{label}]({yr}/)")
            weekly_fm = build_frontmatter(
                title=cat_title,
                weight=cat_weights[cat],
                translation_key="section/weekly",
                book_collapse_section=False,
            )
            weekly_index = content_dir / "weekly" / "_index.md"
            weekly_index.parent.mkdir(parents=True, exist_ok=True)
            weekly_index.write_text(
                weekly_fm + "\n".join(weekly_lines) + "\n", encoding="utf-8"
            )

            # Per-year weekly/<YYYY>/_index.md
            for yr in sorted_years:
                yr_items = sorted(by_year[yr], key=lambda pair: pair[0].weight)
                yr_title = f"{yr} 年" if lang == "zh-cn" else yr
                yr_lines = [f"# {yr_title}", ""]
                for entry, note_title in yr_items:
                    yr_lines.append(f"- [{note_title}]({entry.slug}/)")
                yr_fm = build_frontmatter(
                    title=yr_title,
                    link_title=yr,
                    weight=-int(yr),
                    translation_key=f"section/weekly/{yr}",
                    book_collapse_section=(yr != latest_year),
                )
                yr_index = content_dir / "weekly" / yr / "_index.md"
                yr_index.parent.mkdir(parents=True, exist_ok=True)
                yr_index.write_text(
                    yr_fm + "\n".join(yr_lines) + "\n", encoding="utf-8"
                )
        else:
            sorted_items = sorted(
                items, key=lambda pair: (pair[0].weight, pair[0].slug)
            )
            sec_lines = [f"# {cat_title}", ""]
            for entry, note_title in sorted_items:
                sep = "：" if lang == "zh-cn" else ": "
                date_prefix = (
                    f"{entry.date_iso}{sep}" if entry.date_iso else ""
                )
                sec_lines.append(
                    f"- {date_prefix}[{note_title}]({entry.slug}/)"
                )
            sec_fm = build_frontmatter(
                title=cat_title,
                weight=cat_weights[cat],
                translation_key=f"section/{cat}",
                book_collapse_section=False,
            )
            sec_index = content_dir / cat / "_index.md"
            sec_index.parent.mkdir(parents=True, exist_ok=True)
            sec_index.write_text(
                sec_fm + "\n".join(sec_lines) + "\n", encoding="utf-8"
            )


def prepare_site(repo_root: Path, output_dir: Path) -> CheckReport:
    """Build staged Hugo content trees under output_dir and return a validation report."""
    repo_root = repo_root.resolve()
    output_dir = output_dir.resolve()
    report = CheckReport()

    notes = discover_notes(repo_root, errors=report.errors)
    report.categories = sorted({n.category for n in notes})

    source_routes, unpublished_stubs = build_source_routes(repo_root, notes)

    zh_content_dir = output_dir / "content.zh-cn"
    en_content_dir = output_dir / "content.en"

    # Clean previous build outputs cleanly.
    for target in (zh_content_dir, en_content_dir):
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)

    ctx = StageContext(
        repo_root=repo_root,
        source_routes=source_routes,
        unpublished_stubs=unpublished_stubs,
        errors=report.errors,
    )

    # Stage root landing pages.
    for root_name, content_dir, lang in (
        ("README.zh-CN.md", zh_content_dir, "zh-cn"),
        ("README.md", en_content_dir, "en"),
    ):
        root_file = repo_root / root_name
        if not _is_safe_repo_path(root_file, repo_root):
            report.errors.append(
                f"Symlinked root file is not allowed: {root_file}"
            )
        elif root_file.is_file():
            stage_single_document(
                ctx,
                source_file=root_file,
                dest_file=content_dir / "_index.md",
                source_rel_dir=None,
                lang=lang,
                is_root_home=True,
                fallback_title="Today I Learned",
                translation_key="home",
            )
        else:
            report.errors.append(f"Missing root {root_name}")

    zh_staged: list[tuple[NoteEntry, str]] = []
    en_staged: list[tuple[NoteEntry, str]] = []

    for entry in notes:
        is_published = entry.zh_source is not None or (
            entry.en_source is not None and not entry.en_is_stub
        )
        if is_published and entry.date_iso is None:
            report.errors.append(f"Could not derive date for {entry.rel_dir}")
        if entry.category == "weekly":
            week_match = WEEKLY_SLUG_RE.match(entry.slug)
            if week_match is None or week_match.group("year") != entry.year:
                report.errors.append(
                    f"Weekly folder year mismatch for {entry.rel_dir}: "
                    f"directory year {entry.year} != slug {entry.slug}"
                )

        if entry.zh_source is not None:
            title, linked = _stage_note_variant(
                ctx,
                entry=entry,
                source_file=entry.zh_source,
                content_dir=zh_content_dir,
                lang="zh-cn",
            )
            report.assets_linked += linked
            zh_staged.append((entry, title))
            report.zh_notes += 1

        if entry.en_source is not None:
            if entry.en_is_stub:
                report.en_stubs_omitted += 1
            else:
                title, linked = _stage_note_variant(
                    ctx,
                    entry=entry,
                    source_file=entry.en_source,
                    content_dir=en_content_dir,
                    lang="en",
                )
                report.assets_linked += linked
                en_staged.append((entry, title))
                report.en_notes += 1

    write_section_indexes(
        content_dir=zh_content_dir, lang="zh-cn", staged_entries=zh_staged
    )
    write_section_indexes(
        content_dir=en_content_dir, lang="en", staged_entries=en_staged
    )

    # Verify zero sidecar / dotfile leaks inside staged content trees.
    for tree in (zh_content_dir, en_content_dir):
        for candidate in tree.rglob("*"):
            rel_parts = candidate.relative_to(tree).parts
            if (
                any(part.startswith(".") for part in rel_parts)
                and candidate.is_file()
            ):
                report.errors.append(
                    f"Hidden sidecar file leaked into staged output: {candidate}"
                )

    if report.zh_notes == 0 and report.en_notes == 0:
        report.errors.append("No publishable notes were discovered.")

    return report


@contextlib.contextmanager
def _destination_lock(path: Path) -> Iterator[None]:
    """Serialize directory swaps targeting ``path`` via an advisory flock."""
    if fcntl is None:  # pragma: no cover - non-POSIX fallback
        yield
        return
    digest = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[
        :16
    ]
    lock_file = Path(tempfile.gettempdir()) / f"til-dir-{digest}.lock"
    handle = lock_file.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def recover_interrupted_swap(target_dir: Path) -> None:
    """Restore an interrupted 2-rename swap backup and sweep stale backups."""
    parent = target_dir.parent
    if not parent.is_dir():
        return
    base = target_dir.name.lstrip(".") or target_dir.name
    old_prefix = f".{base}.old."

    old_dirs = sorted(
        (
            p
            for p in parent.iterdir()
            if p.name.startswith(old_prefix)
            and p.name[len(old_prefix) :].isascii()
            and p.name[len(old_prefix) :].isdigit()
            and not p.is_symlink()
            and p.is_dir()
        ),
        key=lambda p: p.stat().st_mtime_ns,
        reverse=True,
    )
    if old_dirs and not target_dir.exists() and not target_dir.is_symlink():
        restored = old_dirs.pop(0)
        os.rename(restored, target_dir)

    for stale in old_dirs:
        shutil.rmtree(stale, ignore_errors=True)


def swap_directory_with_rollback(tmp_dir: Path, target_dir: Path) -> None:
    """Replace target_dir with tmp_dir using a POSIX 2-rename swap with rollback."""
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    if not target_dir.exists() and not target_dir.is_symlink():
        os.rename(tmp_dir, target_dir)
        return

    base = target_dir.name.lstrip(".") or target_dir.name
    old_dir = target_dir.parent / f".{base}.old.{os.getpid()}"
    if old_dir.exists():
        shutil.rmtree(old_dir)
    os.rename(target_dir, old_dir)
    try:
        os.rename(tmp_dir, target_dir)
    except BaseException:
        if not target_dir.exists() and old_dir.exists():
            os.rename(old_dir, target_dir)
        raise
    shutil.rmtree(old_dir, ignore_errors=True)


def _resolve_non_symlink_path(path: Path, label: str) -> Path:
    """Normalize ``path`` while rejecting a symlink at the target itself."""
    if path.is_symlink():
        raise ValueError(f"{label} must not be a symlink: {path}")
    normalized = Path(os.path.normpath(path.parent.resolve() / path.name))
    if normalized.is_symlink():
        raise ValueError(f"{label} must not be a symlink: {path}")
    return normalized


def locked_swap_directory(src_dir: Path, dst_dir: Path) -> None:
    """Recover any interrupted backup and swap src_dir into dst_dir under flock."""
    src = _resolve_non_symlink_path(src_dir, "Source directory")
    dst = _resolve_non_symlink_path(dst_dir, "Destination directory")
    if not src.is_dir():
        raise FileNotFoundError(f"Source directory does not exist: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with _destination_lock(dst):
        if dst.is_symlink():
            raise ValueError(
                f"Destination directory must not be a symlink: {dst}"
            )
        recover_interrupted_swap(dst)
        swap_directory_with_rollback(src, dst)


def stage_site_safely(repo_root: Path, output_dir: Path) -> CheckReport:
    """Stage content trees in a temp dir and swap only content.{zh-cn,en} under flock."""
    repo_root = repo_root.resolve()
    output_dir = _resolve_non_symlink_path(
        output_dir, "Output staging directory"
    )
    if output_dir == repo_root:
        raise ValueError(
            "Output staging directory must not be the repository root."
        )
    output_dir.mkdir(parents=True, exist_ok=True)

    zh_dst = _resolve_non_symlink_path(
        output_dir / "content.zh-cn", "Staging content directory"
    )
    en_dst = _resolve_non_symlink_path(
        output_dir / "content.en", "Staging content directory"
    )

    with _destination_lock(output_dir):
        if zh_dst.is_symlink() or en_dst.is_symlink():
            raise ValueError(
                "Staging content directory must not be a symlink."
            )
        recover_interrupted_swap(zh_dst)
        recover_interrupted_swap(en_dst)
        for item in output_dir.iterdir():
            if item.name.startswith(".til-stage.tmp."):
                shutil.rmtree(item, ignore_errors=True)

        tmp_dir = Path(
            tempfile.mkdtemp(
                prefix=".til-stage.tmp.",
                dir=output_dir,
            )
        )
        try:
            report = prepare_site(repo_root, tmp_dir)
            if not report.errors:
                swap_directory_with_rollback(tmp_dir / "content.zh-cn", zh_dst)
                swap_directory_with_rollback(tmp_dir / "content.en", en_dst)
            return report
        finally:
            if tmp_dir.exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Stage repository Markdown notes into Hugo content directories."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=default_root,
        help="Repository root directory (default: parent of site/).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output staging directory (default: <root>/site/.build).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate content discovery, links, metadata, and sidecar exclusion without mutating site/.build.",
    )
    parser.add_argument(
        "--swap-dir",
        nargs=2,
        metavar=("SRC", "DST"),
        type=Path,
        default=None,
        help="Atomically replace directory DST with SRC under a destination lock.",
    )
    args = parser.parse_args(argv)
    if args.swap_dir is not None and (args.check or args.out is not None):
        parser.error("--swap-dir cannot be combined with --check or --out")
    if args.check and args.out is not None:
        parser.error("--check cannot be combined with --out")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.swap_dir is not None:
        src_dir, dst_dir = args.swap_dir
        locked_swap_directory(src_dir, dst_dir)
        return 0

    repo_root = args.root.resolve()

    if args.check:
        with tempfile.TemporaryDirectory(prefix="til-check-") as tmpdir:
            report = prepare_site(repo_root, Path(tmpdir))
    else:
        output_dir = args.out if args.out else (repo_root / "site" / ".build")
        report = stage_site_safely(repo_root, output_dir)

    mode = "CHECK" if args.check else "STAGE"
    print(
        f"[{mode}] categories={len(report.categories)} ({', '.join(report.categories)}), "
        f"zh-cn={report.zh_notes}, en={report.en_notes} "
        f"(stubs_omitted={report.en_stubs_omitted}), assets={report.assets_linked}"
    )

    if report.errors:
        print(
            f"[{mode}] FAILED with {len(report.errors)} error(s):",
            file=sys.stderr,
        )
        for err in report.errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"[{mode}] OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
