#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "loguru>=0.7",
#     "pyyaml>=6.0",
# ]
# ///
"""
A command-line utility for replacing Obsidian-style wiki-links with standard
markdown links, where URLs are extracted from the YAML frontmatter of linked
files in a vault.

Key Features:
- Ignores wiki-links inside fenced and inline code spans.
- Uses a cached exact-stem vault index (no glob injection).
- Preserves multi-pipe aliases such as [[Note|Title | Subtitle]].
- Writes processed output atomically.

Usage:
    uv run .tools/replace_wikilinks_with_urls.py --input-file <INPUT_MD> --vault-dir <VAULT_PATH> --output-file <OUTPUT_MD>
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import stat
import sys
import tempfile
from collections.abc import Iterable, Iterator
from pathlib import Path

_UMASK = os.umask(0)
os.umask(_UMASK)
_DEFAULT_MODE = 0o666 & ~_UMASK

try:
    import yaml
except ImportError:  # pragma: no cover - stdlib fallback
    yaml = None

try:
    from loguru import logger
except ImportError:  # pragma: no cover - stdlib fallback

    class _StdlibLogger:
        def __init__(self) -> None:
            self._log = logging.getLogger("replace_wikilinks_with_urls")

        def remove(self) -> None:
            self._log.handlers.clear()

        def add(self, sink, level: str = "INFO", **_kwargs) -> None:
            handler = logging.StreamHandler(sink)
            self._log.setLevel(getattr(logging, level.upper(), logging.INFO))
            self._log.addHandler(handler)

        def debug(self, msg: str) -> None:
            self._log.debug(msg)

        def info(self, msg: str) -> None:
            self._log.info(msg)

        def success(self, msg: str) -> None:
            self._log.info(msg)

        def warning(self, msg: str) -> None:
            self._log.warning(msg)

        def error(self, msg: str) -> None:
            self._log.error(msg)

        def critical(self, msg: str) -> None:
            self._log.critical(msg)

    logger = _StdlibLogger()

WIKI_LINK_REGEX = re.compile(r"\[\[([^\[\]\n]+)\]\]")
YAML_FRONTMATTER_REGEX = re.compile(
    r"^---\s*\n(.*?)\n---\s*(?:\n|$)", re.DOTALL | re.MULTILINE
)
FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
URL_PATTERN = re.compile(r"^https?://", re.IGNORECASE)


def _is_escaped(text: str, idx: int) -> bool:
    """Return True if text[idx] is preceded by an odd number of backslashes."""
    backslashes = 0
    pos = idx - 1
    while pos >= 0 and text[pos] == "\\":
        backslashes += 1
        pos -= 1
    return backslashes % 2 == 1


def iter_prose_lines(lines: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """Yield (line, is_prose) skipping CommonMark fenced code blocks."""
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in lines:
        raw = line.rstrip("\r\n")
        if in_fence:
            stripped = raw.lstrip(" ")
            indent = len(raw) - len(stripped)
            if (
                indent <= 3
                and stripped.startswith(fence_char * fence_len)
                and stripped.rstrip(" \t").strip(fence_char) == ""
            ):
                in_fence = False
            yield line, False
            continue

        match = FENCE_OPEN_RE.match(raw)
        if match:
            marker, info = match.group(1), match.group(2)
            if not (marker[0] == "`" and "`" in info):
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                yield line, False
                continue

        yield line, True


def inline_code_ranges(line: str) -> list[tuple[int, int]]:
    """Return [start, end) ranges of inline backtick code spans in one line."""
    ranges: list[tuple[int, int]] = []
    pos = 0
    length = len(line)

    while pos < length:
        if line[pos] == "`" and not _is_escaped(line, pos):
            run_end = pos
            while run_end < length and line[run_end] == "`":
                run_end += 1
            tick_len = run_end - pos
            delim = "`" * tick_len
            search = run_end
            close_idx = -1
            while search < length:
                found = line.find(delim, search)
                if found == -1:
                    break
                before_ok = found == run_end or line[found - 1] != "`"
                after_pos = found + tick_len
                after_ok = after_pos == length or line[after_pos] != "`"
                if before_ok and after_ok:
                    close_idx = found
                    break
                search = found + 1
            if close_idx != -1:
                code_end = close_idx + tick_len
                ranges.append((pos, code_end))
                pos = code_end
                continue
            pos = run_end
            continue
        pos += 1

    return ranges


def _in_code_ranges(
    match: re.Match[str], code_ranges: list[tuple[int, int]]
) -> bool:
    """Return True if either match delimiter falls inside an inline code span."""
    return any(
        s <= match.start() < e or s < match.end() <= e for s, e in code_ranges
    )


def atomic_write_text(
    path: Path, content: str, encoding: str = "utf-8"
) -> None:
    """Atomically write text to path via sibling tempfile, fsync, and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = (
        stat.S_IMODE(path.stat().st_mode) if path.exists() else _DEFAULT_MODE
    )
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.tmp.",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


class VaultIndex:
    """Cached exact-stem index of Markdown files in an Obsidian vault."""

    def __init__(self, vault_dir: Path) -> None:
        self.vault_dir = vault_dir
        self._by_stem: dict[str, list[Path]] = {}
        self._by_rel_no_ext: dict[str, Path] = {}
        md_files: list[Path] = []
        for root_str, dirs, files in os.walk(vault_dir):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            root_path = Path(root_str)
            for fname in sorted(files):
                if fname.startswith(".") or not fname.lower().endswith(".md"):
                    continue
                md_path = root_path / fname
                if md_path.is_file():
                    md_files.append(md_path)
        md_files.sort(key=lambda p: p.relative_to(vault_dir).as_posix())
        for md_path in md_files:
            rel_posix = md_path.relative_to(vault_dir).as_posix()
            self._by_stem.setdefault(md_path.stem, []).append(md_path)
            if rel_posix.lower().endswith(".md"):
                self._by_rel_no_ext[rel_posix[:-3]] = md_path

    def find(self, file_basename: str) -> Path | None:
        """Find a Markdown file by exact stem or vault-relative path."""
        normalized = file_basename.strip()
        if normalized.lower().endswith(".md"):
            normalized = normalized[:-3]

        if "/" in normalized:
            rel_query = normalized.lstrip("/")
            if not rel_query:
                logger.warning(f"File not found for link: [[{file_basename}]]")
                return None
            exact = self._by_rel_no_ext.get(rel_query)
            if exact is not None:
                return exact
            suffix = f"/{rel_query}"
            matches = [
                path
                for rel, path in self._by_rel_no_ext.items()
                if rel.endswith(suffix)
            ]
        else:
            matches = self._by_stem.get(normalized, [])
        if not matches:
            logger.warning(f"File not found for link: [[{file_basename}]]")
            return None

        if len(matches) > 1:
            logger.warning(
                f"Multiple files found for [[{file_basename}]]. "
                f"Using the first one: {matches[0]}"
            )
            logger.debug(f"All found paths: {[str(p) for p in matches]}")
        return matches[0]


def parse_wikilink(link_content: str) -> tuple[str, str]:
    """Split wiki-link inner text into (file_basename, display_text)."""
    if "|" in link_content:
        left, right = link_content.split("|", 1)
        file_part = left.strip()
        display_text = right.strip() or file_part
    else:
        file_part = link_content.strip()
        display_text = file_part

    file_basename = file_part.split("#", 1)[0].strip()
    return file_basename, display_text


def _parse_simple_frontmatter(yaml_content: str) -> dict[str, str]:
    """Minimal key: value parser used only when PyYAML is not installed."""
    metadata: dict[str, str] = {}
    for line in yaml_content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        key = key.strip()
        value = value.strip()
        if (
            len(value) >= 2
            and value[0] == value[-1]
            and value[0] in ("'", '"')
        ):
            value = value[1:-1]
        if key:
            metadata[key] = value
    return metadata


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """Set up and parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Replaces wiki-links with standard markdown links using URLs "
            "from file metadata."
        ),
        formatter_class=argparse.RawTextHelpFormatter,
        epilog="""
Example Usage:
  uv run .tools/replace_wikilinks_with_urls.py \\
    --input-file "My Note.md" \\
    --vault-dir "/path/to/obsidian/vault" \\
    --output-file "processed_note.md"
""",
    )
    parser.add_argument(
        "--input-file",
        type=Path,
        required=True,
        help="Path to the markdown file containing wiki-links to replace.",
    )
    parser.add_argument(
        "--vault-dir",
        type=Path,
        required=True,
        help="Path to the root directory of the Obsidian vault to search recursively.",
    )
    parser.add_argument(
        "--output-file",
        type=Path,
        required=True,
        help="Path to the output file where the processed content will be saved.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose (DEBUG) logging for more detailed output.",
    )
    return parser.parse_args(argv)


def extract_url_from_metadata(file_path: Path) -> str | None:
    """Extract the primary URL from a markdown file's YAML frontmatter."""
    if not file_path.is_file():
        logger.warning(f"File not found: {file_path}")
        return None

    try:
        content = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        logger.warning(f"Failed to read {file_path}: {exc}")
        return None

    match = YAML_FRONTMATTER_REGEX.match(content)
    if not match:
        logger.debug(f"No YAML frontmatter found in: {file_path}")
        return None

    yaml_content = match.group(1)
    if yaml is not None:
        try:
            metadata = yaml.safe_load(yaml_content)
        except yaml.YAMLError as exc:
            logger.warning(f"Failed to parse YAML in {file_path}: {exc}")
            return None
    else:
        metadata = _parse_simple_frontmatter(yaml_content)

    if not isinstance(metadata, dict):
        logger.debug(f"Invalid YAML structure in: {file_path}")
        return None

    url = metadata.get("source") or metadata.get("url") or metadata.get("link")
    if url:
        logger.debug(f"Found URL '{url}' in specific field in {file_path}")
        return str(url)

    def find_url_in_value(value: object) -> str | None:
        if isinstance(value, str) and URL_PATTERN.match(value):
            return value
        if isinstance(value, list):
            for item in value:
                found = find_url_in_value(item)
                if found:
                    return found
        elif isinstance(value, dict):
            for nested in value.values():
                found = find_url_in_value(nested)
                if found:
                    return found
        return None

    for key, value in metadata.items():
        found_url = find_url_in_value(value)
        if found_url:
            logger.debug(
                f"Found URL '{found_url}' in field '{key}' in {file_path}"
            )
            return found_url

    logger.debug(f"No URL found in metadata of: {file_path}")
    return None


def build_link_url_map(
    content: str,
    vault_dir: Path,
    vault_index: VaultIndex | None = None,
) -> dict[str, tuple[str, str | None]]:
    """Map prose wiki-links to (display_text, url) pairs, skipping code."""
    link_map: dict[str, tuple[str, str | None]] = {}
    index = vault_index if vault_index is not None else VaultIndex(vault_dir)

    for line, is_prose in iter_prose_lines(content.splitlines(keepends=True)):
        if not is_prose or "[[" not in line:
            continue
        code_ranges = inline_code_ranges(line)
        for match in WIKI_LINK_REGEX.finditer(line):
            if _in_code_ranges(match, code_ranges):
                continue
            link_content = match.group(1)
            if link_content in link_map:
                continue

            file_basename, display_text = parse_wikilink(link_content)
            if not file_basename:
                logger.debug(f"Skipping header-only link: [[{link_content}]]")
                link_map[link_content] = (display_text, None)
                continue

            logger.info(f"Processing link: [[{link_content}]]")
            linked_file = index.find(file_basename)
            if linked_file:
                url = extract_url_from_metadata(linked_file)
                if url:
                    logger.success(f"Found URL for [[{file_basename}]]: {url}")
                    link_map[link_content] = (display_text, url)
                else:
                    logger.info(
                        f"No URL found in metadata for [[{file_basename}]]"
                    )
                    link_map[link_content] = (display_text, None)
            else:
                link_map[link_content] = (display_text, None)

    return link_map


def replace_wikilinks(
    content: str, link_map: dict[str, tuple[str, str | None]]
) -> str:
    """Replace prose wiki-links with markdown links, leaving code untouched."""
    out: list[str] = []
    for line, is_prose in iter_prose_lines(content.splitlines(keepends=True)):
        if not is_prose or "[[" not in line:
            out.append(line)
            continue
        code_ranges = inline_code_ranges(line)

        def replace_link(
            match: re.Match[str], ranges: list[tuple[int, int]] = code_ranges
        ) -> str:
            if _in_code_ranges(match, ranges):
                return match.group(0)
            link_content = match.group(1)
            if link_content in link_map:
                display_text, url = link_map[link_content]
                if url:
                    return f"[{display_text}]({url})"
            return match.group(0)

        out.append(WIKI_LINK_REGEX.sub(replace_link, line))
    return "".join(out)


def main(argv: list[str] | None = None) -> None:
    """Main entry point for replacing wiki-links with metadata URLs."""
    args = parse_arguments(argv)

    logger.remove()
    log_level = "DEBUG" if args.verbose else "INFO"
    logger.add(
        sys.stderr,
        level=log_level,
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
            "<level>{level: <8}</level> | <level>{message}</level>"
        ),
    )

    if not args.input_file.is_file():
        logger.critical(f"Input file does not exist: {args.input_file}")
        sys.exit(1)
    if not args.vault_dir.is_dir():
        logger.critical(f"Vault directory does not exist: {args.vault_dir}")
        sys.exit(1)

    try:
        args.output_file.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.critical(
            f"Could not create output directory {args.output_file.parent}: {exc}"
        )
        sys.exit(1)

    logger.info(f"Reading input file: {args.input_file}")
    try:
        content = args.input_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        logger.critical(f"Failed to read input file: {exc}")
        sys.exit(1)

    logger.info("Building link-to-URL mapping...")
    link_map = build_link_url_map(content, args.vault_dir)

    total_links = len(link_map)
    links_with_urls = sum(1 for _, (_, url) in link_map.items() if url)
    logger.info(f"Found {total_links} unique wiki-links")
    logger.info(f"Successfully mapped {links_with_urls} links to URLs")

    logger.info("Replacing wiki-links...")
    processed_content = replace_wikilinks(content, link_map)

    try:
        atomic_write_text(args.output_file, processed_content)
        logger.success(f"Processed content written to: {args.output_file}")
        logger.info(
            f"Replaced {links_with_urls}/{total_links} wiki-links with URLs"
        )
    except OSError as exc:
        logger.critical(f"Failed to write output file: {exc}")
        sys.exit(1)


if __name__ == "__main__":
    main()
