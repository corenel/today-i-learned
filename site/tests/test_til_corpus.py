"""Unit tests for site/til_corpus.py shared corpus and swap primitives."""

from __future__ import annotations

import itertools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SITE_DIR = Path(__file__).resolve().parent.parent
if str(SITE_DIR) not in sys.path:
    sys.path.insert(0, str(SITE_DIR))

import til_corpus as tc


class TestGithubHeadingSlug(unittest.TestCase):
    def test_strips_inline_html_tags_in_prose(self) -> None:
        raw = "MemO 与 MemO<sup>G</sup>：超越上下文窗口，构建高效实用的 AI 长期记忆系统"
        self.assertEqual(
            tc.github_heading_slug(raw),
            "memo-与-memog超越上下文窗口构建高效实用的-ai-长期记忆系统",
        )

    def test_strips_inline_math_passthrough_in_prose(self) -> None:
        raw = r"PanDWM：基于 $360^\circ$ 全景带与标定射线的四步因果 4D 驾驶世界模型"
        self.assertEqual(
            tc.github_heading_slug(raw),
            "pandwm基于--全景带与标定射线的四步因果-4d-驾驶世界模型",
        )
        raw_paren = r"PanDWM：基于 \(360^\circ\) 全景带"
        self.assertEqual(
            tc.github_heading_slug(raw_paren),
            "pandwm基于--全景带",
        )

    def test_preserves_html_and_math_inside_inline_code_spans(self) -> None:
        raw = (
            "现代网页的 `<head>` 为什么越来越长：一份个人 HTML 模板的逐行解释"
        )
        self.assertEqual(
            tc.github_heading_slug(raw),
            "现代网页的-head-为什么越来越长一份个人-html-模板的逐行解释",
        )
        multi = "Compare ``$x$`` and ``<span>`` literals"
        self.assertEqual(
            tc.github_heading_slug(multi),
            "compare-x-and-span-literals",
        )

    def test_preserves_currency_and_unescapes_backslashes(self) -> None:
        self.assertEqual(
            tc.github_heading_slug(r"Cost $5 vs $10 in let\_ros"),
            "cost-5-vs-10-in-let_ros",
        )


class TestWeeklyStructureAndTopics(unittest.TestCase):
    def _make_entry(
        self, slug: str, date_iso: str, year: str = "2026"
    ) -> tc.NoteEntry:
        return tc.NoteEntry(
            category="weekly",
            rel_dir=Path("weekly") / year / slug,
            slug=slug,
            year=year,
            zh_source=None,
            en_source=None,
            en_is_stub=False,
            date_iso=date_iso,
            weight=-int(date_iso.replace("-", "")),
        )

    def test_extract_weekly_structure_tracks_hierarchy_and_dedup_slugs(
        self,
    ) -> None:
        entry = self._make_entry("2026W49", "2026-11-30")
        md = (
            "# 2026 年第 49 周技术阅读汇总\n\n"
            "## 学术研究\n\n"
            "### 机器人\n\n"
            "#### 模型架构演进\n\n"
            "```markdown\n"
            "#### Fenced Heading Ignored\n"
            "```\n\n"
            "#### 模型架构演进\n\n"
            "## 专题\n\n"
            "### Kimi K2\n\n"
            "#### Kimi K2 发布解读\n"
        )
        items = tc.extract_weekly_structure(md, entry=entry)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0].h2_title, "学术研究")
        self.assertEqual(items[0].h3_title, "机器人")
        self.assertEqual(items[0].anchor, "模型架构演进")
        self.assertEqual(items[1].anchor, "模型架构演进-1")
        self.assertEqual(items[2].h2_title, "专题")
        self.assertEqual(items[2].h3_title, "Kimi K2")
        lines = md.splitlines()
        self.assertEqual(lines[items[0].start_line], "#### 模型架构演进")
        self.assertEqual(items[0].end_line, items[1].start_line)
        self.assertIn(
            "#### Fenced Heading Ignored",
            lines[items[0].start_line : items[0].end_line],
        )
        self.assertEqual(lines[items[1].start_line], "#### 模型架构演进")
        self.assertEqual(lines[items[1].end_line], "## 专题")
        self.assertEqual(lines[items[2].start_line], "#### Kimi K2 发布解读")
        self.assertEqual(items[2].end_line, len(lines))

    def test_extract_weekly_structure_preserves_h5_and_h3_fallback_spans(
        self,
    ) -> None:
        entry = self._make_entry("2026W10", "2026-03-02")
        md = (
            "# 2026W10\n\n"
            "## 学术研究\n\n"
            "### 机器人\n\n"
            "#### 论文一\n\n"
            "摘要。\n\n"
            "##### 实验细节\n\n"
            "表格。\n\n"
            "### 语言模型\n\n"
            "#### 论文二\n\n"
            "结论。\n"
        )
        lines = md.splitlines()
        items = tc.extract_weekly_structure(md, entry=entry)
        self.assertEqual(len(items), 2)
        slice0 = lines[items[0].start_line : items[0].end_line]
        self.assertIn("##### 实验细节", slice0)
        self.assertNotIn("### 语言模型", slice0)
        self.assertEqual(lines[items[0].end_line], "### 语言模型")
        self.assertEqual(items[1].end_line, len(lines))

        # H3 fallback span ends at next H3 or EOF.
        h3_md = (
            "# 2025W10\n\n"
            "## 专题\n\n"
            "### Custom Topic A\n\n"
            "Body A.\n\n"
            "### Custom Topic B\n\n"
            "Body B.\n"
        )
        h3_lines = h3_md.splitlines()
        h3_items = tc.extract_weekly_structure(h3_md)
        self.assertEqual(len(h3_items), 2)
        self.assertEqual(
            h3_lines[h3_items[0].start_line : h3_items[0].end_line],
            ["### Custom Topic A", "", "Body A.", ""],
        )
        self.assertEqual(h3_items[1].end_line, len(h3_lines))

    def test_extract_weekly_structure_falls_back_to_non_rubric_h3(
        self,
    ) -> None:
        entry = self._make_entry("2025W10", "2025-03-03", year="2025")
        md = (
            "# 2025W10\n\n"
            "## 专题\n\n"
            "### 机器人\n\n"
            "### Custom Deep Dive Topic\n\n"
            "Body.\n"
        )
        items = tc.extract_weekly_structure(md, entry=entry)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].level, 3)
        self.assertEqual(items[0].title, "Custom Deep Dive Topic")
        self.assertEqual(items[0].anchor, "custom-deep-dive-topic")

    def test_extract_weekly_structure_mixed_depth_h3_and_h4(self) -> None:
        entry = self._make_entry("2025W10", "2025-03-03", year="2025")
        md = (
            "# 2025W10\n\n"
            "## 专题\n\n"
            "### Mac Studio\n\n"
            "Standalone special topic prose.\n\n"
            "## 有趣的事与物\n\n"
            "### 生成式人工智能\n\n"
            "Rubric-titled standalone prose.\n\n"
            "### 图书\n\n"
            "### 播客与视频\n\n"
            "Container intro line.\n\n"
            "#### Episode One\n\n"
            "Episode details.\n\n"
            "### One-Off Custom Standalone\n\n"
            "Custom standalone body.\n\n"
            "### Future Container Topic\n\n"
            "#### Child Note\n\n"
            "Child body.\n"
        )
        items = tc.extract_weekly_structure(md, entry=entry)
        self.assertEqual(
            [(a.level, a.h2_title, a.h3_title, a.title) for a in items],
            [
                (3, "专题", "Mac Studio", "Mac Studio"),
                (3, "有趣的事与物", "生成式人工智能", "生成式人工智能"),
                (4, "有趣的事与物", "播客与视频", "Episode One"),
                (
                    3,
                    "有趣的事与物",
                    "One-Off Custom Standalone",
                    "One-Off Custom Standalone",
                ),
                (4, "有趣的事与物", "Future Container Topic", "Child Note"),
            ],
        )
        # Verify disjoint ascending spans.
        for prev, cur in itertools.pairwise(items):
            self.assertLessEqual(prev.end_line, cur.start_line)

        # Standalone rubric H3 -> canonical bucket; unknown standalone H3 ->
        # special-topics; future container H3 with child H4 -> own bucket.
        self.assertEqual(
            tc.classify_weekly_topic(items[0])[1], tc.SPECIAL_TOPICS_LABEL
        )
        self.assertEqual(
            tc.classify_weekly_topic(items[1])[1], "生成式人工智能"
        )
        self.assertEqual(
            tc.classify_weekly_topic(items[3])[1], tc.SPECIAL_TOPICS_LABEL
        )
        self.assertEqual(
            tc.classify_weekly_topic(items[4])[1], "Future Container Topic"
        )

    def test_extract_weekly_structure_include_unheaded_spans(self) -> None:
        entry = self._make_entry("2025W21", "2025-05-19", year="2025")
        md = (
            "# 2025W21\n\n"
            "by @corenel\n\n"
            "Weekly intro boilerplate.\n\n"
            "## 综述\n\n"
            "Weekly synthesis essay.\n\n"
            "## 推荐\n\n"
            "- Podcast episode 1\n\n"
            "## 仅分隔线\n\n"
            "---\n\n"
            "## 有趣的事与物\n\n"
            "### 播客与视频\n\n"
            "Container intro before first H4.\n\n"
            "#### Episode One\n\n"
            "Episode details.\n\n"
            "## 摘录\n\n"
            "No docs, no bugs.\n"
        )
        default_items = tc.extract_weekly_structure(md, entry=entry)
        self.assertEqual([a.title for a in default_items], ["Episode One"])
        self.assertFalse(default_items[0].is_unheaded)

        all_items = tc.extract_weekly_structure(
            md, entry=entry, include_unheaded=True
        )
        self.assertEqual(
            [(a.level, a.title, a.is_unheaded) for a in all_items],
            [
                (2, "综述", True),
                (2, "推荐", True),
                (3, "播客与视频", True),
                (4, "Episode One", False),
                (2, "摘录", True),
            ],
        )
        for prev, cur in itertools.pairwise(all_items):
            self.assertLessEqual(prev.end_line, cur.start_line)

        buckets = {
            b.slug: [a.title for a in b.articles]
            for b in tc.build_topic_buckets(all_items)
        }
        self.assertEqual(buckets["excerpts"], ["摘录"])
        self.assertEqual(buckets["special-topics"], ["综述", "推荐"])
        self.assertEqual(
            buckets["podcasts-videos"], ["播客与视频", "Episode One"]
        )

    def test_extract_weekly_structure_skips_separator_only_h3(self) -> None:
        entry = self._make_entry("2026W01", "2025-12-29")
        md = (
            "# 2026W01\n\n"
            "## 技术\n\n"
            "### Rubric\n\n"
            "---\n\n"
            "### Standalone\n\n"
            "Actual body.\n"
        )
        items = tc.extract_weekly_structure(md, entry=entry)
        self.assertEqual([a.title for a in items], ["Standalone"])
        items_all = tc.extract_weekly_structure(
            md, entry=entry, include_unheaded=True
        )
        self.assertEqual([a.title for a in items_all], ["Standalone"])

    def test_discover_notes_rejects_unsafe_slugs_and_reserved_categories(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            for rel in (
                "machine-learning/20260101-CamelCase",
                "generative-ai/20250127-gemini-2.0-flash",
                "machine-learning/20260101-Two Words",
                "topics/20260101-reserved-topic",
                "en/20260101-reserved-en",
                "bad category/20260101-space-cat",
            ):
                d = root / rel
                d.mkdir(parents=True)
                (d / "README.zh-CN.md").write_text(
                    "# Title\n\nBody.\n", encoding="utf-8"
                )
            errors: list[str] = []
            notes = tc.discover_notes(root, errors=errors)
            self.assertEqual(
                sorted(n.rel_dir.as_posix() for n in notes),
                [
                    "generative-ai/20250127-gemini-2.0-flash",
                    "machine-learning/20260101-CamelCase",
                ],
            )
            self.assertEqual(len(errors), 4)
            joined = "\n".join(errors)
            self.assertIn("20260101-Two Words", joined)
            self.assertIn("topics", joined)
            self.assertIn("en", joined)
            self.assertIn("bad category", joined)

    def test_build_topic_buckets_merges_aliases_specials_and_collisions(
        self,
    ) -> None:
        articles = [
            tc.WeeklyArticle(
                week_slug="2026W01",
                year="2026",
                date_iso="2025-12-29",
                rel_dir=Path("weekly/2026/2026W01"),
                h2_title="学术研究",
                h3_title="机器人",
                title="Older Robotics Note",
                anchor="older-robotics-note",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W49",
                year="2026",
                date_iso="2026-11-30",
                rel_dir=Path("weekly/2026/2026W49"),
                h2_title="学术研究",
                h3_title="机器人",
                title="Newer Robotics Note",
                anchor="newer-robotics-note",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W10",
                year="2026",
                date_iso="2026-03-02",
                rel_dir=Path("weekly/2026/2026W10"),
                h2_title="有趣的事与物",
                h3_title="知识管理",
                title="Alias Merged Note",
                anchor="alias-merged-note",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W11",
                year="2026",
                date_iso="2026-03-09",
                rel_dir=Path("weekly/2026/2026W11"),
                h2_title="有趣的事与物",
                h3_title="写作与知识管理",
                title="Canonical KM Note",
                anchor="canonical-km-note",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W12",
                year="2026",
                date_iso="2026-03-16",
                rel_dir=Path("weekly/2026/2026W12"),
                h2_title="专题",
                h3_title="Kimi K2",
                title="Special Event One",
                anchor="special-event-one",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W13",
                year="2026",
                date_iso="2026-03-23",
                rel_dir=Path("weekly/2026/2026W13"),
                h2_title="续闻",
                h3_title="Kimi-K2",
                title="Special Followup",
                anchor="special-followup",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W09",
                year="2026",
                date_iso="2026-02-23",
                rel_dir=Path("weekly/2026/2026W09"),
                h2_title=None,
                h3_title="Nano Banana 2",
                title="Orphan Special Event",
                anchor="orphan-special-event",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W14",
                year="2026",
                date_iso="2026-03-30",
                rel_dir=Path("weekly/2026/2026W14"),
                h2_title="有趣的事与物",
                h3_title="Vibe Coding",
                title="Future Variant A",
                anchor="future-variant-a",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W15",
                year="2026",
                date_iso="2026-04-06",
                rel_dir=Path("weekly/2026/2026W15"),
                h2_title="有趣的事与物",
                h3_title="Vibe coding",
                title="Future Variant B",
                anchor="future-variant-b",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W16",
                year="2026",
                date_iso="2026-04-13",
                rel_dir=Path("weekly/2026/2026W16"),
                h2_title="有趣的事与物",
                h3_title="C++",
                title="Cpp Topic",
                anchor="cpp-topic",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W17",
                year="2026",
                date_iso="2026-04-20",
                rel_dir=Path("weekly/2026/2026W17"),
                h2_title="有趣的事与物",
                h3_title="C#",
                title="Csharp Topic",
                anchor="csharp-topic",
                level=4,
            ),
        ]

        buckets = tc.build_topic_buckets(articles)
        by_slug = {b.slug: b for b in buckets}

        # Every slug is unique and every article is accounted for.
        self.assertEqual(len(by_slug), len(buckets))
        self.assertEqual(sum(len(b.articles) for b in buckets), len(articles))

        # Robotics sorted newest-week-first.
        self.assertEqual(
            [a.week_slug for a in by_slug["robotics"].articles],
            ["2026W49", "2026W01"],
        )
        # Alias merged cleanly.
        self.assertEqual(
            len(by_slug["knowledge-management"].articles),
            2,
        )
        # 专题, 续闻, and orphan pre-H2 event H3s route to special-topics.
        self.assertEqual(
            len(by_slug[tc.SPECIAL_TOPICS_SLUG].articles),
            3,
        )
        # Case variants merged into single vibe-coding bucket.
        self.assertEqual(len(by_slug["vibe-coding"].articles), 2)
        # Distinct punctuation labels C++ and C# get collision-free slugs.
        self.assertIn("c", by_slug)
        self.assertIn("c-2", by_slug)


class TestWordCountAndHelpers(unittest.TestCase):
    def test_count_word_units_cjk_and_ascii(self) -> None:
        self.assertEqual(tc.count_word_units(""), 0)
        self.assertEqual(tc.count_word_units("你好世界"), 4)
        self.assertEqual(tc.count_word_units("Qwen3.5-35B-A3B 模型发布"), 5)
        self.assertEqual(tc.count_word_units("--- !!! ..."), 0)
        self.assertEqual(tc.count_word_units("a/b/c"), 3)
        self.assertEqual(tc.count_word_units("foo_bar"), 2)
        self.assertEqual(tc.count_word_units("불편한 진실"), 5)
        self.assertEqual(tc.count_word_units("значит уточнение"), 2)
        self.assertEqual(tc.count_word_units("するフレーム"), 6)
        self.assertEqual(tc.count_word_units("Würstchen Zürich Fréchet"), 3)
        sample = (
            "Qwen3.5-35B-A3B a/b/c するフレーム 불편한 진실 значит Würstchen"
        )
        tokens = tc.TOKEN_SPLIT_RE.findall(sample)
        self.assertEqual("".join(tokens), sample)
        self.assertEqual(
            sum(tc.count_word_units(t) for t in tokens),
            tc.count_word_units(sample),
        )
        self.assertTrue(all(tc.count_word_units(t) <= 1 for t in tokens))

    def test_escape_markdown_link_label(self) -> None:
        self.assertEqual(
            tc.escape_markdown_link_label("FLUX.1 Krea [dev]：模型评测"),
            r"FLUX.1 Krea \[dev\]：模型评测",
        )

    def test_locked_swap_directory_and_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            dst = root / "dst"
            src.mkdir()
            (src / "new.txt").write_text("v2", encoding="utf-8")
            dst.mkdir()
            (dst / "old.txt").write_text("v1", encoding="utf-8")

            tc.locked_swap_directory(src, dst)
            self.assertFalse(src.exists())
            self.assertEqual(
                (dst / "new.txt").read_text(encoding="utf-8"), "v2"
            )
            self.assertFalse((dst / "old.txt").exists())

            src2 = root / "src2"
            src2.mkdir()
            sym = root / "dst_sym"
            sym.symlink_to(dst)
            with self.assertRaises(ValueError):
                tc.locked_swap_directory(src2, sym)

    def test_transform_inline_prose_modes(self) -> None:
        line = (
            r"See ``$x$`` and [url](https://e.com/$a$b) "
            r"cost $5 vs $10 with $360^\circ$, \(y\), and $$z$$."
        )
        self.assertEqual(
            tc.transform_inline_prose(line, str.upper, math_mode="keep"),
            r"SEE ``$x$`` AND [URL](HTTPS://E.COM/$A$B) "
            r"COST $5 VS $10 WITH $360^\circ$, \(y\), AND $$z$$.",
        )
        self.assertEqual(
            tc.transform_inline_prose(line, math_mode="katex"),
            r"See ``$x$`` and [url](https://e.com/$a$b) "
            r"cost $5 vs $10 with \(360^\circ\), \(y\), and $$z$$.",
        )
        self.assertEqual(
            tc.transform_inline_prose(line, math_mode="strip"),
            r"See ``$x$`` and [url](https://e.com/$a$b) "
            r"cost $5 vs $10 with , , and .",
        )
        with self.assertRaises(ValueError):
            tc.transform_inline_prose(line, math_mode="bogus")

    def test_parse_wikilink_target(self) -> None:
        self.assertEqual(
            tc.parse_wikilink_target("#Core Heading"),
            ("Core Heading", "Core Heading"),
        )
        self.assertEqual(
            tc.parse_wikilink_target("#Core Heading | Alias"),
            ("Core Heading", "Alias"),
        )
        self.assertEqual(
            tc.parse_wikilink_target("notes/Ref|Custom Alias"),
            (None, "Custom Alias"),
        )
        self.assertEqual(
            tc.parse_wikilink_target("E187 |关税战难解美国制造业困境"),
            (None, "E187 |关税战难解美国制造业困境"),
        )
        self.assertEqual(
            tc.parse_wikilink_target("PlainNote"),
            (None, "PlainNote"),
        )

    def test_resolve_repo_link_outcomes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            outside = Path(tmp) / "outside.md"
            outside.write_text("# Secret\n", encoding="utf-8")
            (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
            (root / "htmlcov").mkdir(parents=True)
            (root / "htmlcov" / "priv.md").write_text(
                "priv\n", encoding="utf-8"
            )
            note_dir = root / "robotics" / "20260101-demo"
            note_dir.mkdir(parents=True)
            zh = note_dir / "README.zh-CN.md"
            zh.write_text("# Demo\n", encoding="utf-8")
            en_stub = note_dir / "README.md"
            en_stub.write_text(
                "# Demo\n\n> No translation available yet.\n",
                encoding="utf-8",
            )
            stub_only_dir = root / "robotics" / "20260102-stub"
            stub_only_dir.mkdir(parents=True)
            stub_only = stub_only_dir / "README.md"
            stub_only.write_text(
                "# Stub\n\n> No translation available yet.\n",
                encoding="utf-8",
            )
            sym = note_dir / "sym.md"
            sym.symlink_to(outside)

            notes = tc.discover_notes(root)
            routes, stubs = tc.build_source_routes(root, notes)

            r_ext = tc.resolve_repo_link(
                "https://example.com/a.md",
                repo_root=root,
                source_file=zh,
                source_routes=routes,
                unpublished_stubs=stubs,
            )
            self.assertEqual(r_ext.kind, "ignore")

            r_route = tc.resolve_repo_link(
                "README.md#sec",
                repo_root=root,
                source_file=zh,
                source_routes=routes,
                unpublished_stubs=stubs,
            )
            self.assertEqual(r_route.kind, "route")
            self.assertEqual(
                r_route.route, ("zh-cn", Path("robotics/20260101-demo"))
            )
            self.assertEqual(r_route.suffix, "#sec")

            r_gh = tc.resolve_repo_link(
                "../../LICENSE",
                repo_root=root,
                source_file=zh,
                source_routes=routes,
                unpublished_stubs=stubs,
            )
            self.assertEqual(r_gh.kind, "github")
            self.assertEqual(r_gh.rel_path, Path("LICENSE"))

            r_sym = tc.resolve_repo_link(
                "sym.md",
                repo_root=root,
                source_file=zh,
                source_routes=routes,
                unpublished_stubs=stubs,
            )
            self.assertEqual(r_sym.kind, "unsafe")

            r_esc = tc.resolve_repo_link(
                "../../../outside.md",
                repo_root=root,
                source_file=zh,
                source_routes=routes,
                unpublished_stubs=stubs,
            )
            self.assertEqual(r_esc.kind, "unsafe")

            r_missing = tc.resolve_repo_link(
                "missing.md",
                repo_root=root,
                source_file=zh,
                source_routes=routes,
                unpublished_stubs=stubs,
            )
            self.assertEqual(r_missing.kind, "broken")

            r_priv = tc.resolve_repo_link(
                "../../htmlcov/priv.md",
                repo_root=root,
                source_file=zh,
                source_routes=routes,
                unpublished_stubs=stubs,
            )
            self.assertEqual(r_priv.kind, "invalid")

            r_stub = tc.resolve_repo_link(
                "../20260102-stub/README.md",
                repo_root=root,
                source_file=zh,
                source_routes=routes,
                unpublished_stubs=stubs,
            )
            self.assertEqual(r_stub.kind, "invalid")

    def test_extract_description_and_trim_blank_edges(self) -> None:
        self.assertEqual(
            tc.trim_blank_edges(["", "  ", "a", "", "b", ""]),
            ["a", "", "b"],
        )
        articles = [
            tc.WeeklyArticle(
                week_slug="2026W01",
                year="2026",
                date_iso="2025-12-29",
                rel_dir=Path("weekly/2026/2026W01"),
                h2_title="学术研究",
                h3_title="机器人",
                title="Topic A",
                anchor="topic-a",
                level=4,
            ),
            tc.WeeklyArticle(
                week_slug="2026W01",
                year="2026",
                date_iso="2025-12-29",
                rel_dir=Path("weekly/2026/2026W01"),
                h2_title="学术研究",
                h3_title="机器人",
                title="Topic B",
                anchor="topic-b",
                level=4,
            ),
        ]
        self.assertEqual(
            tc.extract_description(
                [], is_weekly=True, outline=articles, lang="zh-cn"
            ),
            "Topic A、Topic B",
        )
        self.assertEqual(
            tc.extract_description(
                [],
                is_weekly=True,
                outline=[("Alpha", "alpha"), ("Beta", "beta")],
                lang="en",
                max_len=18,
            ),
            "Alpha, and more.",
        )
        essay_lines = [
            "# Title",
            "",
            "by @author",
            "",
            "> quote",
            "",
            "First **prose** [paragraph](https://example.com).",
            "",
            "Second paragraph.",
        ]
        self.assertEqual(
            tc.extract_description(
                essay_lines, is_weekly=False, outline=[], lang="en"
            ),
            "First prose paragraph.",
        )
        self.assertEqual(
            tc.extract_description(
                ["# Title Only"],
                is_weekly=False,
                outline=[("Fallback", "fallback")],
                lang="en",
                fallback_to_outline=False,
            ),
            "",
        )

    def test_container_prefix_helpers_and_iter_markdown_lines(self) -> None:
        self.assertEqual(
            tc.parse_block_prefix("> - $$a"),
            ("> - ", ">   ", 1, 2, "$$a"),
        )
        self.assertEqual(
            tc.strip_container_prefix("> > 0$$", 1, 0),
            "> 0$$",
        )
        self.assertEqual(
            tc.strip_container_prefix("    ```", 0, 0),
            "    ```",
        )
        self.assertFalse(tc.is_closing_fence("    ```", "`", 3))
        self.assertFalse(tc.is_closing_fence("-```", "`", 3))
        self.assertTrue(tc.is_closing_fence("   ```  ", "`", 3))

        # Diff/list/indented backticks inside a fence do NOT prematurely close.
        diff_lines = [
            "```diff",
            "-```",
            "+```",
            "> ```",
            "    ```",
            "#### Still Inside Fence",
            "```",
            "#### Outside Heading",
        ]
        prose_flags = [ok for _, ok in tc.iter_markdown_lines(diff_lines)]
        self.assertEqual(
            prose_flags,
            [False, False, False, False, False, False, False, True],
        )

        # Blockquote-wrapped fence and display-math closing lines still work.
        bq_lines = [
            "> ```python",
            "> x = 1",
            "> ```",
            "After fence",
            "$$",
            "x",
            "-b$$",
            "After math",
        ]
        self.assertEqual(
            [ok for _, ok in tc.iter_markdown_lines(bq_lines)],
            [False, False, False, True, False, False, False, True],
        )

        # clean_plain_text preserves literal pipe in podcast wikilinks.
        self.assertEqual(
            tc.clean_plain_text("[[E187 |关税战难解美国制造业困境]]"),
            "E187 |关税战难解美国制造业困境",
        )

    def test_locked_swap_directory_validate_dst_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "src"
            dst = base / "dst"
            src.mkdir()
            (src / "new.txt").write_text("new", encoding="utf-8")
            dst.mkdir()
            (dst / "keep.txt").write_text("keep", encoding="utf-8")

            def _reject(target: Path) -> None:
                if (target / "keep.txt").exists():
                    raise ValueError("unowned destination")

            with self.assertRaises(ValueError):
                tc.locked_swap_directory(src, dst, validate_dst=_reject)
            self.assertEqual(
                (dst / "keep.txt").read_text(encoding="utf-8"), "keep"
            )
            self.assertTrue((src / "new.txt").is_file())

    def test_iter_markdown_headings_reserves_emitted_goldmark_ids(
        self,
    ) -> None:
        cases = [
            (
                ["## Model", "## Model", "## Model-1"],
                ["model", "model-1", "model-1-1"],
            ),
            (
                ["## Model-1", "## Model", "## Model"],
                ["model-1", "model", "model-2"],
            ),
            (
                ["## Model", "## Model-1", "## Model"],
                ["model", "model-1", "model-2"],
            ),
            (
                ["## Model", "## Model", "## Model-1", "## Model"],
                ["model", "model-1", "model-1-1", "model-2"],
            ),
        ]
        for lines, expected in cases:
            got = [slug for _, _, _, slug in tc.iter_markdown_headings(lines)]
            self.assertEqual(got, expected, lines)

    def test_recover_and_locked_swap_preserve_unowned_or_empty_siblings(
        self,
    ) -> None:
        def _validate_owned(d: Path) -> None:
            if not d.exists() or (d.is_dir() and not any(d.iterdir())):
                return
            if not (d / "owned.marker").is_file():
                raise ValueError(f"unowned: {d}")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dst = base / "exports"

            # Case A: missing dst + unowned & empty .exports.old.<digits> siblings.
            unowned_old = base / ".exports.old.20251208"
            unowned_old.mkdir()
            (unowned_old / "important.txt").write_text(
                "keep", encoding="utf-8"
            )
            empty_old = base / ".exports.old.20251209"
            empty_old.mkdir()

            tc.recover_interrupted_swap(dst, validate_dst=_validate_owned)
            self.assertFalse(dst.exists())
            self.assertEqual(
                (unowned_old / "important.txt").read_text(encoding="utf-8"),
                "keep",
            )
            self.assertTrue(empty_old.is_dir())

            src1 = base / "src1"
            src1.mkdir()
            (src1 / "owned.marker").write_text("v1", encoding="utf-8")
            tc.locked_swap_directory(src1, dst, validate_dst=_validate_owned)
            self.assertEqual(
                (dst / "owned.marker").read_text(encoding="utf-8"), "v1"
            )
            self.assertEqual(
                (unowned_old / "important.txt").read_text(encoding="utf-8"),
                "keep",
            )
            self.assertTrue(empty_old.is_dir())

            # Case B: PID collision with unowned .exports.old.<pid> must not wipe it.
            pid_old = base / f".exports.old.{os.getpid()}"
            pid_old.mkdir()
            (pid_old / "pid_keep.txt").write_text("precious", encoding="utf-8")
            src2 = base / "src2"
            src2.mkdir()
            (src2 / "owned.marker").write_text("v2", encoding="utf-8")
            tc.locked_swap_directory(src2, dst, validate_dst=_validate_owned)
            self.assertEqual(
                (dst / "owned.marker").read_text(encoding="utf-8"), "v2"
            )
            self.assertEqual(
                (pid_old / "pid_keep.txt").read_text(encoding="utf-8"),
                "precious",
            )

            # Case C: unowned dst fails BEFORE sweeping owned backup siblings.
            area_c = base / "area_c"
            area_c.mkdir()
            dst_c = area_c / "exports"
            dst_c.mkdir()
            (dst_c / "user.txt").write_text("mine", encoding="utf-8")
            owned_bak = area_c / ".exports.old.999999"
            owned_bak.mkdir()
            (owned_bak / "owned.marker").write_text("bak", encoding="utf-8")
            src3 = area_c / "src3"
            src3.mkdir()
            (src3 / "owned.marker").write_text("v3", encoding="utf-8")
            with self.assertRaises(ValueError):
                tc.locked_swap_directory(
                    src3, dst_c, validate_dst=_validate_owned
                )
            self.assertTrue((owned_bak / "owned.marker").is_file())
            self.assertEqual(
                (dst_c / "user.txt").read_text(encoding="utf-8"), "mine"
            )

            # Case D: genuine owned backups restore newest & sweep older while
            # skipping unowned sibling.
            area_d = base / "area_d"
            area_d.mkdir()
            dst_d = area_d / "exports"
            old_owned = area_d / ".exports.old.100"
            old_owned.mkdir()
            (old_owned / "owned.marker").write_text("old", encoding="utf-8")
            os.utime(old_owned, (1_000_000, 1_000_000))
            new_owned = area_d / ".exports.old.200"
            new_owned.mkdir()
            (new_owned / "owned.marker").write_text("new", encoding="utf-8")
            os.utime(new_owned, (2_000_000, 2_000_000))
            stranger = area_d / ".exports.old.300"
            stranger.mkdir()
            (stranger / "notes.txt").write_text("stay", encoding="utf-8")
            os.utime(stranger, (3_000_000, 3_000_000))

            tc.recover_interrupted_swap(dst_d, validate_dst=_validate_owned)
            self.assertEqual(
                (dst_d / "owned.marker").read_text(encoding="utf-8"), "new"
            )
            self.assertFalse(old_owned.exists())
            self.assertFalse(new_owned.exists())
            self.assertEqual(
                (stranger / "notes.txt").read_text(encoding="utf-8"), "stay"
            )

    def test_iter_markdown_headings_links_images_and_explicit_ids(
        self,
    ) -> None:
        lines = [
            "#### [Label](https://example.com)",
            '#### Prefix [Label](https://example.com "title") Suffix',
            "#### Image ![Alt Text](img.png) Heading",
            "#### [![Nested Alt](img.png)](https://example.com)",
            "#### [`<head>`](https://example.com)",
            "#### Code `[not-a-link](url)` Heading",
            "#### Explicit Heading {#custom-id}",
            "#### Duplicate {#custom-id}",
            "#### Second {#custom-id}",
            "#### custom-id",
            "#### auto-first",
            "#### Override {#auto-first}",
            '#### Quoted {title="a #b"}',
            '#### Quoted And ID {title="a #b" #real-id}',
            "#### Unicode {#中文-id_1.2:3}",
            "#### Empty Attr {#}",
            r"#### Escaped \{#not-id}",
            "#### Closed #### {#closed-id}",
        ]
        got = [
            (title, slug)
            for _, _, title, slug in tc.iter_markdown_headings(lines)
        ]
        self.assertEqual(
            got,
            [
                ("[Label](https://example.com)", "label"),
                (
                    'Prefix [Label](https://example.com "title") Suffix',
                    "prefix-label-suffix",
                ),
                (
                    "Image ![Alt Text](img.png) Heading",
                    "image-alt-text-heading",
                ),
                (
                    "[![Nested Alt](img.png)](https://example.com)",
                    "nested-alt",
                ),
                ("[`<head>`](https://example.com)", "head"),
                (
                    "Code `[not-a-link](url)` Heading",
                    "code-not-a-linkurl-heading",
                ),
                ("Explicit Heading", "custom-id"),
                ("Duplicate", "custom-id"),
                ("Second", "custom-id"),
                ("custom-id", "custom-id-1"),
                ("auto-first", "auto-first"),
                ("Override", "auto-first"),
                ("Quoted", "quoted"),
                ("Quoted And ID", "real-id"),
                ("Unicode", "中文-id_1.2:3"),
                ("Empty Attr", ""),
                (r"Escaped \{#not-id}", "escaped-not-id"),
                ("Closed", "closed-id"),
            ],
        )

    @unittest.skipUnless(shutil.which("hugo"), "hugo binary not installed")
    def test_iter_markdown_headings_matches_live_hugo_goldmark(self) -> None:
        headings = [
            "#### [Label](https://example.com)",
            '#### Prefix [Label](https://example.com "title") Suffix',
            "#### Image ![Alt Text](img.png) Heading",
            "#### [![Nested Alt](img.png)](https://example.com)",
            "#### [`<head>`](https://example.com)",
            "#### Code `[not-a-link](url)` Heading",
            "#### Explicit Heading {#custom-id}",
            "#### Duplicate {#custom-id}",
            "#### custom-id",
            '#### Quoted {title="a #b"}',
            '#### Quoted And ID {title="a #b" #real-id}',
            "#### Unicode {#中文-id_1.2:3}",
            "#### Empty Attr {#}",
            r"#### Escaped \{#not-id}",
            "#### Closed #### {#closed-id}",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp)
            (site / "hugo.toml").write_text(
                'baseURL = "https://example.org/"\n'
                'title = "Parity"\n'
                "[markup.goldmark.renderer]\n"
                "  unsafe = true\n"
                "[markup.goldmark.parser]\n"
                "  autoHeadingID = true\n"
                '  autoHeadingIDType = "github"\n',
                encoding="utf-8",
            )
            (site / "layouts").mkdir()
            (site / "layouts" / "index.html").write_text(
                "{{ .Content }}", encoding="utf-8"
            )
            (site / "content").mkdir()
            (site / "content" / "_index.md").write_text(
                "---\ntitle: Parity\n---\n\n" + "\n\n".join(headings) + "\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["hugo", "-s", str(site), "-d", str(site / "public")],
                check=True,
                capture_output=True,
                text=True,
            )
            html = (site / "public" / "index.html").read_text(encoding="utf-8")
            hugo_ids = re.findall(r'<h4[^>]*\sid="([^"]*)"', html)
            tc_ids = [
                slug for _, _, _, slug in tc.iter_markdown_headings(headings)
            ]
            self.assertEqual(tc_ids, hugo_ids)

    def test_classify_weekly_topic_academic_h3_h4_domain_routing(self) -> None:
        def _art(
            h3: str, title: str, anchor: str, level: int = 4
        ) -> tc.WeeklyArticle:
            return tc.WeeklyArticle(
                week_slug="2025W11",
                year="2025",
                date_iso="2025-03-10",
                rel_dir=Path("weekly/2025/2025W11"),
                h2_title="有趣的事与物",
                h3_title=h3,
                title=title,
                anchor=anchor,
                level=level,
            )

        articles = [
            _art("学术研究", "语言模型", "lm"),
            _art("学术研究", "自动驾驶", "ad"),
            _art("学术研究", "场景重建", "sr"),
            _art("学术研究", "其他", "other-acad"),
            _art("学术研究", "生成式模型", "gen-model"),
            _art("学术研究", "目标检测与跟踪", "det-track"),
            _art("软件与开发", "SLAM", "slam-under-sw"),
            _art("机器人", "语言模型", "lm-under-robotics"),
        ]
        buckets = tc.build_topic_buckets(articles)
        by_anchor = {
            a.anchor: (b.slug, b.label) for b in buckets for a in b.articles
        }
        self.assertEqual(by_anchor["lm"], ("llm", "语言模型"))
        self.assertEqual(by_anchor["ad"], ("autonomous-driving", "自动驾驶"))
        self.assertEqual(by_anchor["sr"], ("scene-reconstruction", "场景重建"))
        self.assertEqual(by_anchor["other-acad"], ("other-papers", "其他论文"))
        self.assertEqual(by_anchor["gen-model"], ("other-papers", "其他论文"))
        self.assertEqual(by_anchor["det-track"], ("other-papers", "其他论文"))
        self.assertEqual(
            by_anchor["slam-under-sw"], ("software-dev", "软件与开发")
        )
        self.assertEqual(
            by_anchor["lm-under-robotics"], ("robotics", "机器人")
        )

    def test_discover_notes_validates_dates_and_weekly_folder_years(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            # Valid ISO-boundary weekly (Monday 2025-12-29 under weekly/2026)
            w_ok = root / "weekly" / "2026" / "2026W01"
            w_ok.mkdir(parents=True)
            (w_ok / "README.zh-CN.md").write_text(
                "# 2026W01\n\nBody.\n", encoding="utf-8"
            )
            # EN-only stub with invalid calendar date must be accepted cleanly
            en_stub = root / "robotics" / "20260230-example"
            en_stub.mkdir(parents=True)
            (en_stub / "README.md").write_text(
                "# Example\n\n> No translation available yet.\n",
                encoding="utf-8",
            )
            ok_errors: list[str] = []
            ok_notes = tc.discover_notes(root, errors=ok_errors)
            self.assertEqual(ok_errors, [])
            w_entry = next(n for n in ok_notes if n.slug == "2026W01")
            self.assertEqual(w_entry.date_iso, "2025-12-29")

            # Add invalid cases: year mismatch, invalid ISO week, invalid date
            for rel, fname, text in (
                (
                    "weekly/2025/2026W01",
                    "README.zh-CN.md",
                    "# Mismatch\n\nBody.\n",
                ),
                (
                    "weekly/2025/2025W54",
                    "README.zh-CN.md",
                    "# Invalid Week\n\nBody.\n",
                ),
                (
                    "robotics/20260230-foo",
                    "README.zh-CN.md",
                    "# Invalid Date\n\nBody.\n",
                ),
            ):
                d = root / rel
                d.mkdir(parents=True)
                (d / fname).write_text(text, encoding="utf-8")

            bad_errors: list[str] = []
            tc.discover_notes(root, errors=bad_errors)
            joined = "\n".join(bad_errors)
            self.assertIn(
                "Weekly folder year mismatch for weekly/2025/2026W01: "
                "directory year 2025 != slug 2026W01",
                joined,
            )
            self.assertIn(
                "Could not derive date for weekly/2025/2025W54", joined
            )
            self.assertIn(
                "Could not derive date for robotics/20260230-foo", joined
            )


if __name__ == "__main__":
    unittest.main()
