#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "loguru>=0.7",
# ]
# ///
"""
A command-line utility for parsing Obsidian-style wiki-links from a markdown file,
locating the linked files within a specified vault directory, and aggregating
their contents into a single markdown file.

Key Features:
- Extracts unique wiki-links from prose (ignoring fenced and inline code).
- Indexes a vault directory once with exact stem matching (no glob injection).
- Handles link aliases ([[filename|alias]]) and header links ([[filename#header]]).
- Writes aggregated output atomically (including truncating on empty links).

Usage:
    uv run .tools/aggregate_wikilinks.py --input-file <INPUT_MD> --vault-dir <VAULT_PATH> --output-file <OUTPUT_MD>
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
    from loguru import logger
except ImportError:  # pragma: no cover - stdlib fallback

    class _StdlibLogger:
        def __init__(self) -> None:
            self._log = logging.getLogger("aggregate_wikilinks")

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
FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")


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


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """Set up and parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Extracts linked files from an Obsidian vault based on a "
            "markdown file and aggregates their contents."
        ),
        formatter_class=argparse.RawTextHelpFormatter,
        epilog="""
Example Usage:
  uv run .tools/aggregate_wikilinks.py \\
    --input-file "My Project Note.md" \\
    --vault-dir "/path/to/your/obsidian/vault" \\
    --output-file "project_summary.md"
""",
    )
    parser.add_argument(
        "--input-file",
        type=Path,
        required=True,
        help="Path to the initial markdown file containing the wiki-links.",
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
        help="Path to the output file where aggregated contents will be saved.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable verbose (DEBUG) logging for more detailed output.",
    )
    return parser.parse_args(argv)


def extract_wiki_links_from_text(content: str) -> list[str]:
    """Extract unique file targets from prose wiki-links, skipping code."""
    unique_links: list[str] = []
    seen_links: set[str] = set()

    for line, is_prose in iter_prose_lines(content.splitlines(keepends=True)):
        if not is_prose or "[[" not in line:
            continue
        code_ranges = inline_code_ranges(line)
        for match in WIKI_LINK_REGEX.finditer(line):
            if _in_code_ranges(match, code_ranges):
                continue
            target = match.group(1)
            file_basename = target.split("|", 1)[0].split("#", 1)[0].strip()
            if file_basename and file_basename not in seen_links:
                unique_links.append(file_basename)
                seen_links.add(file_basename)

    return unique_links


def extract_wiki_links(file_path: Path) -> list[str]:
    """Extract all unique, valid wiki-link targets from a markdown file."""
    logger.info(f"Extracting links from: {file_path}")
    content = file_path.read_text(encoding="utf-8")
    unique_links = extract_wiki_links_from_text(content)
    logger.success(f"Found {len(unique_links)} unique file links.")
    logger.debug(f"File links found: {unique_links}")
    return unique_links


def main(argv: list[str] | None = None) -> None:
    """Main entry point for aggregating linked notes."""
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

    try:
        links = extract_wiki_links(args.input_file)
    except (OSError, UnicodeError) as exc:
        logger.critical(f"Failed to read input file {args.input_file}: {exc}")
        sys.exit(1)

    if not links:
        logger.warning(
            "No links found in the input file. Output will be empty."
        )
        try:
            atomic_write_text(args.output_file, "")
        except OSError as exc:
            logger.critical(
                f"Failed to write empty output file {args.output_file}: {exc}"
            )
            sys.exit(1)
        return

    vault_index = VaultIndex(args.vault_dir)
    aggregated_contents: list[str] = []
    found_count = 0
    for link_basename in links:
        logger.info(f"Processing link: [[{link_basename}]]")
        linked_file_path = vault_index.find(link_basename)
        if linked_file_path:
            logger.success(
                f"Found file at: {linked_file_path.relative_to(args.vault_dir)}"
            )
            try:
                content = linked_file_path.read_text(encoding="utf-8")
                header = f"\n\n---\n\n# Source: [[{link_basename}]]\n\n"
                aggregated_contents.append(header + content)
                found_count += 1
            except (OSError, UnicodeError) as exc:
                logger.warning(
                    f"Could not read content from {linked_file_path}: {exc}"
                )

    if not aggregated_contents:
        logger.warning(
            "No linked files were found or could be read. Output file will be empty."
        )
        final_content = ""
    else:
        logger.info(
            f"Successfully processed and aggregated {found_count} of "
            f"{len(links)} linked files."
        )
        final_content = "".join(aggregated_contents).lstrip()

    try:
        atomic_write_text(args.output_file, final_content)
        logger.success(
            f"Aggregated content successfully written to: {args.output_file}"
        )
    except OSError as exc:
        logger.critical(
            f"Failed to write to output file {args.output_file}: {exc}"
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
