"""Read-only corpus discovery, Markdown scanning, and POSIX swap primitives.

Provides pure-stdlib helpers shared by the Hugo staging adapter
(``site/prepare_content.py``) and the LLM/NotebookLM Markdown exporter
(``site/export_llm.py``).
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import os
import re
import shutil
import tempfile
import unicodedata
import urllib.parse
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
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
    r"^(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})(?:-[A-Za-z0-9._-]+)?$"
)
SAFE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
RESERVED_CATEGORIES = frozenset({"topics", "en"})
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_HEADING_ATTR_TOK_RE = re.compile(
    r'#[^\s{}#\'"`=]*'
    r'|\.[A-Za-z_][^\s{}#.\'"`=]*'
    r'|[A-Za-z_:][A-Za-z0-9_.:-]*="[^"\\\n]*"'
)
_HEADING_ATTR_RE = re.compile(
    rf"[ \t]*\{{[ \t]*(?P<attrs>(?:{_HEADING_ATTR_TOK_RE.pattern})"
    rf"(?:[ \t]+(?:{_HEADING_ATTR_TOK_RE.pattern}))*)[ \t]*\}}$"
)
_CLOSING_HASHES_RE = re.compile(r"[ \t]+#+$")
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
_BLOCK_OPEN_PREFIX_RE = re.compile(
    r"^(?P<bq>(?:[ \t]*>[ \t]?)*)"
    r"(?P<list>[ \t]*(?:[-*+]|\d+[.)])[ \t]+)?"
    r"(?P<ind>[ \t]*)"
)
_BQ_STEP_RE = re.compile(r"^[ \t]*>[ \t]?")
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
_DEFAULT_SPAN_TOKEN_RE = re.compile(r"\x00:(\d+):\x00")
BYLINE_RE = re.compile(r"^by\s+(?:@|\[@)", re.IGNORECASE)
INLINE_HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>\x00]*>")
BACKSLASH_ESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!])")
_CHAR_UNIT_CHARS = (
    r"\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff"
    r"\uf900-\ufaff\uac00-\ud7af\u1100-\u11ff\u3130-\u318f"
    r"\U00020000-\U0002ceaf"
)
_WORD_CHAR = rf"(?:(?![{_CHAR_UNIT_CHARS}])[^\W_])"
WORD_UNIT_RE = re.compile(
    rf"[{_CHAR_UNIT_CHARS}]|{_WORD_CHAR}+(?:[.'-]{_WORD_CHAR}+)*"
)
TOKEN_SPLIT_RE = re.compile(
    rf"{WORD_UNIT_RE.pattern}|(?:(?![{_CHAR_UNIT_CHARS}])[\W_])+"
)

# H2 sections that hold one-off per-week event topics rather than standing
# cross-week domains.
SPECIAL_H2_RUBRICS = frozenset({"专题", "续闻", "后续跟踪"})
SPECIAL_TOPICS_SLUG = "special-topics"
SPECIAL_TOPICS_LABEL = "专题与续闻"

# Minor historical H3 rubric variants folded into canonical topic labels.
TOPIC_ALIASES: dict[str, str] = {
    "知识管理": "写作与知识管理",
    "文章摘录": "文章与简报摘录",
    "短篇摘录": "文章与简报摘录",
    "长篇摘录": "文章与简报摘录",
    "消息简报": "文章与简报摘录",
    "摘录": "文章与简报摘录",
    "播客": "播客与视频",
    "视频": "播客与视频",
    "学术研究": "其他论文",
}

# Clean ASCII URL slugs for known standing weekly H3 domains.
TOPIC_SLUGS: dict[str, str] = {
    "生成式人工智能": "generative-ai",
    "软件与开发": "software-dev",
    "机器人": "robotics",
    "技术与互联网": "tech-internet",
    "语言模型": "llm",
    "播客与视频": "podcasts-videos",
    "推文摘录": "tweets",
    "硬件与设备": "hardware",
    "场景重建": "scene-reconstruction",
    "内容生成": "content-generation",
    "自动驾驶": "autonomous-driving",
    "语义分割": "segmentation",
    "目标检测": "object-detection",
    "SLAM": "slam",
    "其他论文": "other-papers",
    "Just For Fun": "just-for-fun",
    "其他": "misc",
    "深度估计": "depth-estimation",
    "写作与知识管理": "knowledge-management",
    "项目与团队管理": "team-management",
    "目标跟踪": "object-tracking",
    "仿真渲染": "simulation-rendering",
    "计算机与科学": "computer-science",
    "位姿估计": "pose-estimation",
    "ACGN": "acgn",
    "图书": "books",
    "超分辨率": "super-resolution",
    "文章与简报摘录": "excerpts",
    SPECIAL_TOPICS_LABEL: SPECIAL_TOPICS_SLUG,
}

_TOPIC_ALIAS_LOOKUP: dict[str, str] = {
    re.sub(r"[\s\-_]+", " ", k.strip()).casefold(): v
    for k, v in TOPIC_ALIASES.items()
}
_TOPIC_CANONICAL_LOOKUP: dict[str, tuple[str, str]] = {
    re.sub(r"[\s\-_]+", " ", label.strip()).casefold(): (label, slug)
    for label, slug in TOPIC_SLUGS.items()
}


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


@dataclass(frozen=True)
class WeeklyArticle:
    """A single article heading extracted from a weekly digest."""

    week_slug: str
    year: str
    date_iso: str
    rel_dir: Path
    h2_title: str | None
    h3_title: str | None
    title: str
    anchor: str
    level: int
    start_line: int = 0
    end_line: int = 0
    is_unheaded: bool = False


@dataclass(frozen=True)
class TopicBucket:
    """An aggregated cross-week topic archive bucket."""

    slug: str
    label: str
    articles: tuple[WeeklyArticle, ...]


@dataclass(frozen=True)
class RepoLinkResolution:
    """Outcome of resolving a relative repository ``.md`` or ``LICENSE`` link.

    ``kind`` is one of ``"ignore"``, ``"unsafe"``, ``"broken"``, ``"invalid"``,
    ``"route"``, or ``"github"``.
    """

    kind: str
    rel_path: Path | None = None
    route: tuple[str, Path] | None = None
    suffix: str = ""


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
    """Deterministically derive ISO date and newest-first weight from folder slug."""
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

    if category.casefold() in RESERVED_CATEGORIES:
        if errors is not None:
            errors.append(
                f"Reserved category directory name is not allowed: {category}"
            )
        return None
    if not SAFE_SLUG_RE.fullmatch(category) or not SAFE_SLUG_RE.fullmatch(
        note_dir.name
    ):
        if errors is not None:
            errors.append(
                "Unsafe note path (expected [A-Za-z0-9._-]+ segments): "
                f"{note_dir.relative_to(repo_root)}"
            )
        return None

    en_is_stub = False
    if en_source is not None:
        en_is_stub = is_translation_stub(en_source.read_text(encoding="utf-8"))

    date_iso, weight = parse_date_and_weight(
        note_dir.name, is_weekly=(category == "weekly")
    )
    rel_dir = note_dir.relative_to(repo_root)
    if errors is not None:
        is_published = zh_source is not None or (
            en_source is not None and not en_is_stub
        )
        if is_published and date_iso is None:
            errors.append(f"Could not derive date for {rel_dir}")
        if category == "weekly":
            week_match = WEEKLY_SLUG_RE.match(note_dir.name)
            if week_match is None or week_match.group("year") != year:
                errors.append(
                    f"Weekly folder year mismatch for {rel_dir}: "
                    f"directory year {year} != slug {note_dir.name}"
                )
    return NoteEntry(
        category=category,
        rel_dir=rel_dir,
        slug=note_dir.name,
        year=year,
        zh_source=zh_source,
        en_source=en_source,
        en_is_stub=en_is_stub,
        date_iso=date_iso,
        weight=weight,
    )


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


def build_source_routes(
    repo_root: Path, notes: list[NoteEntry]
) -> tuple[dict[Path, tuple[str, Path]], set[Path]]:
    """Map tracked source Markdown files to ``(lang, bundle_rel_dir)`` routes."""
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


def parse_wikilink_target(inner: str) -> tuple[str | None, str]:
    """Parse stripped Obsidian ``[[...]]`` body into ``(heading_or_None, display)``."""
    if inner.startswith("#"):
        target_heading, has_pipe, alias = inner[1:].partition("|")
        target_heading = target_heading.strip()
        display = (
            alias.strip() if has_pipe and alias.strip() else target_heading
        )
        return target_heading, display

    if "|" in inner:
        left, right = inner.split("|", 1)
        # Only treat `|` as an alias separator when the target contains `/`;
        # Chinese podcast episode titles often contain a literal `|`.
        if "/" in left and right.strip():
            return None, right.strip()
    return None, inner


def resolve_repo_link(
    dest: str,
    *,
    repo_root: Path,
    source_file: Path,
    source_routes: dict[Path, tuple[str, Path]],
    unpublished_stubs: set[Path] = frozenset(),
) -> RepoLinkResolution:
    """Resolve a relative repository ``.md`` or ``LICENSE`` link safely."""
    if dest.lower().startswith(
        ("http://", "https://", "mailto:", "data:", "blob:", "#", "/")
    ):
        return RepoLinkResolution("ignore")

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
        return RepoLinkResolution("ignore")

    raw_candidate = source_file.parent / decoded_path
    norm_root = Path(os.path.normpath(repo_root))
    norm_candidate = Path(os.path.normpath(raw_candidate))
    cur_step = source_file.parent
    for part in Path(decoded_path).parts:
        cur_step = cur_step / part
        if part not in (".", "..") and cur_step.is_symlink():
            return RepoLinkResolution("unsafe")
    if not _is_safe_repo_path(norm_candidate, norm_root):
        return RepoLinkResolution("unsafe")

    resolved_root = repo_root.resolve()
    resolved = norm_candidate.resolve()
    try:
        rel_resolved = resolved.relative_to(resolved_root)
    except ValueError:
        return RepoLinkResolution("broken")
    if not resolved.is_file():
        return RepoLinkResolution("broken")

    if rel_resolved in source_routes:
        return RepoLinkResolution(
            "route",
            rel_path=rel_resolved,
            route=source_routes[rel_resolved],
            suffix=suffix,
        )

    if rel_resolved in unpublished_stubs or _is_non_public_repo_path(
        rel_resolved
    ):
        return RepoLinkResolution("invalid", rel_path=rel_resolved)

    return RepoLinkResolution("github", rel_path=rel_resolved, suffix=suffix)


def _is_escaped(text: str, idx: int) -> bool:
    """Return True if text[idx] is preceded by an odd number of backslashes."""
    backslashes = 0
    pos = idx - 1
    while pos >= 0 and text[pos] == "\\":
        backslashes += 1
        pos -= 1
    return backslashes % 2 == 1


def _find_unescaped_token(line: str, start: int, token: str) -> int:
    """Return index of the next unescaped occurrence of token, or -1."""
    pos = start
    while True:
        idx = line.find(token, pos)
        if idx == -1 or not _is_escaped(line, idx):
            return idx
        pos = idx + 1


def transform_inline_prose(
    line: str,
    prose_fn: Callable[[str], str] | None = None,
    *,
    math_mode: str = "keep",
) -> str:
    """Apply ``prose_fn`` outside inline code spans and math on one prose line.

    Protects multi-backtick inline code spans verbatim, skips Markdown link
    destinations ``](dest "title")`` during math scanning so ``$`` inside URLs
    is never mistaken for math, and handles ``\\(...\\)``, single-line
    ``$$...$$``, and Pandoc-style ``$...$`` spans according to ``math_mode``:

    - ``"keep"``: keep all math spans verbatim (LLM pure-Markdown export).
    - ``"katex"``: rewrite disambiguated ``$...$`` to ``\\(...\\)`` (Hugo/KaTeX).
    - ``"strip"``: remove inline math passthrough spans (Goldmark heading slugs).
    """
    if math_mode not in ("keep", "katex", "strip"):
        raise ValueError(
            f"math_mode must be 'keep', 'katex', or 'strip', got {math_mode!r}"
        )
    apply_prose = prose_fn if prose_fn is not None else (lambda s: s)
    if "`" not in line and "$" not in line and r"\(" not in line:
        return apply_prose(line)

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

        # 1. Multi-backtick inline code spans (always kept verbatim).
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
                _stash("" if math_mode == "strip" else line[pos:math_end])
                pos = prose_start = math_end
                continue
            pos += 2
            continue

        # 3. Single-line $$...$$ display math or Pandoc-style inline $...$.
        if ch == "$" and not _is_escaped(line, pos):
            if line.startswith("$$", pos):
                close_idx = _find_unescaped_token(line, pos + 2, "$$")
                if close_idx != -1:
                    if prose_start < pos:
                        masked.append(line[prose_start:pos])
                    math_end = close_idx + 2
                    _stash("" if math_mode == "strip" else line[pos:math_end])
                    pos = prose_start = math_end
                    continue
                pos += 2
                continue

            if pos + 1 >= length or line[pos + 1].isspace():
                pos += 1
                continue

            close_idx = _find_unescaped_token(line, pos + 1, "$")
            if close_idx == -1:
                pos += 1
                continue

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
            if math_mode == "strip":
                _stash("")
            elif math_mode == "katex":
                _stash(r"\(" + line[pos + 1 : close_idx] + r"\)")
            else:
                _stash(line[pos : close_idx + 1])
            pos = prose_start = close_idx + 1
            continue

        pos += 1

    if not protected:
        return apply_prose(line)

    if prose_start < length:
        masked.append(line[prose_start:])

    transformed = apply_prose("".join(masked))
    token_re = (
        _DEFAULT_SPAN_TOKEN_RE
        if sentinel == "\x00"
        else re.compile(rf"{re.escape(sentinel)}:(\d+):{re.escape(sentinel)}")
    )
    return token_re.sub(lambda m: protected[int(m.group(1))], transformed)


def _clean_heading_prose_segment(segment: str) -> str:
    """Unwrap Markdown links/images and strip HTML/escapes outside code."""
    cleaned = segment
    while (
        "[" in cleaned
        and (nxt := MD_LINK_RE.sub(r"\g<text>", cleaned)) != cleaned
    ):
        cleaned = nxt
    cleaned = INLINE_HTML_TAG_RE.sub("", cleaned)
    return BACKSLASH_ESCAPE_RE.sub(r"\1", cleaned)


def github_heading_slug(text: str) -> str:
    """Compute a GitHub / Hugo Goldmark (``autoHeadingIDType = "github"``) slug.

    Delegates inline code-span protection and math stripping to
    ``transform_inline_prose(..., math_mode="strip")`` so literal code tokens
    such as ``<head>`` stay intact while prose HTML tags and inline math
    passthrough spans are stripped.
    """
    cleaned = transform_inline_prose(
        text.strip(), _clean_heading_prose_segment, math_mode="strip"
    )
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


def parse_block_prefix(raw: str) -> tuple[str, str, int, int, str]:
    """Parse CommonMark blockquote, list-marker, and indent prefixes.

    Returns ``(open_pfx, cont_pfx, bq_depth, indent_cols, rest)`` where list
    markers require mandatory trailing whitespace and ``cont_pfx`` replaces any
    list marker with spaces of equal width.
    """
    m = _BLOCK_OPEN_PREFIX_RE.match(raw)
    assert m is not None
    bq = m.group("bq") or ""
    lst = m.group("list") or ""
    ind = m.group("ind") or ""
    open_pfx = bq + lst + ind
    cont_pfx = bq + (" " * len(lst)) + ind
    bq_depth = bq.count(">")
    indent_cols = len((lst + ind).expandtabs(4))
    return open_pfx, cont_pfx, bq_depth, indent_cols, raw[m.end() :]


def strip_container_prefix(raw: str, bq_depth: int, indent_cols: int) -> str:
    """Strip up to ``bq_depth`` blockquote markers and ``indent_cols`` cols."""
    s = raw
    for _ in range(bq_depth):
        m = _BQ_STEP_RE.match(s)
        if not m:
            break
        s = s[m.end() :]
    cols = 0
    idx = 0
    while idx < len(s) and cols < indent_cols:
        ch = s[idx]
        if ch == " ":
            cols += 1
            idx += 1
        elif ch == "\t":
            step = 4 - (cols % 4)
            if cols + step > indent_cols:
                return " " * (cols + step - indent_cols) + s[idx + 1 :]
            cols += step
            idx += 1
        else:
            break
    return s[idx:]


def is_closing_fence(after: str, fence_char: str, fence_len: int) -> bool:
    """Return True if ``after`` is a CommonMark closing fence line."""
    stripped = after.rstrip(" \t")
    lead_spaces = len(stripped) - len(stripped.lstrip(" "))
    if lead_spaces > 3:
        return False
    core = stripped[lead_spaces:]
    return (
        core.startswith(fence_char * fence_len)
        and core.strip(fence_char) == ""
    )


def iter_markdown_lines(
    lines: Iterable[str],
) -> Iterator[tuple[str, bool]]:
    """Yield (line, is_prose) skipping fenced code and multi-line $$ blocks.

    Tracks each block's CommonMark container prefix (blockquote depth and
    indentation columns) so nested fences close accurately without letting
    diff/list markers or indented code prematurely terminate blocks.
    """
    in_fence = False
    fence_char = ""
    fence_len = 0
    in_math = False
    bq_depth = 0
    indent_cols = 0

    for line in lines:
        if (
            not in_fence
            and not in_math
            and "```" not in line
            and "~~~" not in line
            and "$$" not in line
        ):
            yield line, True
            continue

        raw_line = line.rstrip("\r\n")

        if in_fence:
            after = strip_container_prefix(raw_line, bq_depth, indent_cols)
            if is_closing_fence(after, fence_char, fence_len):
                in_fence = False
            yield line, False
            continue

        if in_math:
            after = strip_container_prefix(
                raw_line, bq_depth, indent_cols
            ).rstrip(" \t")
            if after.endswith("$$") and not _is_escaped(after, len(after) - 2):
                in_math = False
            yield line, False
            continue

        _, _, o_bq, o_ind, rest = parse_block_prefix(raw_line)
        stripped = rest.rstrip(" \t")

        m_fence = FENCE_DELIM_RE.match(stripped)
        if m_fence and not (
            m_fence.group(1)[0] == "`" and "`" in m_fence.group(2)
        ):
            in_fence = True
            fence_char = m_fence.group(1)[0]
            fence_len = len(m_fence.group(1))
            bq_depth, indent_cols = o_bq, o_ind
            yield line, False
            continue

        if stripped.startswith("$$") and "$$" not in stripped[2:]:
            in_math = True
            bq_depth, indent_cols = o_bq, o_ind
            yield line, False
            continue

        yield line, True


def clean_plain_text(text: str) -> str:
    """Strip lightweight inline Markdown syntax into clean single-line text."""
    cleaned = MD_LINK_RE.sub(
        lambda m: "" if m.group("bang") == "!" else m.group("text"),
        text,
    )
    cleaned = WIKILINK_RE.sub(
        lambda m: (
            parse_wikilink_target(s)[1]
            if (s := m.group("wikilink").strip())
            else ""
        ),
        cleaned,
    )
    cleaned = BACKSLASH_ESCAPE_RE.sub(r"\1", cleaned)
    cleaned = cleaned.replace("`", "")
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"__([^_]+)__", r"\1", cleaned)
    cleaned = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def escape_markdown_link_label(text: str) -> str:
    """Escape square brackets so titles stay valid inside Markdown link text."""
    return text.replace("[", r"\[").replace("]", r"\]")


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
    """Remove the uniform line-3 repository language switcher near the top."""
    out = list(lines)
    limit = min(len(out), 10)
    for idx in range(limit):
        if out[idx].strip() in LANG_SWITCHER_LINES:
            del out[idx]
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
    """Strip duplicate top-of-note inline TOC blocks (headed or bare anchor lists)."""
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


def count_word_units(text: str) -> int:
    """Count conservative Unicode word-units (CJK/Kana/Hangul chars + words).

    Acts as a conservative estimate for ICU-based word counters so sharded
    Markdown files stay safely beneath platform per-source word caps.
    """
    return len(WORD_UNIT_RE.findall(text))


def trim_blank_edges(lines: Sequence[str]) -> list[str]:
    """Return a list copy of lines with leading and trailing blanks removed."""
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return list(lines[start:end])


def truncate_text(text: str, max_len: int) -> str:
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
    lines: Sequence[str],
    *,
    is_weekly: bool,
    outline: Sequence[tuple[str, str] | WeeklyArticle | str],
    lang: str,
    max_len: int = 180,
    fallback_to_outline: bool = True,
) -> str:
    """Derive a clean single-line summary for HTML meta tags, feeds, and llms.txt."""
    titles = [
        item.title
        if isinstance(item, WeeklyArticle)
        else (item[0] if isinstance(item, tuple) else item)
        for item in outline
    ]
    if is_weekly and titles:
        sep = "、" if lang == "zh-cn" else ", "
        suffix = " 等技术阅读汇总" if lang == "zh-cn" else ", and more."
        picked: list[str] = []
        budget = max_len - len(suffix)
        for text in titles:
            candidate = sep.join([*picked, text])
            if picked and len(candidate) > budget:
                break
            picked.append(text)
            if len(candidate) >= budget:
                break
        summary = sep.join(picked)
        if len(titles) > len(picked):
            summary = truncate_text(summary, max(1, budget)) + suffix
        return truncate_text(summary, max_len)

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
        plain = clean_plain_text(" ".join(paragraph_parts))
        if plain:
            return truncate_text(plain, max_len)

    if fallback_to_outline and titles:
        sep = "、" if lang == "zh-cn" else ", "
        return truncate_text(sep.join(titles[:5]), max_len)
    return ""


def _parse_heading_attrs(raw_title: str) -> tuple[str, str | None]:
    """Strip trailing Goldmark ``{...}`` attrs and ATX closing ``#+``."""
    title = raw_title
    explicit_id: str | None = None
    if title.endswith("}") and (m_attr := _HEADING_ATTR_RE.search(title)):
        brace_idx = title.find("{", m_attr.start())
        if not _is_escaped(title, brace_idx):
            for tok in _HEADING_ATTR_TOK_RE.finditer(m_attr.group("attrs")):
                s = tok.group(0)
                if s.startswith("#"):
                    explicit_id = s[1:]
            title = title[: m_attr.start()].rstrip(" \t")
    if title.endswith("#") and (m_close := _CLOSING_HASHES_RE.search(title)):
        title = title[: m_close.start()].rstrip(" \t")
    return title, explicit_id


def iter_markdown_headings(
    lines: Iterable[str],
) -> Iterator[tuple[int, int, str, str]]:
    """Yield ``(line_idx, level, raw_title, anchor)`` for prose Markdown headings.

    Deduplicates Goldmark GitHub heading IDs across the whole document so
    duplicate suffixes (``-1``, ``-2``) match Hugo Goldmark verbatim, while
    honoring explicit ``{#id}`` heading attributes without deduplicating them.
    Headings whose slug is empty still yield with ``anchor == ""`` so callers
    can treat them as section boundaries.
    """
    used_slugs: set[str] = set()
    for line_idx, (line, is_prose) in enumerate(iter_markdown_lines(lines)):
        if not is_prose:
            continue
        m_heading = HEADING_RE.match(line)
        if not m_heading:
            continue
        level = len(m_heading.group(1))
        raw_title, explicit_id = _parse_heading_attrs(
            m_heading.group(2).strip()
        )
        if explicit_id is not None:
            if explicit_id:
                used_slugs.add(explicit_id)
            yield line_idx, level, raw_title, explicit_id
            continue
        base_slug = github_heading_slug(raw_title)
        if not base_slug:
            yield line_idx, level, raw_title, ""
            continue
        final_slug = base_slug
        suffix = 1
        while final_slug in used_slugs:
            final_slug = f"{base_slug}-{suffix}"
            suffix += 1
        used_slugs.add(final_slug)
        yield line_idx, level, raw_title, final_slug


def extract_weekly_structure(
    markdown_text: str,
    *,
    entry: NoteEntry | None = None,
    include_unheaded: bool = False,
    headings: Sequence[tuple[int, int, str, str]] | None = None,
) -> list[WeeklyArticle]:
    """Extract weekly H4 articles and standalone leaf H3 articles.

    Populates half-open ``[start_line, end_line)`` indices into
    ``markdown_text.splitlines()`` for each extracted article, ending at the
    next prose heading of equal or higher level (or end of document). An H3 is
    emitted as a standalone article iff it has zero child H4 headings and a
    non-empty prose body. When ``include_unheaded`` is true, also emits
    ``is_unheaded=True`` spans for non-empty prose directly under an H2 or a
    container H3 before its first child heading.
    """
    lines = markdown_text.splitlines()
    total_lines = len(lines)
    heading_list = (
        list(iter_markdown_headings(lines))
        if headings is None
        else list(headings)
    )
    articles: list[WeeklyArticle] = []
    cur_h2: str | None = None
    cur_h3: str | None = None

    week_slug = entry.slug if entry is not None else ""
    date_iso = (entry.date_iso or "") if entry is not None else ""
    year = (entry.year or date_iso[:4]) if entry is not None else ""
    rel_dir = entry.rel_dir if entry is not None else Path(".")

    def _has_body(start: int, end: int) -> bool:
        return any(
            (s := ln.strip()) and not THEMATIC_BREAK_RE.match(s)
            for ln in lines[start:end]
        )

    for pos, (line_idx, level, raw_title, final_slug) in enumerate(
        heading_list
    ):
        clean_title = clean_plain_text(raw_title)
        if level <= 2:
            cur_h2 = (clean_title or None) if level == 2 else None
            cur_h3 = None
            if include_unheaded and level == 2:
                nxt = next(
                    (
                        nl
                        for nl, nlvl, _, _ in heading_list[pos + 1 :]
                        if nlvl <= 4
                    ),
                    total_lines,
                )
                if _has_body(line_idx + 1, nxt):
                    articles.append(
                        WeeklyArticle(
                            week_slug=week_slug,
                            year=year,
                            date_iso=date_iso,
                            rel_dir=rel_dir,
                            h2_title=cur_h2,
                            h3_title=None,
                            title=clean_title or raw_title,
                            anchor=final_slug,
                            level=2,
                            start_line=line_idx,
                            end_line=nxt,
                            is_unheaded=True,
                        )
                    )
            continue
        if level == 3:
            cur_h3 = clean_title or None
            end_line = total_lines
            first_h4: int | None = None
            for next_line, next_level, next_raw, next_slug in heading_list[
                pos + 1 :
            ]:
                if next_level <= 3:
                    end_line = next_line
                    break
                if (
                    next_level == 4
                    and next_slug
                    and clean_plain_text(next_raw)
                ):
                    first_h4 = next_line
                    break
            if first_h4 is not None:
                if include_unheaded and _has_body(line_idx + 1, first_h4):
                    articles.append(
                        WeeklyArticle(
                            week_slug=week_slug,
                            year=year,
                            date_iso=date_iso,
                            rel_dir=rel_dir,
                            h2_title=cur_h2,
                            h3_title=cur_h3,
                            title=clean_title or raw_title,
                            anchor=final_slug,
                            level=3,
                            start_line=line_idx,
                            end_line=first_h4,
                            is_unheaded=True,
                        )
                    )
                continue
            if not final_slug or not clean_title:
                continue
            if not _has_body(line_idx + 1, end_line):
                continue
            articles.append(
                WeeklyArticle(
                    week_slug=week_slug,
                    year=year,
                    date_iso=date_iso,
                    rel_dir=rel_dir,
                    h2_title=cur_h2,
                    h3_title=cur_h3,
                    title=clean_title,
                    anchor=final_slug,
                    level=3,
                    start_line=line_idx,
                    end_line=end_line,
                )
            )
        elif level == 4:
            if not final_slug or not clean_title:
                continue
            end_line = total_lines
            for next_line, next_level, _, _ in heading_list[pos + 1 :]:
                if next_level <= 4:
                    end_line = next_line
                    break
            articles.append(
                WeeklyArticle(
                    week_slug=week_slug,
                    year=year,
                    date_iso=date_iso,
                    rel_dir=rel_dir,
                    h2_title=cur_h2,
                    h3_title=cur_h3,
                    title=clean_title,
                    anchor=final_slug,
                    level=4,
                    start_line=line_idx,
                    end_line=end_line,
                )
            )
    return articles


def _normalize_topic_key(label: str) -> str:
    """Fold case, spaces, hyphens, and underscores for spelling-variant merging."""
    return re.sub(r"[\s\-_]+", " ", label.strip()).casefold()


def classify_weekly_topic(article: WeeklyArticle) -> tuple[str, str]:
    """Return ``(merge_key, canonical_label)`` for a weekly article."""
    if article.h2_title in SPECIAL_H2_RUBRICS:
        return (
            _normalize_topic_key(SPECIAL_TOPICS_LABEL),
            SPECIAL_TOPICS_LABEL,
        )

    src = article.h3_title or article.h2_title
    cands = (
        (article.title, src)
        if article.level == 4
        and article.h3_title
        and _normalize_topic_key(article.h3_title) == "学术研究"
        and _normalize_topic_key(article.title) != "其他"
        else ((src,) if src else ())
    )
    key = ""
    raw_label = ""
    for cand in cands:
        raw_label = re.sub(r"\s+", " ", cand.strip())
        key = _normalize_topic_key(raw_label)
        if key in _TOPIC_ALIAS_LOOKUP:
            canonical = _TOPIC_ALIAS_LOOKUP[key]
            return _normalize_topic_key(canonical), canonical
        if key in _TOPIC_CANONICAL_LOOKUP:
            canonical, _ = _TOPIC_CANONICAL_LOOKUP[key]
            return key, canonical
    if not article.h3_title or article.h2_title is None or article.level <= 3:
        return (
            _normalize_topic_key(SPECIAL_TOPICS_LABEL),
            SPECIAL_TOPICS_LABEL,
        )
    return key, raw_label


def build_topic_buckets(
    articles: Iterable[WeeklyArticle],
) -> list[TopicBucket]:
    """Aggregate weekly articles into deterministic, collision-free topic buckets."""
    grouped: dict[str, list[WeeklyArticle]] = {}
    label_votes: dict[str, Counter[str]] = {}

    for article in articles:
        key, label = classify_weekly_topic(article)
        grouped.setdefault(key, []).append(article)
        label_votes.setdefault(key, Counter())[label] += 1

    used_slugs: set[str] = set()
    assigned: list[tuple[str, str, list[WeeklyArticle]]] = []

    # First assign all known canonical topics so their slugs are reserved.
    known_keys: list[str] = []
    unknown_keys: list[str] = []
    for key in sorted(grouped.keys()):
        if key in _TOPIC_CANONICAL_LOOKUP:
            known_keys.append(key)
        else:
            unknown_keys.append(key)

    for key in known_keys:
        canonical_label, slug = _TOPIC_CANONICAL_LOOKUP[key]
        used_slugs.add(slug)
        assigned.append((slug, canonical_label, grouped[key]))

    # Assign deterministic collision-free slugs for any new future H3 topic.
    for key in unknown_keys:
        votes = label_votes[key]
        chosen_label = min(
            votes.items(), key=lambda pair: (-pair[1], pair[0])
        )[0]
        base_slug = github_heading_slug(chosen_label) or "topic"
        slug = base_slug
        suffix = 2
        while slug in used_slugs:
            slug = f"{base_slug}-{suffix}"
            suffix += 1
        used_slugs.add(slug)
        assigned.append((slug, chosen_label, grouped[key]))

    buckets: list[TopicBucket] = []
    for slug, label, items in assigned:
        # Preserve newest-week-first order, keeping source document order within a week.
        indexed = list(enumerate(items))
        indexed.sort(
            key=lambda pair: (
                pair[1].date_iso,
                pair[1].week_slug,
                -pair[0],
            ),
            reverse=True,
        )
        buckets.append(
            TopicBucket(
                slug=slug,
                label=label,
                articles=tuple(item for _, item in indexed),
            )
        )

    buckets.sort(key=lambda b: (-len(b.articles), b.slug))
    return buckets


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


def _accepts_swap_dir(
    path: Path, validate_dst: Callable[[Path], None] | None
) -> bool:
    """Return True when ``path`` is an owned swap backup candidate."""
    if validate_dst is None:
        return True
    try:
        if not any(path.iterdir()):
            return False
        validate_dst(path)
    except (OSError, ValueError):
        return False
    return True


def recover_interrupted_swap(
    target_dir: Path,
    *,
    validate_dst: Callable[[Path], None] | None = None,
) -> None:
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
            and _accepts_swap_dir(p, validate_dst)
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
    seq = os.getpid()
    while (
        old_dir := target_dir.parent / f".{base}.old.{seq}"
    ).exists() or old_dir.is_symlink():
        seq += 1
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


def _path_inode(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (st.st_dev, st.st_ino)


def validate_repo_output_dir(
    path: Path,
    repo_root: Path,
    label: str,
    *,
    protected_site_subdirs: frozenset[str] = frozenset(),
) -> Path:
    """Validate an output directory using filesystem identity (inode) checks."""
    t = _resolve_non_symlink_path(path, label)
    rroot = repo_root.resolve()
    cur, tail = t, []
    while not cur.exists():
        if cur.is_symlink():
            raise ValueError(f"{label} must not traverse a symlink: {path}")
        if cur == cur.parent:
            break
        tail.append(cur.name)
        cur = cur.parent
    if cur.is_symlink():
        raise ValueError(f"{label} must not traverse a symlink: {path}")
    if not cur.is_dir():
        raise ValueError(f"{label} is not a directory: {t}")

    rroot_ino = _path_inode(rroot)
    cur_ino = _path_inode(cur)
    if not tail and cur_ino in {
        _path_inode(p) for p in (rroot, *rroot.parents)
    }:
        raise ValueError(f"{label} overlaps repo_root or ancestor: {t}")

    chain = [cur, *cur.parents]
    idx = next(
        (i for i, p in enumerate(chain) if _path_inode(p) == rroot_ino), None
    )
    if idx is not None:
        rel_parts = tuple(p.name for p in reversed(chain[:idx])) + tuple(
            reversed(tail)
        )
        top = rel_parts[0]
        site_dir = rroot / "site"
        is_site = (
            idx >= 1
            and site_dir.is_dir()
            and _path_inode(chain[idx - 1]) == _path_inode(site_dir)
        ) or (idx == 0 and top == "site")
        prot_cf = {d.casefold() for d in protected_site_subdirs}
        prot_inos = {
            _path_inode(site_dir / d)
            for d in protected_site_subdirs
            if (site_dir / d).exists()
        }
        site_ok = (
            is_site
            and len(rel_parts) >= 2
            and rel_parts[1].casefold() not in prot_cf
            and not (idx >= 2 and _path_inode(chain[idx - 2]) in prot_inos)
        )
        allowed_top = {d for d in NON_PUBLIC_TOP_DIRS if not d.startswith(".")}
        allowed_top_inos = {
            _path_inode(rroot / d) for d in allowed_top if (rroot / d).is_dir()
        }
        top_ok = not top.startswith(".") and (
            (idx >= 1 and _path_inode(chain[idx - 1]) in allowed_top_inos)
            or (idx == 0 and top in allowed_top)
        )
        if not (site_ok or top_ok):
            raise ValueError(f"{label} targets protected repo path: {t}")
    return t


def locked_swap_directory(
    src_dir: Path,
    dst_dir: Path,
    *,
    validate_dst: Callable[[Path], None] | None = None,
) -> None:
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
        if validate_dst is not None and dst.exists():
            validate_dst(dst)
        recover_interrupted_swap(dst, validate_dst=validate_dst)
        if validate_dst is not None:
            validate_dst(dst)
        swap_directory_with_rollback(src, dst)
