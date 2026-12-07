#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "pillow>=10.0",
#   "requests>=2.31",
#   "tqdm>=4.66",
# ]
# ///
"""Localize external markdown image links to in-repo assets.

This script finds external image links in markdown files, downloads them into a
markdown-sibling asset folder, converts static raster images to WebP, preserves
GIF/SVG in original format, and rewrites markdown image URLs to local relative
paths.

Default behavior is dry-run. Use --apply to write files.

Recommended invocation (no global installs):
  uv run .tools/localize_markdown_images.py --apply

Fallback with system Python:
  python -m pip install tqdm requests Pillow
  python .tools/localize_markdown_images.py --apply
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import threading
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO
from urllib.parse import parse_qs, urlparse

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

_UMASK = os.umask(0)
os.umask(_UMASK)
_DEFAULT_FILE_MODE = 0o666 & ~_UMASK
_TOOL_TMP_PREFIX = ".til-img-"

IMAGE_LINK_START = "!["
# Match CommonMark fenced-code opening delimiters (with optional blockquote prefix).
FENCE_OPEN_RE = re.compile(r"^[ \t>]{0,6}(`{3,}|~{3,})(.*)$")
FILENAME_INDEX_RE = r"^{stem}_(\d+)\.[^.]+$"

DEFAULT_INCLUDE = ["**/*.md"]
DEFAULT_EXCLUDE = [
    ".git/**",
    ".agents/**",
    ".venv/**",
    "**/__pycache__/**",
    "site/**",
]

EXTENSION_ALIASES = {
    "jpg": ".jpg",
    "jpeg": ".jpg",
    "png": ".png",
    "gif": ".gif",
    "svg": ".svg",
    "svg+xml": ".svg",
    "webp": ".webp",
    "bmp": ".bmp",
    "tif": ".tif",
    "tiff": ".tif",
    "avif": ".avif",
}

PASSTHROUGH_EXTENSIONS = {".gif", ".svg"}


@dataclass
class Config:
    """Execution options resolved from CLI arguments.

    Attributes:
        root: Repository root used for discovery and relative-path rendering.
        apply: Whether to mutate markdown/assets (`False` means dry-run only).
        include: Glob patterns used to discover markdown files.
        exclude: Glob patterns filtered out after include matching.
        strict: Whether to stop on first per-file/per-URL error.
        quality: WebP lossy quality parameter in `[0, 100]`.
        method: WebP encoder effort parameter in `[0, 6]`.
        jobs: Optional worker count for file-level parallel execution.
        progress_mode: Progress behavior: ``auto`` / ``on`` / ``off``.
        verbose: Whether to emit one per-file result line.
        metadata_name: Per-markdown metadata filename under the asset directory.
        report_json: Optional JSON report destination path.
    """

    root: Path
    apply: bool
    include: list[str]
    exclude: list[str]
    strict: bool
    quality: int
    method: int
    jobs: int | None
    progress_mode: str
    verbose: bool
    metadata_name: str
    report_json: Path | None


@dataclass
class FileResult:
    """Aggregated processing outcome for one markdown file.

    Attributes:
        markdown_path: Markdown path relative to repository root.
        image_links_found: Number of external image link matches discovered.
        rewritten_links: Number of markdown image links rewritten to local paths.
        reused_urls: Number of URLs resolved from existing metadata/files.
        planned_urls: Number of URLs planned in dry-run mode.
        downloaded_urls: Number of URLs materialized in apply mode.
        would_change: Whether rewritten markdown differs from original text.
        wrote_markdown: Whether markdown file content was written.
        wrote_metadata: Whether metadata JSON was written.
        resolved_urls: Map of external URL to local relative asset path.
        errors: Collected error messages for this markdown file.
    """

    markdown_path: str
    image_links_found: int = 0
    rewritten_links: int = 0
    reused_urls: int = 0
    planned_urls: int = 0
    downloaded_urls: int = 0
    would_change: bool = False
    wrote_markdown: bool = False
    wrote_metadata: bool = False
    resolved_urls: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


@dataclass
class ResolveResult:
    """Resolution result for one external image URL.

    Attributes:
        relative_path: Markdown-relative localized path to inject.
        status: Resolution mode: `reused`, `planned`, or `downloaded`.
    """

    relative_path: str
    status: str  # reused | planned | downloaded


@dataclass(frozen=True)
class ExternalImageMatch:
    """Parsed markdown image link match for an external HTTP(S) URL.

    Attributes:
        start: Inclusive start offset in markdown content.
        end: Exclusive end offset in markdown content.
        full_text: Original markdown slice that was matched.
        alt: Markdown image alt text between `[` and `]`.
        url: External HTTP(S) image URL captured from link destination.
        title: Optional markdown image title, including leading whitespace and
            surrounding quotes, or empty string when absent.
    """

    start: int
    end: int
    full_text: str
    alt: str
    url: str
    title: str


def parse_args() -> Config:
    """Parse and validate CLI arguments into a normalized config object.

    Returns:
        A validated ``Config`` instance with default include/exclude patterns.

    Raises:
        SystemExit: If any parser validation fails or numeric bounds are invalid.
    """

    parser = argparse.ArgumentParser(
        description=(
            "Localize external markdown image links into local assets and "
            "convert static images to WebP."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  uv run --with tqdm --with pillow --with requests python .tools/localize_markdown_images.py\n"
            "  uv run --with tqdm --with pillow --with requests python .tools/localize_markdown_images.py --apply\n"
            "  uv run --with tqdm --with pillow --with requests python .tools/localize_markdown_images.py --apply --jobs 6\n"
            "  python .tools/localize_markdown_images.py --apply  # when deps are installed in system env\n"
        ),
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="Repository root. Default: current directory.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write markdown/assets/metadata. Default is dry-run.",
    )
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        help="Include glob pattern. Repeatable. Default: **/*.md",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Exclude glob pattern. Repeatable.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail fast on first processing error.",
    )
    parser.add_argument(
        "--quality",
        type=int,
        default=82,
        help="WebP quality for lossy conversion. Default: 82.",
    )
    parser.add_argument(
        "--method",
        type=int,
        default=6,
        help="WebP encoder method 0..6. Default: 6.",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=None,
        help=(
            "Worker count for file-level parallel execution. "
            "Default: auto (capped). --strict forces serial mode."
        ),
    )
    progress_group = parser.add_mutually_exclusive_group()
    progress_group.add_argument(
        "--progress",
        action="store_true",
        help="Force progress bar on.",
    )
    progress_group.add_argument(
        "--no-progress",
        action="store_true",
        help="Force progress bar off.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print one compact per-file result line while processing.",
    )
    parser.add_argument(
        "--metadata-name",
        default=".image-localize-map.json",
        help="Metadata filename stored under each markdown asset directory.",
    )
    parser.add_argument(
        "--report-json",
        type=Path,
        default=None,
        help="Optional path for JSON report output.",
    )
    args = parser.parse_args()

    if not 0 <= args.quality <= 100:
        print("error: --quality must be in [0, 100]", file=sys.stderr)
        raise SystemExit(2)
    if not 0 <= args.method <= 6:
        print("error: --method must be in [0, 6]", file=sys.stderr)
        raise SystemExit(2)
    if args.jobs is not None and args.jobs < 1:
        print("error: --jobs must be >= 1", file=sys.stderr)
        raise SystemExit(2)

    include = args.include if args.include else list(DEFAULT_INCLUDE)
    exclude = list(DEFAULT_EXCLUDE) + list(args.exclude)
    progress_mode = (
        "on" if args.progress else "off" if args.no_progress else "auto"
    )

    return Config(
        root=args.root.resolve(),
        apply=bool(args.apply),
        include=include,
        exclude=exclude,
        strict=bool(args.strict),
        quality=int(args.quality),
        method=int(args.method),
        jobs=int(args.jobs) if args.jobs is not None else None,
        progress_mode=progress_mode,
        verbose=bool(args.verbose),
        metadata_name=str(args.metadata_name),
        report_json=args.report_json.resolve() if args.report_json else None,
    )


def create_http_session():
    """Create an HTTP session with retry policy compatible across urllib3 versions.

    Returns:
        requests.Session: Session configured with retries and a stable User-Agent.
    """

    import inspect

    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    retry_kwargs = {
        "total": 3,
        "connect": 3,
        "read": 3,
        "backoff_factor": 0.5,
        "status_forcelist": [429, 500, 502, 503, 504],
    }
    # urllib3 renamed this parameter in newer versions. Support both names so
    # the script works in system Python and ephemeral uv environments.
    init_params = set(inspect.signature(Retry.__init__).parameters)
    if "allowed_methods" in init_params:
        retry_kwargs["allowed_methods"] = frozenset({"GET", "HEAD"})
    elif "method_whitelist" in init_params:
        retry_kwargs["method_whitelist"] = frozenset({"GET", "HEAD"})

    retries = Retry(**retry_kwargs)
    adapter = HTTPAdapter(max_retries=retries)
    session = requests.Session()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": "til-image-localizer/1.0"})
    return session


def ensure_apply_dependencies() -> None:
    """Ensure runtime dependencies for ``--apply`` mode are importable.

    Raises:
        SystemExit: If ``requests`` and/or ``Pillow`` are missing.
    """

    missing: list[str] = []
    try:
        import requests  # noqa: F401
    except ImportError:
        missing.append("requests")
    try:
        import PIL  # noqa: F401
    except ImportError:
        missing.append("Pillow")
    if missing:
        joined = ", ".join(missing)
        pip_packages = " ".join(["tqdm", *missing])
        print(
            f"error: missing dependencies for --apply: {joined}. "
            "Run with uv:\n"
            "  uv run .tools/localize_markdown_images.py --apply\n"
            f"Or install in current Python env: pip install {pip_packages}",
            file=sys.stderr,
        )
        raise SystemExit(2)


def ensure_tqdm_dependency():
    """Import and return ``tqdm`` progress helper.

    Returns:
        Callable ``tqdm`` progress-bar constructor.

    Raises:
        SystemExit: If ``tqdm`` is not importable.
    """

    try:
        from tqdm import tqdm
    except ImportError:
        print(
            "error: missing dependency: tqdm. "
            "Run with uv:\n"
            "  uv run .tools/localize_markdown_images.py\n"
            "Or install in current Python env: pip install tqdm",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    return tqdm


def to_posix_relative(path: Path, start: Path) -> str:
    """Return a POSIX-style relative path for cross-platform markdown output.

    Args:
        path: Path to convert.
        start: Base directory used for ``relpath``.

    Returns:
        Forward-slash relative path string.
    """

    return Path(os.path.relpath(path, start=start)).as_posix()


def discover_markdown_files(
    root: Path, include: Sequence[str], exclude: Sequence[str]
) -> list[Path]:
    """Discover markdown files from include/exclude glob rules.

    Args:
        root: Repository root directory.
        include: Include patterns evaluated from ``root``.
        exclude: Exclude patterns evaluated against repository-relative paths.

    Returns:
        Sorted list of unique markdown paths.
    """

    matched: dict[str, Path] = {}
    for pattern in include:
        for path in root.glob(pattern):
            if not path.is_file():
                continue
            rel = to_posix_relative(path, root)
            if should_exclude(rel, exclude):
                continue
            matched[rel] = path
    return [matched[key] for key in sorted(matched)]


def _match_glob(rel: str, pattern: str) -> bool:
    """Match a POSIX relative path against a glob supporting leading ``**/``."""

    if fnmatch.fnmatch(rel, pattern):
        return True
    if pattern.startswith("**/"):
        sub = pattern[3:]
        if fnmatch.fnmatch(rel, sub):
            return True
        parts = rel.split("/")
        for idx in range(1, len(parts)):
            if fnmatch.fnmatch("/".join(parts[idx:]), sub):
                return True
    return False


def should_exclude(
    relative_path: str, exclude_patterns: Sequence[str]
) -> bool:
    """Check whether a relative path matches any exclusion pattern.

    Args:
        relative_path: Path rendered relative to repository root.
        exclude_patterns: Glob patterns to test.

    Returns:
        ``True`` when the path should be excluded from processing.
    """

    rel = relative_path
    return any(_match_glob(rel, pattern) for pattern in exclude_patterns)


def _is_escaped(content: str, idx: int) -> bool:
    """Return True if content[idx] is preceded by an odd number of backslashes."""

    backslashes = 0
    pos = idx - 1
    while pos >= 0 and content[pos] == "\\":
        backslashes += 1
        pos -= 1
    return backslashes % 2 == 1


def _strip_quote_prefix(line: str, depth: int) -> str | None:
    """Strip exactly ``depth`` leading blockquote ``>`` markers; return None if fewer."""

    pos = 0
    length = len(line)
    for _ in range(depth):
        while pos < length and line[pos] in " \t":
            pos += 1
        if pos >= length or line[pos] != ">":
            return None
        pos += 1
    return line[pos:]


def fenced_ranges(content: str) -> list[tuple[int, int]]:
    """Return sorted character-index ranges for fenced code blocks and inline code spans.

    Args:
        content: Full markdown text.

    Returns:
        Sorted list of inclusive-start/exclusive-end non-prose character ranges.
    """

    lines = content.splitlines(keepends=True)
    ranges: list[tuple[int, int]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_quote_depth = 0
    offset = 0
    start = 0

    for line in lines:
        raw_line = line.rstrip("\r\n")
        if in_fence:
            inner = _strip_quote_prefix(raw_line, fence_quote_depth)
            if inner is None:
                # Leaving the enclosing blockquote closes a blockquote-nested fence.
                ranges.append((start, offset))
                in_fence = False
            else:
                stripped = inner.lstrip(" \t").rstrip(" \t")
                if (
                    stripped.startswith(fence_char * fence_len)
                    and stripped.strip(fence_char) == ""
                ):
                    ranges.append((start, offset + len(line)))
                    in_fence = False
                offset += len(line)
                continue

        m_open = FENCE_OPEN_RE.match(raw_line)
        if m_open and not (
            m_open.group(1)[0] == "`" and "`" in m_open.group(2)
        ):
            in_fence = True
            fence_char = m_open.group(1)[0]
            fence_len = len(m_open.group(1))
            fence_quote_depth = raw_line[: m_open.start(1)].count(">")
            start = offset
            offset += len(line)
            continue

        # Collect multi-backtick inline code spans on prose lines.
        pos = 0
        line_len = len(line)
        while pos < line_len:
            if line[pos] == "`" and not _is_escaped(line, pos):
                run_end = pos
                while run_end < line_len and line[run_end] == "`":
                    run_end += 1
                tick_len = run_end - pos
                delim = "`" * tick_len
                search_pos = run_end
                close_idx = -1
                while search_pos < line_len:
                    found = line.find(delim, search_pos)
                    if found == -1:
                        break
                    before_ok = found == run_end or line[found - 1] != "`"
                    after_pos = found + tick_len
                    after_ok = after_pos == line_len or line[after_pos] != "`"
                    if before_ok and after_ok:
                        close_idx = found
                        break
                    search_pos = found + 1
                if close_idx != -1:
                    code_end = close_idx + tick_len
                    ranges.append((offset + pos, offset + code_end))
                    pos = code_end
                    continue
                pos = run_end
                continue
            pos += 1

        offset += len(line)

    if in_fence:
        ranges.append((start, len(content)))
    return ranges


def in_ranges(index: int, ranges: Sequence[tuple[int, int]]) -> bool:
    """Determine whether a character index falls in any sorted range.

    Args:
        index: Character offset in the original content.
        ranges: Sorted start/end range pairs.

    Returns:
        ``True`` if ``index`` is inside one of the ranges.
    """

    for start, end in ranges:
        # Early exit keeps this linear scan cheap for common markdown sizes.
        if index < start:
            return False
        if start <= index < end:
            return True
    return False


def find_unescaped_char(content: str, start: int, target: str) -> int:
    """Find the next unescaped target character from ``start``.

    Args:
        content: Full markdown content.
        start: Search start index.
        target: Single-character token to locate.

    Returns:
        Character index of the first unescaped target, or ``-1`` when missing.
    """

    escaped = False
    for index in range(start, len(content)):
        char = content[index]
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == target:
            return index
    return -1


def parse_optional_image_title(
    content: str, start: int
) -> tuple[str | None, int]:
    """Parse optional markdown image title that follows a link destination.

    Args:
        content: Full markdown content.
        start: Index expected to be at whitespace before a title.

    Returns:
        Tuple of parsed title slice (or empty string when absent) and next index.
        Returns ``(None, start)`` when title-like syntax is malformed.
    """

    cursor = start
    while cursor < len(content) and content[cursor].isspace():
        cursor += 1

    if cursor == start:
        return "", start
    if cursor >= len(content) or content[cursor] not in {'"', "'"}:
        return None, start

    quote = content[cursor]
    cursor += 1

    while cursor < len(content):
        char = content[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char == quote:
            return content[start : cursor + 1], cursor + 1
        cursor += 1

    return None, start


def parse_external_image_link_at(
    content: str, start: int
) -> ExternalImageMatch | None:
    """Parse a markdown image link at an exact offset.

    Args:
        content: Full markdown content.
        start: Expected offset of an image link beginning with `![`.

    Returns:
        ``ExternalImageMatch`` when the syntax is a supported external HTTP(S)
        markdown image link, otherwise ``None``.
    """

    if not content.startswith(IMAGE_LINK_START, start):
        return None

    alt_start = start + len(IMAGE_LINK_START)
    alt_end = find_unescaped_char(content, alt_start, "]")
    if alt_end < 0:
        return None
    if alt_end + 1 >= len(content) or content[alt_end + 1] != "(":
        return None

    cursor = alt_end + 2
    url_start = cursor
    if not (
        content.startswith("http://", url_start)
        or content.startswith("https://", url_start)
    ):
        return None

    paren_depth = 0
    while cursor < len(content):
        char = content[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char.isspace() and paren_depth == 0:
            break
        if char == "(":
            paren_depth += 1
            cursor += 1
            continue
        if char == ")":
            if paren_depth == 0:
                break
            paren_depth -= 1
            cursor += 1
            continue
        cursor += 1

    if cursor == url_start or paren_depth != 0:
        return None

    url = content[url_start:cursor]
    title = ""
    if cursor < len(content) and content[cursor].isspace():
        parsed_title, next_cursor = parse_optional_image_title(content, cursor)
        if parsed_title is None:
            return None
        title = parsed_title
        cursor = next_cursor

    if cursor >= len(content) or content[cursor] != ")":
        return None

    end = cursor + 1
    return ExternalImageMatch(
        start=start,
        end=end,
        full_text=content[start:end],
        alt=content[alt_start:alt_end],
        url=url,
        title=title,
    )


def iter_external_image_matches(content: str) -> Iterable[ExternalImageMatch]:
    """Yield external markdown image links outside fenced code blocks.

    Args:
        content: Full markdown content to scan.

    Yields:
        Parsed matches for supported external markdown image syntax.
    """

    ranges = fenced_ranges(content)
    cursor = 0
    while True:
        start = content.find(IMAGE_LINK_START, cursor)
        if start < 0:
            break
        cursor = start + len(IMAGE_LINK_START)
        if in_ranges(start, ranges):
            continue
        match = parse_external_image_link_at(content, start)
        if match is None:
            continue
        yield match
        cursor = max(cursor, match.end)


def rewrite_markdown_with_mapping(
    content: str, url_to_relative: Mapping[str, str]
) -> tuple[str, int]:
    """Rewrite markdown image URLs according to a URL-to-local mapping.

    Args:
        content: Original markdown content.
        url_to_relative: Mapping from external URL to localized relative path.

    Returns:
        Tuple of rewritten content and number of links actually rewritten.
    """

    replacements: list[tuple[int, int, str]] = []
    rewritten = 0

    for match in iter_external_image_matches(content):
        url = match.url
        if url not in url_to_relative:
            continue
        alt = match.alt
        title = match.title
        replacement = f"![{alt}]({url_to_relative[url]}{title})"
        replacements.append((match.start, match.end, replacement))
        if replacement != match.full_text:
            rewritten += 1

    if not replacements:
        return content, 0

    chunks: list[str] = []
    cursor = 0
    # Rebuild from stable spans to avoid offset drift while replacing many links.
    for start, end, replacement in replacements:
        chunks.append(content[cursor:start])
        chunks.append(replacement)
        cursor = end
    chunks.append(content[cursor:])

    return "".join(chunks), rewritten


def guess_extension_from_url(url: str) -> str | None:
    """Infer extension from URL query hints and path suffix.

    Args:
        url: External URL from markdown image link.

    Returns:
        Normalized extension (including dot) or ``None``.

    Note:
        Query `format=` hints are checked first because many hosts (for example,
        image CDNs) expose extension-like format only in query parameters.
    """

    parsed = urlparse(url)
    query = parse_qs(parsed.query)

    format_hint = query.get("format", [])
    if format_hint:
        raw = format_hint[0].strip().lower().lstrip(".")
        ext = EXTENSION_ALIASES.get(raw)
        if ext:
            return ext

    suffix = Path(parsed.path).suffix.strip().lower()
    if suffix.startswith("."):
        ext = EXTENSION_ALIASES.get(suffix[1:], suffix)
        if ext in {
            ".jpg",
            ".png",
            ".gif",
            ".svg",
            ".webp",
            ".bmp",
            ".tif",
            ".avif",
        }:
            return ext
    return None


def parse_existing_index(filename: str, stem: str) -> int | None:
    """Parse sequential asset index from an existing localized filename.

    Args:
        filename: Candidate asset filename.
        stem: Markdown stem used in naming convention.

    Returns:
        Parsed integer index, or ``None`` when pattern does not match.
    """

    pattern = re.compile(FILENAME_INDEX_RE.format(stem=re.escape(stem)))
    match = pattern.match(filename)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def next_index_start(
    asset_dir: Path, metadata: Mapping[str, object], stem: str
) -> int:
    """Compute the next filename index for a markdown's asset directory.

    Args:
        asset_dir: Asset directory path for one markdown file.
        metadata: Loaded metadata map containing prior localized paths.
        stem: Markdown stem used in naming convention.

    Returns:
        Next 1-based index to use when allocating new asset filenames.
    """

    indexes: list[int] = []

    for value in metadata.values():
        if not isinstance(value, dict):
            continue
        relative_path = value.get("relative_path")
        if not isinstance(relative_path, str):
            continue
        idx = parse_existing_index(Path(relative_path).name, stem)
        if idx is not None:
            indexes.append(idx)

    if asset_dir.exists():
        for path in asset_dir.iterdir():
            if not path.is_file():
                continue
            # Scan disk to stay robust if metadata was removed or out-of-date.
            idx = parse_existing_index(path.name, stem)
            if idx is not None:
                indexes.append(idx)

    return (max(indexes) + 1) if indexes else 1


def load_metadata(metadata_path: Path) -> dict[str, dict[str, object]]:
    """Load and validate per-markdown localization metadata.

    Args:
        metadata_path: Metadata JSON file path.

    Returns:
        URL-keyed mapping.

    Raises:
        ValueError: If metadata JSON exists but is malformed or corrupted.
    """

    if not metadata_path.exists():
        return {}
    try:
        raw = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"Malformed metadata JSON at {metadata_path}: {exc}"
        ) from exc
    if not isinstance(raw, dict):
        raise TypeError(
            f"Malformed metadata JSON at {metadata_path}: expected JSON object"
        )

    normalized: dict[str, dict[str, object]] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            raise TypeError(
                f"Malformed metadata entry in {metadata_path}: key={key!r}"
            )
        normalized[key] = dict(value)
    return normalized


def atomic_write_bytes(
    path: Path, data: bytes, *, mode: int | None = None
) -> None:
    """Atomically replace ``path`` via sibling temp file, fsync, and ``os.replace``."""

    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        mode = (
            stat.S_IMODE(path.stat().st_mode)
            if path.exists()
            else _DEFAULT_FILE_MODE
        )
    fd, tmp_name = tempfile.mkstemp(
        prefix=f"{_TOOL_TMP_PREFIX}tmp-{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path, text: str) -> None:
    """Atomically write UTF-8 text preserving existing file permissions."""

    atomic_write_bytes(path, text.encode("utf-8"))


def write_json(path: Path, payload: object) -> None:
    """Atomically write UTF-8 JSON with deterministic formatting and trailing newline.

    Args:
        path: Destination path.
        payload: JSON-serializable object.
    """

    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(path, text + "\n")


def sha256_file(path: Path) -> str:
    """Return the hex SHA-256 digest of ``path``."""

    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


@contextlib.contextmanager
def _asset_dir_lock(asset_dir: Path) -> Iterator[None]:
    """Serialize ``--apply`` localization targeting ``asset_dir`` via flock."""

    if fcntl is None:  # pragma: no cover - non-POSIX fallback
        yield
        return
    digest = hashlib.sha256(
        str(asset_dir.resolve()).encode("utf-8")
    ).hexdigest()[:16]
    lock_file = Path(tempfile.gettempdir()) / f"til-img-{digest}.lock"
    handle = lock_file.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def sweep_stale_temp_files(asset_dir: Path) -> int:
    """Remove leftover tool-owned ``.til-img-*`` temp files in ``asset_dir``."""

    if not asset_dir.is_dir():
        return 0
    removed = 0
    for item in asset_dir.iterdir():
        if not item.is_file():
            continue
        if item.name.startswith(_TOOL_TMP_PREFIX):
            item.unlink(missing_ok=True)
            removed += 1
    return removed


def _index_slot_free(asset_dir: Path, stem: str, index: int) -> bool:
    """Return True if no existing file in ``asset_dir`` occupies ``<stem>_<index>.*``."""

    if not asset_dir.is_dir():
        return True
    for item in asset_dir.iterdir():
        if not item.is_file():
            continue
        if parse_existing_index(item.name, stem) == index:
            return False
    return True


def _is_valid_svg_file(path: Path) -> bool:
    """Stream-validate that ``path`` is well-formed SVG XML without active content."""

    allowed_ns = {"", "http://www.w3.org/2000/svg"}
    forbidden_tags = {
        "script",
        "foreignobject",
        "animate",
        "set",
        "animatemotion",
        "animatetransform",
        "handler",
        "iframe",
    }
    safe_data_prefixes = (
        "data:image/png;",
        "data:image/jpeg;",
        "data:image/webp;",
        "data:image/gif;",
    )
    root_seen = False
    try:
        with path.open("rb") as handle:
            for event, elem in ET.iterparse(handle, events=("start", "end")):
                tag = elem.tag
                if "}" in tag:
                    ns, local = tag[1:].split("}", 1)
                else:
                    ns, local = "", tag
                local_lower = local.lower()
                if event == "start":
                    if not root_seen:
                        if local_lower != "svg" or ns not in allowed_ns:
                            return False
                        root_seen = True
                    elif local_lower in forbidden_tags:
                        return False
                    for attr_name, attr_val in elem.attrib.items():
                        attr_local = attr_name.rsplit("}", 1)[-1].lower()
                        if attr_local.startswith("on"):
                            return False
                        if attr_local == "href":
                            normalized = "".join(attr_val.split()).lower()
                            if normalized.startswith(
                                ("javascript:", "vbscript:")
                            ):
                                return False
                            if normalized.startswith(
                                "data:"
                            ) and not normalized.startswith(
                                safe_data_prefixes
                            ):
                                return False
                else:
                    elem.clear()
    except (ET.ParseError, OSError, UnicodeError):
        return False
    return root_seen


def _verify_reusable_asset(
    existing_abs: Path, entry: Mapping[str, object]
) -> bool:
    """Verify on-disk asset integrity before reusing a metadata mapping."""

    if not existing_abs.is_file():
        return False
    if existing_abs.suffix.lower() == ".svg" and not _is_valid_svg_file(
        existing_abs
    ):
        return False
    actual_sha = sha256_file(existing_abs)
    stored_sha = entry.get("stored_sha256")
    if isinstance(stored_sha, str) and stored_sha:
        return actual_sha == stored_sha

    content_sha = entry.get("content_sha256")
    stored_format = str(entry.get("stored_format") or "").lower()
    source_ct = str(entry.get("source_content_type") or "").lower()
    if isinstance(content_sha, str) and content_sha:
        if actual_sha == content_sha:
            return True
        # Legacy entries created before `stored_sha256` stored the pre-transcode
        # digest for raster-to-WebP conversions; verify genuine WebP header.
        if stored_format == "webp" and source_ct not in ("", "image/webp"):
            with existing_abs.open("rb") as handle:
                header = handle.read(12)
            return (
                len(header) >= 12
                and header[:4] == b"RIFF"
                and header[8:12] == b"WEBP"
            )
        return False
    return False


def utc_now_iso() -> str:
    """Return timezone-aware UTC timestamp in ISO-8601 format."""

    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()


def classify_storage_mode(
    downloaded_file: Path, url: str, content_type: str
) -> tuple[str, str]:
    """Decide whether to pass through original bytes or transcode to WebP.

    Inspects downloaded bytes via Pillow / streaming SVG XML validation BEFORE
    trusting URL extensions so HTML error pages served at ``.gif``/``.svg``
    URLs are rejected.

    Args:
        downloaded_file: Temporary downloaded payload path.
        url: Source URL, used for fallback hinting and diagnostics.
        content_type: HTTP content type for the downloaded payload.

    Returns:
        Tuple ``(mode, extension)`` where mode is ``passthrough`` or ``webp``.

    Raises:
        ValueError: If the payload cannot be identified as supported image input.
    """

    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(downloaded_file) as image:
            fmt = (image.format or "").strip().lower()
            if fmt == "gif":
                return ("passthrough", ".gif")
            # Keep WebP as-is to avoid generation-loss from unnecessary re-encode.
            if fmt == "webp":
                return ("passthrough", ".webp")
            if fmt in {"jpeg", "jpg", "png", "bmp", "tiff", "avif"}:
                return ("webp", ".webp")
    except UnidentifiedImageError as exc:
        if _is_valid_svg_file(downloaded_file):
            return ("passthrough", ".svg")
        raise ValueError(
            f"Unsupported or invalid image payload: {url}"
        ) from exc

    raise ValueError(f"Unable to classify downloaded image payload: {url}")


def convert_to_webp(
    source_path: Path, target_tmp_path: Path, quality: int, method: int
) -> None:
    """Convert image payload to WebP with EXIF orientation normalization.

    Args:
        source_path: Source image path.
        target_tmp_path: Destination temporary path for encoded WebP.
        quality: WebP quality value in `[0, 100]`.
        method: WebP encoder effort in `[0, 6]`.
    """

    from PIL import Image, ImageOps

    with Image.open(source_path) as image:
        # Normalize orientation before conversion so markdown viewers display
        # consistent results regardless of EXIF-aware rendering differences.
        image = ImageOps.exif_transpose(image)
        if image.mode not in {"RGB", "RGBA"}:
            if "A" in image.getbands():
                image = image.convert("RGBA")
            else:
                image = image.convert("RGB")
        image.save(
            target_tmp_path,
            format="WEBP",
            quality=quality,
            method=method,
            optimize=True,
        )


def download_binary(session, url: str, target_path: Path) -> tuple[str, str]:
    """Download URL bytes to disk while computing a SHA-256 digest.

    Args:
        session: Configured HTTP session.
        url: Source URL.
        target_path: Temporary destination path.

    Returns:
        Tuple of normalized response content type and SHA-256 hex digest.

    Raises:
        requests.RequestException: On network/HTTP errors.
        ValueError: If zero bytes are downloaded.
    """

    with session.get(url, timeout=(5, 30), stream=True) as response:
        response.raise_for_status()
        content_type = (
            response.headers.get("Content-Type", "")
            .split(";", 1)[0]
            .strip()
            .lower()
        )
        hasher = hashlib.sha256()
        bytes_written = 0
        with target_path.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                handle.write(chunk)
                hasher.update(chunk)
                bytes_written += len(chunk)
    if bytes_written == 0:
        raise ValueError(f"Downloaded empty payload: {url}")
    return content_type, hasher.hexdigest()


def stage_url_asset(
    *,
    session,
    url: str,
    asset_dir: Path,
    stem: str,
    index: int,
    quality: int,
    method: int,
) -> tuple[Path, str, str, str, str, str]:
    """Download and encode one URL into a sibling temporary file (uncommitted).

    Returns:
        Tuple ``(staged_tmp_path, filename, stored_format, source_content_type,
        source_sha256, stored_sha256)``. The caller promotes ``staged_tmp_path``
        to ``asset_dir / filename`` only after the metadata WAL has been committed.
    """

    asset_dir.mkdir(parents=True, exist_ok=True)
    download_path = asset_dir / f"{_TOOL_TMP_PREFIX}dl-{uuid.uuid4().hex}"
    stage_tmp = asset_dir / f"{_TOOL_TMP_PREFIX}stage-{uuid.uuid4().hex}"

    try:
        content_type, source_digest = download_binary(
            session=session, url=url, target_path=download_path
        )
        mode, ext = classify_storage_mode(
            downloaded_file=download_path, url=url, content_type=content_type
        )
        filename = (
            f"{stem}_{index:03d}{ext if mode == 'passthrough' else '.webp'}"
        )

        if mode == "passthrough":
            os.replace(download_path, stage_tmp)
            stored_format = ext.lstrip(".")
            stored_digest = source_digest
        else:
            convert_to_webp(
                source_path=download_path,
                target_tmp_path=stage_tmp,
                quality=quality,
                method=method,
            )
            stored_format = "webp"
            stored_digest = sha256_file(stage_tmp)

        with stage_tmp.open("rb") as handle:
            os.fsync(handle.fileno())

        return (
            stage_tmp,
            filename,
            stored_format,
            content_type,
            source_digest,
            stored_digest,
        )
    except BaseException:
        stage_tmp.unlink(missing_ok=True)
        raise
    finally:
        download_path.unlink(missing_ok=True)


def resolve_url_for_markdown(
    *,
    config: Config,
    session,
    markdown_path: Path,
    url: str,
    metadata: dict[str, dict[str, object]],
    asset_dir: Path,
    stem: str,
    next_index_ref: list[int],
    staged_assets: list[tuple[Path, Path]] | None = None,
) -> ResolveResult:
    """Resolve one external URL to a local relative asset path.

    In apply mode, downloaded assets remain in sibling ``.tmp.*`` files and are
    appended to ``staged_assets`` so the caller commits them in crash-safe
    3-step POSIX WAL order (metadata WAL -> asset rename -> md).
    """

    existing = (
        metadata.get(url) if isinstance(metadata.get(url), dict) else None
    )
    if existing:
        relative_path = existing.get("relative_path")
        if isinstance(relative_path, str):
            existing_abs = markdown_path.parent / Path(relative_path)
            if _verify_reusable_asset(existing_abs, existing):
                return ResolveResult(
                    relative_path=relative_path,
                    status="reused",
                )

    reused_index: int | None = None
    if existing:
        existing_rel = existing.get("relative_path")
        if isinstance(existing_rel, str):
            candidate_idx = parse_existing_index(Path(existing_rel).name, stem)
            if candidate_idx is not None and _index_slot_free(
                asset_dir, stem, candidate_idx
            ):
                reused_index = candidate_idx

    index = reused_index if reused_index is not None else next_index_ref[0]

    guessed = guess_extension_from_url(url)
    planned_ext = guessed if guessed in PASSTHROUGH_EXTENSIONS else ".webp"
    planned_relative = (
        Path(asset_dir.name) / f"{stem}_{index:03d}{planned_ext}"
    ).as_posix()

    if not config.apply:
        if reused_index is None:
            next_index_ref[0] += 1
        return ResolveResult(
            relative_path=planned_relative,
            status="planned",
        )

    if staged_assets is None:
        raise ValueError("staged_assets list is required in apply mode")

    (
        stage_tmp,
        filename,
        stored_format,
        source_content_type,
        source_digest,
        stored_digest,
    ) = stage_url_asset(
        session=session,
        url=url,
        asset_dir=asset_dir,
        stem=stem,
        index=index,
        quality=config.quality,
        method=config.method,
    )

    if reused_index is None:
        next_index_ref[0] += 1

    final_path = asset_dir / filename
    staged_assets.append((stage_tmp, final_path))

    relative = (Path(asset_dir.name) / filename).as_posix()
    now = utc_now_iso()
    created_at = now
    if existing and isinstance(existing.get("created_at_utc"), str):
        created_at = str(existing["created_at_utc"])

    metadata[url] = {
        "relative_path": relative,
        "content_sha256": source_digest,
        "stored_sha256": stored_digest,
        "source_content_type": source_content_type,
        "stored_format": stored_format,
        "created_at_utc": created_at,
        "last_verified_at_utc": now,
    }

    return ResolveResult(
        relative_path=relative,
        status="downloaded",
    )


def process_markdown_file(
    markdown_path: Path, config: Config, session
) -> FileResult:
    """Process one markdown file from scan to crash-safe WAL write-back.

    Commits in 3-step POSIX WAL order:
      1. Atomic ``.image-localize-map.json`` WAL replace
      2. Atomic promotion of staged ``.tmp.*`` assets to final filenames
      3. Atomic Markdown file replace
    """

    rel_markdown = to_posix_relative(markdown_path, config.root)
    result = FileResult(markdown_path=rel_markdown)

    asset_dir = markdown_path.parent / f"{markdown_path.stem}.assets"
    lock_ctx = (
        _asset_dir_lock(asset_dir)
        if config.apply
        else contextlib.nullcontext()
    )

    with lock_ctx:
        content = markdown_path.read_text(encoding="utf-8")
        matches = list(iter_external_image_matches(content))
        result.image_links_found = len(matches)
        if not matches:
            return result

        if config.apply:
            sweep_stale_temp_files(asset_dir)

        metadata_path = asset_dir / config.metadata_name
        metadata = load_metadata(metadata_path)
        metadata_before = json.dumps(
            metadata, ensure_ascii=False, sort_keys=True
        )

        next_index = [
            next_index_start(
                asset_dir=asset_dir, metadata=metadata, stem=markdown_path.stem
            )
        ]
        url_to_relative: dict[str, str] = {}
        staged_assets: list[tuple[Path, Path]] = []
        strict_aborted = False

        try:
            for match in matches:
                url = match.url
                if url in url_to_relative:
                    # Resolve once per URL; multiple markdown occurrences reuse mapping.
                    continue
                try:
                    resolved = resolve_url_for_markdown(
                        config=config,
                        session=session,
                        markdown_path=markdown_path,
                        url=url,
                        metadata=metadata,
                        asset_dir=asset_dir,
                        stem=markdown_path.stem,
                        next_index_ref=next_index,
                        staged_assets=staged_assets,
                    )
                    url_to_relative[url] = resolved.relative_path
                    if resolved.status == "reused":
                        result.reused_urls += 1
                    elif resolved.status == "planned":
                        result.planned_urls += 1
                    elif resolved.status == "downloaded":
                        result.downloaded_urls += 1
                except Exception as exc:  # noqa: BLE001
                    message = f"{rel_markdown}: {url}: {exc}"
                    result.errors.append(message)
                    if config.strict:
                        strict_aborted = True
                        break
                    # Prune stale uncommitted WAL entry for a URL that failed now.
                    stale = metadata.get(url)
                    if isinstance(stale, dict):
                        rel_val = stale.get("relative_path")
                        if not isinstance(
                            rel_val, str
                        ) or not _verify_reusable_asset(
                            markdown_path.parent / Path(rel_val), stale
                        ):
                            metadata.pop(url, None)

            if strict_aborted:
                return result

            result.resolved_urls = dict(url_to_relative)
            rewritten_content, rewritten_count = rewrite_markdown_with_mapping(
                content, url_to_relative
            )
            result.rewritten_links = rewritten_count
            result.would_change = rewritten_content != content

            if config.apply:
                metadata_after = json.dumps(
                    metadata, ensure_ascii=False, sort_keys=True
                )
                # Step 1 (WAL): Persist metadata atomically before promoting assets.
                if metadata_after != metadata_before:
                    write_json(metadata_path, metadata)
                    result.wrote_metadata = True

                # Step 2 (Assets): Promote staged .tmp files to final asset paths.
                for stage_tmp, final_path in staged_assets:
                    os.replace(stage_tmp, final_path)

                # Step 3 (Markdown): Revalidate against concurrent edits, then replace.
                if result.would_change:
                    try:
                        current_content = markdown_path.read_text(
                            encoding="utf-8"
                        )
                    except OSError as exc:
                        result.errors.append(
                            f"{rel_markdown}: cannot revalidate markdown before write: {exc}"
                        )
                    else:
                        if current_content != content:
                            result.errors.append(
                                f"{rel_markdown}: modified concurrently during image localization; "
                                "preserving edited file (downloaded assets remain cached for rerun)"
                            )
                        else:
                            atomic_write_text(markdown_path, rewritten_content)
                            result.wrote_markdown = True
        finally:
            for stage_tmp, _ in staged_assets:
                stage_tmp.unlink(missing_ok=True)

    return result


def process_markdown_file_fail_soft(
    markdown_path: Path, config: Config, session
) -> FileResult:
    """Process one markdown file and convert unexpected exceptions to file errors."""

    try:
        return process_markdown_file(
            markdown_path, config=config, session=session
        )
    except Exception as exc:  # noqa: BLE001
        # Fail-soft default: preserve per-file failures in result stream.
        rel_markdown = to_posix_relative(markdown_path, config.root)
        return FileResult(
            markdown_path=rel_markdown,
            errors=[f"{rel_markdown}: {exc}"],
        )


def default_parallel_jobs() -> int:
    """Return conservative auto worker count for I/O-heavy file processing."""

    cpu_count = os.cpu_count() or 2
    return max(2, min(8, cpu_count * 2))


def resolve_effective_jobs(config: Config, file_count: int) -> int:
    """Resolve final worker count after strict-mode and file-count constraints."""

    if file_count <= 1:
        return 1
    if config.strict:
        return 1
    requested = (
        config.jobs if config.jobs is not None else default_parallel_jobs()
    )
    return max(1, min(int(requested), file_count))


def create_thread_local_session_provider(
    config: Config,
) -> tuple[Callable[[], object], Callable[[], None]]:
    """Create thread-local session accessor and bulk closer for parallel workers."""

    local_state = threading.local()
    session_lock = threading.Lock()
    sessions: list[object] = []

    def get_session():
        if not config.apply:
            return None
        session = getattr(local_state, "session", None)
        if session is None:
            session = create_http_session()
            local_state.session = session
            with session_lock:
                sessions.append(session)
        return session

    def close_sessions() -> None:
        for session in sessions:
            try:
                session.close()
            except OSError:
                # Best-effort cleanup only; run outcome is already determined.
                continue

    return get_session, close_sessions


def summarize(results: Sequence[FileResult]) -> dict[str, int]:
    """Aggregate global counters across file-level processing results.

    Args:
        results: Per-file processing results.

    Returns:
        Dictionary of top-level summary metrics used in console/report output.
    """

    return {
        "files_scanned": len(results),
        "files_with_image_links": sum(
            1 for r in results if r.image_links_found > 0
        ),
        "total_image_links_found": sum(r.image_links_found for r in results),
        "rewritten_links": sum(r.rewritten_links for r in results),
        "reused_urls": sum(r.reused_urls for r in results),
        "planned_urls": sum(r.planned_urls for r in results),
        "downloaded_urls": sum(r.downloaded_urls for r in results),
        "files_would_change": sum(1 for r in results if r.would_change),
        "files_wrote_markdown": sum(1 for r in results if r.wrote_markdown),
        "files_wrote_metadata": sum(1 for r in results if r.wrote_metadata),
        "error_count": sum(len(r.errors) for r in results),
    }


def resolve_progress_enabled(
    progress_mode: str, progress_stream: TextIO
) -> bool:
    """Resolve progress-bar state from CLI mode and terminal context.

    Args:
        progress_mode: One of ``auto``, ``on``, or ``off``.
        progress_stream: Output stream used by the progress bar.

    Returns:
        ``True`` when progress bar should be enabled.
    """

    if progress_mode == "on":
        return True
    if progress_mode == "off":
        return False
    isatty = getattr(progress_stream, "isatty", None)
    if callable(isatty):
        try:
            return bool(isatty())
        except (OSError, ValueError):
            return False
    return False


def render_progress_mode(progress_mode: str, progress_enabled: bool) -> str:
    """Render progress-mode label for start banner output."""

    if progress_mode == "auto":
        return f"auto->{'on' if progress_enabled else 'off'}"
    return progress_mode


def format_file_result_line(result: FileResult) -> str:
    """Render one compact file-result line for verbose mode."""

    return (
        f"{result.markdown_path}: "
        f"found={result.image_links_found} "
        f"rewritten={result.rewritten_links} "
        f"reused={result.reused_urls} "
        f"planned={result.planned_urls} "
        f"downloaded={result.downloaded_urls} "
        f"errors={len(result.errors)}"
    )


def render_jobs_label(config: Config, jobs_effective: int) -> str:
    """Render requested/effective jobs label for banner and report metadata."""

    requested = str(config.jobs) if config.jobs is not None else "auto"
    if requested == str(jobs_effective):
        return requested
    return f"{requested}->{jobs_effective}"


def print_run_start(
    config: Config,
    markdown_files: Sequence[Path],
    progress_enabled: bool,
    jobs_effective: int,
) -> None:
    """Print concise run banner before processing starts."""

    mode = "APPLY" if config.apply else "DRY-RUN"
    progress_label = render_progress_mode(
        config.progress_mode, progress_enabled
    )
    verbose_label = "on" if config.verbose else "off"
    strict_label = "on" if config.strict else "off"
    jobs_label = render_jobs_label(config, jobs_effective)
    print(
        f"[{mode}] root={config.root} files={len(markdown_files)} "
        f"progress={progress_label} verbose={verbose_label} strict={strict_label} jobs={jobs_label}"
    )


def print_summary(config: Config, results: Sequence[FileResult]) -> None:
    """Print human-readable run summary to stdout/stderr.

    Args:
        config: Run configuration (used for mode labeling).
        results: Per-file processing results.
    """

    summary = summarize(results)
    mode = "APPLY" if config.apply else "DRY-RUN"
    print(f"[{mode}] processed {summary['files_scanned']} markdown files")
    print(
        "links: "
        f"found={summary['total_image_links_found']} "
        f"rewritten={summary['rewritten_links']} "
        f"reused_urls={summary['reused_urls']} "
        f"planned_urls={summary['planned_urls']} "
        f"downloaded_urls={summary['downloaded_urls']}"
    )
    print(
        "files: "
        f"would_change={summary['files_would_change']} "
        f"wrote_markdown={summary['files_wrote_markdown']} "
        f"wrote_metadata={summary['files_wrote_metadata']}"
    )
    if summary["error_count"] > 0:
        print(f"errors: {summary['error_count']}", file=sys.stderr)
        for file_result in results:
            for message in file_result.errors:
                print(f"  - {message}", file=sys.stderr)


def write_report(
    config: Config, results: Sequence[FileResult], jobs_effective: int
) -> None:
    """Optionally write a machine-readable JSON report.

    Args:
        config: Run configuration, including optional ``report_json`` path.
        results: Per-file processing results.
        jobs_effective: Worker count actually used for this run.
    """

    if not config.report_json:
        return
    payload = {
        "generated_at_utc": utc_now_iso(),
        "mode": "apply" if config.apply else "dry-run",
        "root": str(config.root),
        "include": list(config.include),
        "exclude": list(config.exclude),
        "jobs_requested": config.jobs if config.jobs is not None else "auto",
        "jobs_effective": jobs_effective,
        "summary": summarize(results),
        "files": [dataclasses.asdict(item) for item in results],
    }
    write_json(config.report_json, payload)


def main() -> int:
    """Run CLI workflow end-to-end.

    Returns:
        Exit code: ``0`` on success, ``1`` when any processing error occurred,
        and ``2`` for argument or environment validation failures.
    """

    config = parse_args()
    if config.apply:
        ensure_apply_dependencies()

    if not config.root.is_dir():
        print(f"error: root does not exist: {config.root}", file=sys.stderr)
        return 2

    markdown_files = discover_markdown_files(
        config.root, config.include, config.exclude
    )
    if not markdown_files:
        print("No markdown files matched include/exclude rules.")
        return 0

    progress_stream = sys.stderr
    jobs_effective = resolve_effective_jobs(config, len(markdown_files))
    progress_enabled = resolve_progress_enabled(
        config.progress_mode, progress_stream
    )
    tqdm = ensure_tqdm_dependency() if progress_enabled else None
    print_run_start(config, markdown_files, progress_enabled, jobs_effective)

    results: list[FileResult] = []
    progress_bar = (
        tqdm(
            total=len(markdown_files),
            unit="file",
            desc="Localizing markdown images",
            dynamic_ncols=True,
            file=progress_stream,
        )
        if progress_enabled
        else None
    )
    running_rewritten = 0
    running_errors = 0

    def emit_file_result(file_result: FileResult) -> None:
        nonlocal running_rewritten, running_errors
        results.append(file_result)
        running_rewritten += file_result.rewritten_links
        running_errors += len(file_result.errors)
        if progress_bar is not None:
            progress_bar.update(1)
            progress_bar.set_postfix(
                rewritten=running_rewritten,
                errors=running_errors,
                refresh=False,
            )
        if config.verbose:
            line = format_file_result_line(file_result)
            if progress_bar is not None:
                progress_bar.write(line)
                for message in file_result.errors:
                    progress_bar.write(f"  error: {message}", file=sys.stderr)
            else:
                print(line)
                for message in file_result.errors:
                    print(f"  error: {message}", file=sys.stderr)

    try:
        if jobs_effective == 1:
            session = create_http_session() if config.apply else None
            try:
                for markdown_path in markdown_files:
                    file_result = process_markdown_file_fail_soft(
                        markdown_path=markdown_path,
                        config=config,
                        session=session,
                    )
                    emit_file_result(file_result)
                    if config.strict and file_result.errors:
                        break
            finally:
                if session is not None:
                    session.close()
        else:
            get_session, close_worker_sessions = (
                create_thread_local_session_provider(config)
            )

            def worker(markdown_path: Path) -> FileResult:
                try:
                    worker_session = get_session()
                except Exception as exc:  # noqa: BLE001
                    rel_markdown = to_posix_relative(
                        markdown_path, config.root
                    )
                    return FileResult(
                        markdown_path=rel_markdown,
                        errors=[f"{rel_markdown}: {exc}"],
                    )
                return process_markdown_file_fail_soft(
                    markdown_path=markdown_path,
                    config=config,
                    session=worker_session,
                )

            ordered_results: list[FileResult | None] = [None] * len(
                markdown_files
            )
            try:
                with ThreadPoolExecutor(
                    max_workers=jobs_effective
                ) as executor:
                    future_to_index = {
                        executor.submit(worker, markdown_path): index
                        for index, markdown_path in enumerate(markdown_files)
                    }
                    for future in as_completed(future_to_index):
                        index = future_to_index[future]
                        try:
                            file_result = future.result()
                        except Exception as exc:  # noqa: BLE001
                            rel_markdown = to_posix_relative(
                                markdown_files[index], config.root
                            )
                            file_result = FileResult(
                                markdown_path=rel_markdown,
                                errors=[f"{rel_markdown}: {exc}"],
                            )
                        ordered_results[index] = file_result
                        emit_file_result(file_result)
            finally:
                close_worker_sessions()

            # Keep report output deterministic regardless of completion order.
            results = [item for item in ordered_results if item is not None]
    finally:
        if progress_bar is not None:
            progress_bar.close()

    print_summary(config, results)
    write_report(config, results, jobs_effective=jobs_effective)
    summary = summarize(results)
    return 1 if summary["error_count"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
