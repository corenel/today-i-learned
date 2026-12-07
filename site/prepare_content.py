#!/usr/bin/env python3
"""Prepare repository Markdown notes into Hugo-ready per-language content trees.

Reads the GitHub-native repository layout without mutating any source files and
emits Hugo Leaf/Branch bundles under ``site/.build/content.{zh-cn,en}/``.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import sys
import tempfile
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

_SITE_DIR = str(Path(__file__).resolve().parent)
if _SITE_DIR not in sys.path:
    sys.path.insert(0, _SITE_DIR)

from til_corpus import (
    ANCHOR_LIST_ITEM_RE,
    BYLINE_RE,
    CATEGORY_LABELS,
    DATE_SLUG_RE,
    EXCLUDED_TOP_DIRS,
    FENCE_DELIM_RE,
    HEADING_RE,
    INLINE_TOKEN_RE,
    LANG_SWITCHER_LINES,
    LIST_ITEM_PREFIX_RE,
    MD_LINK_RE,
    NON_PUBLIC_SITE_DIRS,
    NON_PUBLIC_TOP_DIRS,
    REPO_GITHUB_URL,
    SPECIAL_TOPICS_SLUG,
    STUB_MARKER,
    THEMATIC_BREAK_RE,
    TOC_HEADING_RE,
    WEEKLY_SLUG_RE,
    WEEKLY_YEAR_RE,
    WIKILINK_RE,
    NoteEntry,
    TopicBucket,
    WeeklyArticle,
    _destination_lock,
    _is_non_public_repo_path,
    _is_safe_repo_path,
    _resolve_non_symlink_path,
    build_source_routes,
    build_topic_buckets,
    category_label,
    clean_plain_text,
    discover_notes,
    escape_markdown_link_label,
    extract_description,
    extract_title_and_normalize_h1,
    extract_weekly_structure,
    github_heading_slug,
    is_translation_stub,
    iter_markdown_headings,
    iter_markdown_lines,
    locked_swap_directory,
    parse_date_and_weight,
    parse_wikilink_target,
    recover_interrupted_swap,
    resolve_repo_link,
    strip_embedded_note_toc,
    strip_language_switcher,
    swap_directory_with_rollback,
    transform_inline_prose,
)

MALFORMED_SCHEME_RE = re.compile(
    r"^(?:ttps?|htps?|htpp|htp)://", re.IGNORECASE
)

__all__ = [
    "ANCHOR_LIST_ITEM_RE",
    "BYLINE_RE",
    "CATEGORY_LABELS",
    "DATE_SLUG_RE",
    "EXCLUDED_TOP_DIRS",
    "FENCE_DELIM_RE",
    "HEADING_RE",
    "LANG_SWITCHER_LINES",
    "LIST_ITEM_PREFIX_RE",
    "MD_LINK_RE",
    "NON_PUBLIC_SITE_DIRS",
    "NON_PUBLIC_TOP_DIRS",
    "REPO_GITHUB_URL",
    "STUB_MARKER",
    "THEMATIC_BREAK_RE",
    "TOC_HEADING_RE",
    "WEEKLY_SLUG_RE",
    "WEEKLY_YEAR_RE",
    "WIKILINK_RE",
    "CheckReport",
    "NoteEntry",
    "StageContext",
    "TopicBucket",
    "WeeklyArticle",
    "_is_non_public_repo_path",
    "build_frontmatter",
    "build_source_routes",
    "build_topic_buckets",
    "category_label",
    "clean_plain_text",
    "collect_heading_slugs",
    "compute_relative_site_url",
    "discover_notes",
    "escape_markdown_link_label",
    "extract_description",
    "extract_feed_outline",
    "extract_title_and_normalize_h1",
    "extract_weekly_structure",
    "github_heading_slug",
    "is_translation_stub",
    "iter_markdown_lines",
    "link_note_assets",
    "locked_swap_directory",
    "main",
    "parse_args",
    "parse_date_and_weight",
    "prepare_site",
    "recover_interrupted_swap",
    "rewrite_links_and_wikilinks",
    "stage_site_safely",
    "strip_embedded_note_toc",
    "strip_language_switcher",
    "swap_directory_with_rollback",
    "transform_prose_only",
    "write_section_indexes",
    "write_topic_archive_pages",
    "yaml_quote",
]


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


def collect_heading_slugs(
    markdown_text: str,
    *,
    headings: Sequence[tuple[int, int, str, str]] | None = None,
) -> dict[str, str]:
    """Map raw heading text (and stripped variants) to Goldmark GitHub heading IDs."""
    heading_map: dict[str, str] = {}
    heading_iter = (
        iter_markdown_headings(markdown_text.splitlines())
        if headings is None
        else headings
    )
    for _, _, raw_title, final_slug in heading_iter:
        if not final_slug:
            continue
        heading_map.setdefault(raw_title, final_slug)
        heading_map.setdefault(re.sub(r"\s+", " ", raw_title), final_slug)
    return heading_map


def extract_feed_outline(
    markdown_text: str,
    *,
    limit: int | None = None,
) -> list[tuple[str, str]]:
    """Extract weekly article outline items with deduplicated Goldmark slugs.

    Includes H4 (``####``) article headings and standalone leaf H3 (``###``)
    sections that have no child H4 headings and a non-empty prose body.
    """
    articles = extract_weekly_structure(markdown_text)
    items = [(article.title, article.anchor) for article in articles]
    return items[:limit] if limit is not None else items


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
            result.append(
                transform_inline_prose(line, transform_fn, math_mode="katex")
            )
    return "".join(result)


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

    target_heading, display = parse_wikilink_target(inner)
    escaped = html.escape(display)
    if target_heading is not None:
        slug = heading_slugs.get(target_heading) or heading_slugs.get(
            re.sub(r"\s+", " ", target_heading)
        )
        if slug:
            return (
                f'<a class="til-anchor-wikilink" href="#{slug}">{escaped}</a>'
            )
    return f'<span class="til-wikilink">{escaped}</span>'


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

        res = resolve_repo_link(
            dest,
            repo_root=repo_root,
            source_file=source_file,
            source_routes=source_routes,
            unpublished_stubs=unpublished_stubs,
        )
        if res.kind == "ignore":
            return match.group(0)
        if res.kind == "unsafe":
            broken_links_out.append(
                f"{rel_source}: symlinked or escaping link target `{dest}`"
            )
            return match.group(0)
        if res.kind == "broken":
            broken_links_out.append(
                f"{rel_source}: broken relative link `{dest}`"
            )
            return match.group(0)
        if res.kind == "invalid":
            broken_links_out.append(
                f"{rel_source}: invalid link target `{dest}`"
            )
            return match.group(0)
        if res.kind == "route" and res.route is not None:
            target_lang, target_dir = res.route
            new_url = compute_relative_site_url(
                source_rel_dir=source_rel_dir,
                source_lang=source_lang,
                target_rel_dir=target_dir,
                target_lang=target_lang,
                fragment=res.suffix,
            )
            return f"[{text}]({new_url}{title_part})"

        assert res.rel_path is not None
        quoted_path = urllib.parse.quote(res.rel_path.as_posix(), safe="/")
        return (
            f"[{text}]({REPO_GITHUB_URL}/blob/master/"
            f"{quoted_path}{res.suffix}{title_part})"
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
    outputs: list[str] | None = None,
    pagefind_ignore: bool = False,
    is_virtual_topic: bool = False,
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
    if outputs:
        lines.append("outputs:")
        for fmt in outputs:
            lines.append(f"  - {yaml_quote(fmt)}")
    if pagefind_ignore:
        lines.append("pagefindIgnore: true")
    if is_virtual_topic:
        lines.append("isVirtualTopic: true")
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


def _normalize_inline_math(text: str) -> str:
    """Convert disambiguated inline $...$ math into \\(...\\) for KaTeX."""
    return transform_inline_prose(text, math_mode="katex")


def _format_archive_link_label(text: str) -> str:
    """Escape Markdown link brackets and normalize inline math for archive pages."""
    return _normalize_inline_math(escape_markdown_link_label(text))


@dataclass(frozen=True)
class _StagedDocumentResult:
    title: str
    description: str
    articles: tuple[WeeklyArticle, ...]


def _stage_document_detail(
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
    entry: NoteEntry | None = None,
) -> _StagedDocumentResult:
    """Transform and write one Markdown document and return extracted metadata."""
    raw_text = source_file.read_text(encoding="utf-8")
    lines = raw_text.splitlines()

    title, lines = extract_title_and_normalize_h1(
        lines, fallback=fallback_title
    )
    lines = strip_language_switcher(lines)
    if not is_root_home:
        lines = strip_embedded_note_toc(lines)

    body = "\n".join(lines).lstrip("\n") + "\n"
    headings = list(iter_markdown_headings(body.splitlines()))
    heading_slugs = collect_heading_slugs(body, headings=headings)
    articles: tuple[WeeklyArticle, ...] = ()
    if is_weekly:
        if entry is not None:
            articles = tuple(
                extract_weekly_structure(body, entry=entry, headings=headings)
            )
            outline = [(a.title, a.anchor) for a in articles]
        else:
            outline = extract_feed_outline(body)
    else:
        outline = []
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
    return _StagedDocumentResult(
        title=title,
        description=description,
        articles=articles,
    )


def _stage_note_variant(
    ctx: StageContext,
    *,
    entry: NoteEntry,
    source_file: Path,
    content_dir: Path,
    lang: str,
) -> tuple[str, int, str, tuple[WeeklyArticle, ...]]:
    """Stage one language variant of a note bundle and link its assets."""
    dest_bundle = content_dir / entry.rel_dir
    note_year = entry.year or (entry.date_iso[:4] if entry.date_iso else None)
    staged = _stage_document_detail(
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
        entry=entry,
    )
    if not staged.title.strip():
        ctx.errors.append(f"Empty title extracted for {source_file}")
    linked = link_note_assets(
        ctx.repo_root / entry.rel_dir,
        dest_bundle,
        errors=ctx.errors,
    )
    return staged.title, linked, staged.description, staged.articles


def write_section_indexes(
    *,
    content_dir: Path,
    lang: str,
    staged_entries: list[tuple[NoteEntry, str]],
    weekly_meta: dict[Path, tuple[str, tuple[WeeklyArticle, ...]]]
    | None = None,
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
                    desc, articles = (weekly_meta or {}).get(
                        entry.rel_dir, ("", ())
                    )
                    safe_week_title = _format_archive_link_label(note_title)
                    if articles or desc:
                        count_str = (
                            f"{len(articles)} 篇"
                            if lang == "zh-cn"
                            else f"{len(articles)} items"
                        )
                        meta_parts = [
                            part
                            for part in (
                                entry.date_iso,
                                count_str if articles else "",
                            )
                            if part
                        ]
                        meta_suffix = (
                            f"（{' · '.join(meta_parts)}）"
                            if lang == "zh-cn" and meta_parts
                            else (
                                f" ({' · '.join(meta_parts)})"
                                if meta_parts
                                else ""
                            )
                        )
                        yr_lines.append(
                            f"### [{safe_week_title}]({entry.slug}/)"
                            f"{meta_suffix}"
                        )
                        yr_lines.append("")
                        if desc:
                            yr_lines.append(_normalize_inline_math(desc))
                            yr_lines.append("")
                        if articles:
                            summary_label = (
                                f"展开本期目录（{len(articles)} 篇）"
                                if lang == "zh-cn"
                                else f"Show issue outline ({len(articles)} items)"
                            )
                            yr_lines.append(
                                '<details class="til-week-outline">'
                            )
                            yr_lines.append(
                                f"<summary>{summary_label}</summary>"
                            )
                            yr_lines.append("")
                            for article in articles:
                                safe_label = _format_archive_link_label(
                                    article.title
                                )
                                yr_lines.append(
                                    f"- [{safe_label}]"
                                    f"({entry.slug}/#{article.anchor})"
                                )
                            yr_lines.append("")
                            yr_lines.append("</details>")
                            yr_lines.append("")
                    else:
                        yr_lines.append(
                            f"- [{safe_week_title}]({entry.slug}/)"
                        )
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
                safe_title = _format_archive_link_label(note_title)
                sec_lines.append(
                    f"- {date_prefix}[{safe_title}]({entry.slug}/)"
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


def write_topic_archive_pages(
    *,
    content_dir: Path,
    articles: list[WeeklyArticle],
) -> int:
    """Emit virtual ``/topics/`` branch and leaf archive pages for weekly items."""
    if not articles:
        return 0

    buckets = build_topic_buckets(articles)
    topics_dir = content_dir / "topics"
    topics_dir.mkdir(parents=True, exist_ok=True)

    index_lines = [
        "# 主题索引",
        "",
        f"按周报主题自动聚合的跨周技术阅读目录，共收录 {len(articles)} 篇条目，分为 {len(buckets)} 个主题。",
        "",
    ]
    for bucket in buckets:
        safe_bucket_label = escape_markdown_link_label(bucket.label)
        index_lines.append(
            f"- [{safe_bucket_label}（{len(bucket.articles)} 篇）]({bucket.slug}/)"
        )

    index_fm = build_frontmatter(
        title="主题索引",
        description=f"按周报主题自动聚合的跨周技术阅读目录（共 {len(buckets)} 个主题、{len(articles)} 篇条目）",
        weight=15,
        translation_key="section/topics",
        book_collapse_section=True,
        outputs=["html"],
        pagefind_ignore=True,
        is_virtual_topic=True,
    )
    (topics_dir / "_index.md").write_text(
        index_fm + "\n".join(index_lines) + "\n", encoding="utf-8"
    )

    for rank, bucket in enumerate(buckets, start=1):
        by_year: dict[str, list[WeeklyArticle]] = {}
        for article in bucket.articles:
            yr = article.year or "其他"
            by_year.setdefault(yr, []).append(article)

        page_lines = [
            f"# {bucket.label}",
            "",
            f"共收录 {len(bucket.articles)} 篇跨周技术阅读条目。",
            "",
        ]
        for yr in sorted(by_year.keys(), reverse=True):
            yr_heading = f"{yr} 年" if yr.isdigit() else yr
            page_lines.append(f"## {yr_heading}")
            page_lines.append("")
            for article in by_year[yr]:
                safe_title = _format_archive_link_label(article.title)
                target = (
                    f"../../{article.rel_dir.as_posix()}/#{article.anchor}"
                )
                if (
                    bucket.slug == SPECIAL_TOPICS_SLUG
                    and article.h3_title
                    and article.h3_title != article.title
                ):
                    h3_prefix = _normalize_inline_math(article.h3_title)
                    page_lines.append(
                        f"- {article.week_slug} · {h3_prefix}：[{safe_title}]({target})"
                    )
                else:
                    page_lines.append(
                        f"- {article.week_slug}：[{safe_title}]({target})"
                    )
            page_lines.append("")

        leaf_fm = build_frontmatter(
            title=bucket.label,
            link_title=f"{bucket.label} ({len(bucket.articles)})",
            description=f"{bucket.label} 主题跨周技术阅读聚合目录（共 {len(bucket.articles)} 篇）",
            weight=rank,
            translation_key=f"topics/{bucket.slug}",
            pagefind_ignore=True,
            is_virtual_topic=True,
        )
        leaf_dir = topics_dir / bucket.slug
        leaf_dir.mkdir(parents=True, exist_ok=True)
        (leaf_dir / "index.md").write_text(
            leaf_fm + "\n".join(page_lines).rstrip() + "\n", encoding="utf-8"
        )

    return len(buckets)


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
            _stage_document_detail(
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
    zh_weekly_meta: dict[Path, tuple[str, tuple[WeeklyArticle, ...]]] = {}
    en_weekly_meta: dict[Path, tuple[str, tuple[WeeklyArticle, ...]]] = {}
    zh_weekly_articles: list[WeeklyArticle] = []

    for entry in notes:
        if entry.zh_source is not None:
            title, linked, desc, articles = _stage_note_variant(
                ctx,
                entry=entry,
                source_file=entry.zh_source,
                content_dir=zh_content_dir,
                lang="zh-cn",
            )
            report.assets_linked += linked
            zh_staged.append((entry, title))
            if entry.category == "weekly":
                zh_weekly_meta[entry.rel_dir] = (desc, articles)
                zh_weekly_articles.extend(articles)
            report.zh_notes += 1

        if entry.en_source is not None:
            if entry.en_is_stub:
                report.en_stubs_omitted += 1
            else:
                title, linked, desc, articles = _stage_note_variant(
                    ctx,
                    entry=entry,
                    source_file=entry.en_source,
                    content_dir=en_content_dir,
                    lang="en",
                )
                report.assets_linked += linked
                en_staged.append((entry, title))
                if entry.category == "weekly":
                    en_weekly_meta[entry.rel_dir] = (desc, articles)
                report.en_notes += 1

    write_section_indexes(
        content_dir=zh_content_dir,
        lang="zh-cn",
        staged_entries=zh_staged,
        weekly_meta=zh_weekly_meta,
    )
    write_section_indexes(
        content_dir=en_content_dir,
        lang="en",
        staged_entries=en_staged,
        weekly_meta=en_weekly_meta,
    )
    write_topic_archive_pages(
        content_dir=zh_content_dir,
        articles=zh_weekly_articles,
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


def stage_site_safely(repo_root: Path, output_dir: Path) -> CheckReport:
    """Stage content trees in a temp dir and swap only content.{zh-cn,en} under flock."""
    repo_root = repo_root.resolve()
    output_dir = _resolve_non_symlink_path(
        output_dir, "Output staging directory"
    )
    if output_dir == repo_root or (
        output_dir.exists() and os.path.samefile(output_dir, repo_root)
    ):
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
