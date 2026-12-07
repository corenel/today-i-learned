"""Unit tests for site/prepare_content.py."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

SITE_DIR = Path(__file__).resolve().parent.parent
if str(SITE_DIR) not in sys.path:
    sys.path.insert(0, str(SITE_DIR))

import prepare_content as pc


class TestPrepareContentHelpers(unittest.TestCase):
    def test_stub_detection(self) -> None:
        stub = (
            "# Technical Reading Summary - Week 48, 2026\n\n"
            "English | [简体中文](README.zh-CN.md)\n\n"
            "> No translation available yet.\n"
        )
        real = (
            "# YOLOE In-depth Analysis\n\n"
            "English | [简体中文](README.zh-CN.md)\n\n"
            "## Introduction\n\nFull article content.\n"
        )
        self.assertTrue(pc.is_translation_stub(stub))
        self.assertTrue(
            pc.is_translation_stub("> NO TRANSLATION AVAILABLE YET.")
        )
        self.assertFalse(pc.is_translation_stub(real))

    def test_h2_promotion_and_h1_preservation(self) -> None:
        lines = [
            "## YOLOE In-depth Analysis",
            "",
            "English | [简体中文](README.zh-CN.md)",
            "",
            "## Introduction",
        ]
        title, out = pc.extract_title_and_normalize_h1(
            lines, fallback="fallback"
        )
        self.assertEqual(title, "YOLOE In-depth Analysis")
        self.assertEqual(out[0], "# YOLOE In-depth Analysis")

        h1_lines = ["# Title Here", "", "Body"]
        title2, out2 = pc.extract_title_and_normalize_h1(
            h1_lines, fallback="fallback"
        )
        self.assertEqual(title2, "Title Here")
        self.assertEqual(out2[0], "# Title Here")

    def test_extract_title_skips_comment_in_leading_code_fence(self) -> None:
        with_h1 = [
            "```bash",
            "# comment inside leading code fence",
            "echo hi",
            "```",
            "",
            "# Real Document Title",
        ]
        title, _ = pc.extract_title_and_normalize_h1(
            with_h1, fallback="fallback-slug"
        )
        self.assertEqual(title, "Real Document Title")

        without_h1 = [
            "> ```shell",
            "> # not a heading",
            "> ```",
            "",
            "Plain paragraph only.",
        ]
        title2, _ = pc.extract_title_and_normalize_h1(
            without_h1, fallback="fallback-slug"
        )
        self.assertEqual(title2, "fallback-slug")

    def test_inline_math_disambiguation_and_currency_preservation(
        self,
    ) -> None:
        def identity(s: str) -> str:
            return s

        # Currency pairs stay literal.
        currency = (
            "费用从 $9/hr 降到约 $5/hr，API 定价 $1.40/$4.40，"
            "融资 $1B at $10B valuation。\n"
        )
        self.assertEqual(pc.transform_prose_only(currency, identity), currency)

        # Parity-cascade rescue: stray $380 and MinPts$ abort without eating
        # genuine inline formulas later on the same line.
        cascade_price = (
            "推算 $380 摘要开销；引入 $A_{i,k}$ 与 $D_{i,k}$ 后收敛。\n"
        )
        self.assertEqual(
            pc.transform_prose_only(cascade_price, identity),
            r"推算 $380 摘要开销；引入 \(A_{i,k}\) 与 \(D_{i,k}\) 后收敛。"
            + "\n",
        )

        cascade_typo = (
            "超参数（DBSCAN 的 $\\epsilon$ 和 MinPts$、KF 的 $Q$ 和 $R$）。\n"
        )
        self.assertEqual(
            pc.transform_prose_only(cascade_typo, identity),
            r"超参数（DBSCAN 的 \(\epsilon\) 和 MinPts$、KF 的 \(Q\) 和 \(R\)）。"
            + "\n",
        )

        # Genuine inline math, single-line $$, existing \(...\), and backticks.
        mixed = (
            "Pythagoras $x^2 + y^2 = z^2$, already \\(a+b\\), "
            "display $$E=mc^2$$, and shell `--pid=$$` or `` `$x$` ``.\n"
        )
        self.assertEqual(
            pc.transform_prose_only(mixed, identity),
            "Pythagoras \\(x^2 + y^2 = z^2\\), already \\(a+b\\), "
            "display $$E=mc^2$$, and shell `--pid=$$` or `` `$x$` ``.\n",
        )

    def test_math_body_and_nested_fence_immunity(self) -> None:
        src = (
            "# 标题\n"
            "\n"
            "平滑背景 $S_\\sigma[z](x,y)$ 与集合 $[[x]]$ 不被链接或 wikilink 改写。\n"
            "\n"
            "> ```shell\n"
            "> # not a heading\n"
            "> echo [[ignored]] $x$\n"
            "> ```\n"
            "\n"
            "- 示例：\n"
            "    ```python\n"
            "    # also not a heading\n"
            "    arr = [[1, 2]]\n"
            "    cost = '$x$'\n"
            "    ```\n"
            "\n"
            "$$\n"
            "S_\\sigma[z](x,y) = [[1]]\n"
            "$$\n"
            "\n"
            "~~~\n"
            "~~~ ~\n"
            "# still not a heading\n"
            "[[still_ignored]]\n"
            "~~~\n"
        )
        heading_slugs = pc.collect_heading_slugs(src)
        self.assertEqual(list(heading_slugs.keys()), ["标题"])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dummy_file = (
                root / "weekly" / "2026" / "2026W48" / "README.zh-CN.md"
            )
            dummy_file.parent.mkdir(parents=True)
            dummy_file.write_text(src, encoding="utf-8")
            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=dummy_file,
                source_rel_dir=Path("weekly/2026/2026W48"),
                source_lang="zh-cn",
                source_routes={
                    Path("weekly/2026/2026W48/README.zh-CN.md"): (
                        "zh-cn",
                        Path("weekly/2026/2026W48"),
                    )
                },
                unpublished_stubs=set(),
                heading_slugs=heading_slugs,
                broken_links_out=errors,
            )

        self.assertEqual(errors, [])
        self.assertIn(r"\(S_\sigma[z](x,y)\)", out)
        self.assertIn(r"\([[x]]\)", out)
        self.assertNotIn("til-wikilink", out)
        self.assertIn("> echo [[ignored]] $x$", out)
        self.assertIn("    arr = [[1, 2]]", out)
        self.assertIn("    cost = '$x$'", out)
        self.assertIn("S_\\sigma[z](x,y) = [[1]]", out)

    def test_strip_language_switcher(self) -> None:
        zh = ["# 标题", "", "[English](README.md) | 简体中文", "", "正文"]
        self.assertEqual(
            pc.strip_language_switcher(zh), ["# 标题", "", "正文"]
        )

        en = [
            "# Title",
            "",
            "English | [简体中文](README.zh-CN.md)",
            "",
            "Body",
        ]
        self.assertEqual(
            pc.strip_language_switcher(en), ["# Title", "", "Body"]
        )

    def test_strip_embedded_toc_headed_and_bare(self) -> None:
        headed = [
            "# 周刊",
            "",
            "by @corenel",
            "",
            "## 目录",
            "",
            "- [周刊](#周刊)",
            "  - [推荐](#推荐)",
            "",
            "## 推荐",
            "",
            "内容。",
        ]
        self.assertEqual(
            pc.strip_embedded_note_toc(headed),
            ["# 周刊", "", "by @corenel", "", "## 推荐", "", "内容。"],
        )

        bare = [
            "# YOLOE 深入解析",
            "",
            "by @corenel",
            "",
            "- [YOLOE 深入解析](#yoloe-深入解析)",
            "  - [引言](#引言)",
            "",
            "## 引言",
            "",
            "正文。",
        ]
        self.assertEqual(
            pc.strip_embedded_note_toc(bare),
            [
                "# YOLOE 深入解析",
                "",
                "by @corenel",
                "",
                "## 引言",
                "",
                "正文。",
            ],
        )

    def test_strip_embedded_toc_preserves_fenced_examples(self) -> None:
        fenced_headed = [
            "# Markdown Guide",
            "",
            "```markdown",
            "## Table of Contents",
            "",
            "- [Intro](#intro)",
            "- [Usage](#usage)",
            "```",
            "",
            "## Intro",
            "",
            "Body.",
        ]
        self.assertEqual(
            pc.strip_embedded_note_toc(fenced_headed), fenced_headed
        )

        fenced_bare = [
            "# Markdown Guide",
            "",
            "```markdown",
            "- [Intro](#intro)",
            "  - [Details](#details)",
            "```",
            "",
            "## Intro",
            "",
            "Body.",
        ]
        self.assertEqual(pc.strip_embedded_note_toc(fenced_bare), fenced_bare)

    def test_strip_embedded_toc_with_escaped_and_nested_brackets(self) -> None:
        headed = [
            "# 2025 年第 31 周技术阅读汇总",
            "",
            "## 目录",
            "",
            "- [2025 年第 31 周技术阅读汇总](#2025-年第-31-周技术阅读汇总)",
            "  * [生成式人工智能](#生成式人工智能)",
            r"    + [FLUX.1 Krea \[dev\]：牺牲“听话”换来的极致真实感](#flux1-krea-dev 牺牲听话换来的极致真实感)",
            "    - [FLUX.1 Kontext [pro] 测评](#flux1-kontext-pro-测评)",
            "",
            "## 生成式人工智能",
            "",
            "正文。",
        ]
        self.assertEqual(
            pc.strip_embedded_note_toc(headed),
            [
                "# 2025 年第 31 周技术阅读汇总",
                "",
                "## 生成式人工智能",
                "",
                "正文。",
            ],
        )

    def test_strip_embedded_toc_leaves_partial_lists_intact(self) -> None:
        headed_tight = [
            "# 周刊",
            "",
            "## 目录",
            "",
            "- [一](#一)",
            "  - [二](#二)（附注）",
            "  - [三](#三)",
            "",
            "## 一",
        ]
        self.assertEqual(
            pc.strip_embedded_note_toc(headed_tight), headed_tight
        )

        headed_loose = [
            "# 周刊",
            "",
            "## 目录",
            "",
            "- [一](#一)",
            "",
            "- [二](#二) and [三](#三)",
            "",
            "- [四](#四)",
            "",
            "## 一",
        ]
        self.assertEqual(
            pc.strip_embedded_note_toc(headed_loose), headed_loose
        )

        bare_tight = [
            "# Note",
            "",
            "- [Intro](#intro)",
            "  - Plain note without anchor",
            "  - [Details](#details)",
            "",
            "## Intro",
        ]
        self.assertEqual(pc.strip_embedded_note_toc(bare_tight), bare_tight)

        bare_loose = [
            "# Note",
            "",
            "- [Intro](#intro)",
            "",
            "- Plain note without anchor",
            "",
            "- [Details](#details)",
            "",
            "## Intro",
        ]
        self.assertEqual(pc.strip_embedded_note_toc(bare_loose), bare_loose)

        bare_after_plain = [
            "# Note",
            "",
            "- Plain intro bullet",
            "",
            "- [Section](#section)",
            "",
            "## Section",
        ]
        self.assertEqual(
            pc.strip_embedded_note_toc(bare_after_plain), bare_after_plain
        )

    def test_escaped_brackets_stay_verbatim_in_staged_prose(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            w31 = root / "weekly" / "2025" / "2025W31"
            w31.mkdir(parents=True)
            (root / "README.md").write_text(
                "# Today I Learned\n", encoding="utf-8"
            )
            (root / "README.zh-CN.md").write_text(
                "# Today I Learned\n", encoding="utf-8"
            )
            (w31 / "README.zh-CN.md").write_text(
                "# 2025 年第 31 周\n\n"
                "讨论 FLUX.1 Kontext \\[pro\\] 与 CLAUDE\\[.\\]md 的写法。\n",
                encoding="utf-8",
            )

            report = pc.prepare_site(root, out)
            self.assertEqual(report.errors, [])
            staged = (
                out
                / "content.zh-cn"
                / "weekly"
                / "2025"
                / "2025W31"
                / "index.md"
            ).read_text(encoding="utf-8")
            self.assertIn(r"FLUX.1 Kontext \[pro\]", staged)
            self.assertIn(r"CLAUDE\[.\]md", staged)

    def test_link_rewriting_with_inline_code_math_brackets_and_titles(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "machine-learning" / "20250312-yoloe-in-depth"
            tgt_dir = (
                root / "machine-learning" / "20250311-yoloe-paper-reading"
            )
            src_dir.mkdir(parents=True)
            tgt_dir.mkdir(parents=True)
            assets_dir = src_dir / "README.md.assets"
            assets_dir.mkdir()
            (assets_dir / "img.webp").write_bytes(b"RIFF")
            source_file = src_dir / "README.md"
            (tgt_dir / "README.md").write_text("# YOLOE\n", encoding="utf-8")

            src = (
                "See [`YOLOE`](../20250311-yoloe-paper-reading/README.md), "
                "[$O(n)$](../20250311-yoloe-paper-reading/README.md), and "
                "[`arr[0]`](../20250311-yoloe-paper-reading/README.md#s).\n"
                "Broken [`BROKEN`](../missing/README.md).\n"
                "Inline code `[YOLOE](../foo/README.md)`, "
                "`[`YOLOE`](../foo/README.md)` and "
                "`` [`YOLOE`](../foo/README.md) `` stay literal, "
                "and image ![`code`](README.md.assets/img.webp) stays literal.\n"
                "External [[BUG]](https://example.com) and "
                "wiki [ref](https://en.wikipedia.org/wiki/Foo_(bar)) and "
                "[outer [inner](../20250311-yoloe-paper-reading/README.md)] and "
                '[label](../20250311-yoloe-paper-reading/README.md "Title") '
                "and [single](../20250311-yoloe-paper-reading/README.md 'Sub').\n"
            )
            source_file.write_text(src, encoding="utf-8")
            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=source_file,
                source_rel_dir=Path(
                    "machine-learning/20250312-yoloe-in-depth"
                ),
                source_lang="en",
                source_routes={
                    Path(
                        "machine-learning/20250312-yoloe-in-depth/README.md"
                    ): (
                        "en",
                        Path("machine-learning/20250312-yoloe-in-depth"),
                    ),
                    Path(
                        "machine-learning/20250311-yoloe-paper-reading/README.md"
                    ): (
                        "en",
                        Path("machine-learning/20250311-yoloe-paper-reading"),
                    ),
                },
                unpublished_stubs=set(),
                heading_slugs={},
                broken_links_out=errors,
            )

        self.assertIn(
            "[`YOLOE`](../20250311-yoloe-paper-reading/)",
            out,
        )
        self.assertIn(
            r"[\(O(n)\)](../20250311-yoloe-paper-reading/)",
            out,
        )
        self.assertIn(
            "[`arr[0]`](../20250311-yoloe-paper-reading/#s)",
            out,
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("../missing/README.md", errors[0])
        self.assertIn("`[YOLOE](../foo/README.md)`", out)
        self.assertIn("`[`YOLOE`](../foo/README.md)`", out)
        self.assertIn("`` [`YOLOE`](../foo/README.md) ``", out)
        self.assertIn("![`code`](README.md.assets/img.webp)", out)
        self.assertIn("[[BUG]](https://example.com)", out)
        self.assertIn(
            "[ref](https://en.wikipedia.org/wiki/Foo_(bar))",
            out,
        )
        self.assertIn(
            "[outer [inner](../20250311-yoloe-paper-reading/)]",
            out,
        )
        self.assertNotIn("til-wikilink", out)
        self.assertIn(
            '[label](../20250311-yoloe-paper-reading/ "Title")',
            out,
        )
        self.assertIn(
            "[single](../20250311-yoloe-paper-reading/ 'Sub')",
            out,
        )

    def test_code_span_and_fence_immunity_for_wikilinks_and_shell_pid(
        self,
    ) -> None:
        src = (
            "# 测试\n"
            "\n"
            "## 特斯拉 FSD v15：架构\n"
            "\n"
            "- [[#特斯拉 FSD v15：架构]]\n"
            "- [[崖山]]\n"
            "- [[-1. Capture/to-be-processed/#29 AI应用|#29 AI应用]]\n"
            "- [[E187 |关税战]]\n"
            "Code span `Scores: [[score1, score2]]` "
            "and `sudo gdb --pid=$$ --batch`.\n"
            "Python indexing arr[[0, 1]] stays untouched.\n"
            "```python\n"
            "x = [[1, 2]]\n"
            "cmd = '--pid=$$'\n"
            "```"
        )
        heading_slugs = pc.collect_heading_slugs(src)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dummy_file = (
                root / "weekly" / "2026" / "2026W48" / "README.zh-CN.md"
            )
            dummy_file.parent.mkdir(parents=True)
            dummy_file.write_text(src, encoding="utf-8")
            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=dummy_file,
                source_rel_dir=Path("weekly/2026/2026W48"),
                source_lang="zh-cn",
                source_routes={
                    Path("weekly/2026/2026W48/README.zh-CN.md"): (
                        "zh-cn",
                        Path("weekly/2026/2026W48"),
                    )
                },
                unpublished_stubs=set(),
                heading_slugs=heading_slugs,
                broken_links_out=errors,
            )

        self.assertEqual(errors, [])
        self.assertIn(
            '<a class="til-anchor-wikilink" href="#特斯拉-fsd-v15架构">特斯拉 FSD v15：架构</a>',
            out,
        )
        self.assertIn('<span class="til-wikilink">崖山</span>', out)
        self.assertIn('<span class="til-wikilink">#29 AI应用</span>', out)
        self.assertIn('<span class="til-wikilink">E187 |关税战</span>', out)
        self.assertIn("`Scores: [[score1, score2]]`", out)
        self.assertIn("`sudo gdb --pid=$$ --batch`", out)
        self.assertIn("arr[[0, 1]]", out)
        self.assertIn("x = [[1, 2]]", out)

    def test_relative_site_url_math(self) -> None:
        # zh-cn home -> weekly
        self.assertEqual(
            pc.compute_relative_site_url(
                None, "zh-cn", Path("weekly/2026/2026W48"), "zh-cn"
            ),
            "weekly/2026/2026W48/",
        )
        # en home -> published en topic note
        self.assertEqual(
            pc.compute_relative_site_url(
                None,
                "en",
                Path("machine-learning/20250312-yoloe-in-depth"),
                "en",
            ),
            "machine-learning/20250312-yoloe-in-depth/",
        )
        # en home -> omitted weekly stub falls back to zh-cn
        self.assertEqual(
            pc.compute_relative_site_url(
                None, "en", Path("weekly/2026/2026W48"), "zh-cn"
            ),
            "../weekly/2026/2026W48/",
        )
        # sibling cross-note link
        self.assertEqual(
            pc.compute_relative_site_url(
                Path("machine-learning/20250312-yoloe-in-depth"),
                "zh-cn",
                Path("machine-learning/20250311-yoloe-paper-reading"),
                "zh-cn",
            ),
            "../20250311-yoloe-paper-reading/",
        )

    def test_weekly_note_links_to_root_homepages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("# Home\n", encoding="utf-8")
            (root / "README.zh-CN.md").write_text("# 首页\n", encoding="utf-8")
            w48 = root / "weekly" / "2026" / "2026W48"
            w48.mkdir(parents=True)
            src = (
                "Back to [EN Home](../../../README.md) and "
                "[ZH Home](../../../README.zh-CN.md).\n"
            )
            source_file = w48 / "README.zh-CN.md"
            source_file.write_text(src, encoding="utf-8")

            notes = pc.discover_notes(root)
            source_routes, unpublished_stubs = pc.build_source_routes(
                root, notes
            )
            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=source_file,
                source_rel_dir=Path("weekly/2026/2026W48"),
                source_lang="zh-cn",
                source_routes=source_routes,
                unpublished_stubs=unpublished_stubs,
                heading_slugs={},
                broken_links_out=errors,
            )

        self.assertEqual(errors, [])
        self.assertIn("[EN Home](../../../en/)", out)
        self.assertIn("[ZH Home](../../../)", out)

    def test_cross_language_note_link_translated_and_stub_fallback(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "machine-learning" / "20250312-source"
            translated_dir = root / "machine-learning" / "20250311-other"
            stubbed_dir = root / "machine-learning" / "20250310-stubbed"
            for directory in (src_dir, translated_dir, stubbed_dir):
                directory.mkdir(parents=True)

            (translated_dir / "README.zh-CN.md").write_text(
                "# 中文\n", encoding="utf-8"
            )
            (translated_dir / "README.md").write_text(
                "# English\n\nFull translation.\n", encoding="utf-8"
            )
            (stubbed_dir / "README.zh-CN.md").write_text(
                "# 仅中文\n", encoding="utf-8"
            )
            (stubbed_dir / "README.md").write_text(
                "# Stub\n\n> No translation available yet.\n",
                encoding="utf-8",
            )

            src = (
                "See [Translated](../20250311-other/README.md) and "
                "[Stubbed](../20250310-stubbed/README.md).\n"
            )
            source_file = src_dir / "README.zh-CN.md"
            source_file.write_text(src, encoding="utf-8")

            notes = pc.discover_notes(root)
            source_routes, unpublished_stubs = pc.build_source_routes(
                root, notes
            )
            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=source_file,
                source_rel_dir=Path("machine-learning/20250312-source"),
                source_lang="zh-cn",
                source_routes=source_routes,
                unpublished_stubs=unpublished_stubs,
                heading_slugs={},
                broken_links_out=errors,
            )

        self.assertEqual(errors, [])
        self.assertIn(
            "[Translated](../../en/machine-learning/20250311-other/)", out
        )
        self.assertIn("[Stubbed](../20250310-stubbed/)", out)

    def test_public_unstaged_files_redirect_to_github_blob(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
            tools_dir = root / ".tools"
            tools_dir.mkdir(parents=True)
            (tools_dir / "README.md").write_text("# Tools\n", encoding="utf-8")

            w48 = root / "weekly" / "2026" / "2026W48"
            w48.mkdir(parents=True)
            (w48 / "notes.md").write_text(
                "# Sibling Notes\n", encoding="utf-8"
            )
            src = (
                "Read [Notes](notes.md#part-1), "
                "[Tools](../../../.tools/README.md), and "
                "[License](../../../LICENSE).\n"
            )
            source_file = w48 / "README.zh-CN.md"
            source_file.write_text(src, encoding="utf-8")

            notes = pc.discover_notes(root)
            source_routes, unpublished_stubs = pc.build_source_routes(
                root, notes
            )
            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=source_file,
                source_rel_dir=Path("weekly/2026/2026W48"),
                source_lang="zh-cn",
                source_routes=source_routes,
                unpublished_stubs=unpublished_stubs,
                heading_slugs={},
                broken_links_out=errors,
            )

        self.assertEqual(errors, [])
        self.assertNotIn("(./", out)
        self.assertIn(
            f"[Notes]({pc.REPO_GITHUB_URL}/blob/master/weekly/2026/2026W48/notes.md#part-1)",
            out,
        )
        self.assertIn(
            f"[Tools]({pc.REPO_GITHUB_URL}/blob/master/.tools/README.md)",
            out,
        )
        self.assertIn(
            f"[License]({pc.REPO_GITHUB_URL}/blob/master/LICENSE)",
            out,
        )

    def test_non_public_and_unpublished_stub_links_fail_validation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan_dir = root / ".agents" / "internal"
            plan_dir.mkdir(parents=True)
            (plan_dir / "notes.md").write_text(
                "# Internal\n", encoding="utf-8"
            )

            stub_only_dir = root / "robotics" / "20260301-stub-only"
            stub_only_dir.mkdir(parents=True)
            (stub_only_dir / "README.md").write_text(
                "# Stub Only\n\n> No translation available yet.\n",
                encoding="utf-8",
            )

            w48 = root / "weekly" / "2026" / "2026W48"
            w48.mkdir(parents=True)
            src = (
                "See [Notes](../../../.agents/internal/notes.md) and "
                "[Stub](../../../robotics/20260301-stub-only/README.md).\n"
            )
            source_file = w48 / "README.zh-CN.md"
            source_file.write_text(src, encoding="utf-8")

            notes = pc.discover_notes(root)
            source_routes, unpublished_stubs = pc.build_source_routes(
                root, notes
            )
            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=source_file,
                source_rel_dir=Path("weekly/2026/2026W48"),
                source_lang="zh-cn",
                source_routes=source_routes,
                unpublished_stubs=unpublished_stubs,
                heading_slugs={},
                broken_links_out=errors,
            )

        self.assertEqual(len(errors), 2)
        self.assertTrue(
            any(".agents/internal/notes.md" in err for err in errors)
        )
        self.assertTrue(
            any("20260301-stub-only/README.md" in err for err in errors)
        )
        self.assertIn("[Notes](../../../.agents/internal/notes.md)", out)
        self.assertIn(
            "[Stub](../../../robotics/20260301-stub-only/README.md)", out
        )

    def test_non_public_top_dir_is_excluded_from_discovery_and_links(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report_dir = root / "htmlcov" / "20260101-report"
            report_dir.mkdir(parents=True)
            (report_dir / "README.md").write_text(
                "# Coverage Report\n\nLocal artifact.\n", encoding="utf-8"
            )

            w48 = root / "weekly" / "2026" / "2026W48"
            w48.mkdir(parents=True)
            src = (
                "See [Coverage](../../../htmlcov/20260101-report/README.md).\n"
            )
            source_file = w48 / "README.zh-CN.md"
            source_file.write_text(src, encoding="utf-8")

            notes = pc.discover_notes(root)
            self.assertEqual(
                [n.rel_dir for n in notes], [Path("weekly/2026/2026W48")]
            )

            source_routes, unpublished_stubs = pc.build_source_routes(
                root, notes
            )
            report_rel = Path("htmlcov/20260101-report/README.md")
            self.assertNotIn(report_rel, source_routes)
            self.assertTrue(pc._is_non_public_repo_path(report_rel))

            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=source_file,
                source_rel_dir=Path("weekly/2026/2026W48"),
                source_lang="zh-cn",
                source_routes=source_routes,
                unpublished_stubs=unpublished_stubs,
                heading_slugs={},
                broken_links_out=errors,
            )

        self.assertEqual(len(errors), 1)
        self.assertIn("htmlcov/20260101-report/README.md", errors[0])
        self.assertIn(
            "[Coverage](../../../htmlcov/20260101-report/README.md)", out
        )

    def test_parse_date_and_weight_cross_year_parity(self) -> None:
        d_2026w48, w_2026w48 = pc.parse_date_and_weight(
            "2026W48", is_weekly=True
        )
        d_2026w01, w_2026w01 = pc.parse_date_and_weight(
            "2026W01", is_weekly=True
        )
        d_2025w52, w_2025w52 = pc.parse_date_and_weight(
            "2025W52", is_weekly=True
        )
        d_topic, w_topic = pc.parse_date_and_weight(
            "20250406-topic", is_weekly=False
        )
        d_2025w10, w_2025w10 = pc.parse_date_and_weight(
            "2025W10", is_weekly=True
        )

        self.assertEqual((d_2026w48, w_2026w48), ("2026-11-23", -20261123))
        self.assertEqual((d_2026w01, w_2026w01), ("2025-12-29", -20251229))
        self.assertEqual((d_2025w52, w_2025w52), ("2025-12-22", -20251222))
        self.assertEqual((d_topic, w_topic), ("2025-04-06", -20250406))
        self.assertEqual((d_2025w10, w_2025w10), ("2025-03-03", -20250303))
        self.assertLess(w_2026w48, w_2026w01)
        self.assertLess(w_2026w01, w_2025w52)
        self.assertLess(w_2025w52, w_topic)
        self.assertEqual(
            pc.parse_date_and_weight("2026W99", is_weekly=True), (None, 0)
        )

    def test_relative_image_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            w48 = root / "weekly" / "2026" / "2026W48"
            assets = w48 / "README.zh-CN.assets"
            assets.mkdir(parents=True)
            (assets / "ok.webp").write_bytes(b"RIFF")
            (assets / ".image-localize-map.json").write_text(
                "{}", encoding="utf-8"
            )
            (w48 / "diagram.png").write_bytes(b"PNG")
            (assets / "symlink.webp").symlink_to(assets / "ok.webp")

            other_assets = (
                root / "weekly" / "2026" / "other" / "README.zh-CN.assets"
            )
            other_assets.mkdir(parents=True)
            (other_assets / "ok.webp").write_bytes(b"RIFF")

            src = (
                "![ok](README.zh-CN.assets/ok.webp)\n"
                "![dot-slash](./README.zh-CN.assets/ok.webp)\n"
                "![query-frag](./README.zh-CN.assets/ok.webp?v=1#top)\n"
                "![ext](https://example.com/ok.webp)\n"
                "![missing](README.zh-CN.assets/missing.webp)\n"
                "![sibling](diagram.png)\n"
                "![dotfile](README.zh-CN.assets/.image-localize-map.json)\n"
                "![escape](../other/README.zh-CN.assets/ok.webp)\n"
                "![symlink](README.zh-CN.assets/symlink.webp)\n"
            )
            source_file = w48 / "README.zh-CN.md"
            source_file.write_text(src, encoding="utf-8")

            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=source_file,
                source_rel_dir=Path("weekly/2026/2026W48"),
                source_lang="zh-cn",
                source_routes={
                    Path("weekly/2026/2026W48/README.zh-CN.md"): (
                        "zh-cn",
                        Path("weekly/2026/2026W48"),
                    )
                },
                unpublished_stubs=set(),
                heading_slugs={},
                broken_links_out=errors,
            )

        self.assertEqual(out, src)
        self.assertEqual(len(errors), 5)
        expected_bad = (
            "README.zh-CN.assets/missing.webp",
            "diagram.png",
            "README.zh-CN.assets/.image-localize-map.json",
            "../other/README.zh-CN.assets/ok.webp",
            "README.zh-CN.assets/symlink.webp",
        )
        for bad in expected_bad:
            self.assertTrue(
                any(bad in err for err in errors),
                f"Missing error for {bad}; got: {errors}",
            )

    def test_relative_links_preserve_query_strings_and_fragments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tools_dir = root / ".tools"
            tools_dir.mkdir(parents=True)
            (tools_dir / "README.md").write_text("# Tools\n", encoding="utf-8")

            w48 = root / "weekly" / "2026" / "2026W48"
            w48.mkdir(parents=True)
            (w48 / "README.md").write_text(
                "# Week 48\n\nFull English content.\n", encoding="utf-8"
            )
            src = (
                "See [source](README.md?plain=1#example) and "
                "[tool](../../../.tools/README.md?plain=1#L1).\n"
            )
            source_file = w48 / "README.zh-CN.md"
            source_file.write_text(src, encoding="utf-8")

            notes = pc.discover_notes(root)
            source_routes, unpublished_stubs = pc.build_source_routes(
                root, notes
            )
            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=source_file,
                source_rel_dir=Path("weekly/2026/2026W48"),
                source_lang="zh-cn",
                source_routes=source_routes,
                unpublished_stubs=unpublished_stubs,
                heading_slugs={},
                broken_links_out=errors,
            )

        self.assertEqual(errors, [])
        self.assertIn(
            "[source](../../../en/weekly/2026/2026W48/?plain=1#example)",
            out,
        )
        self.assertIn(
            f"[tool]({pc.REPO_GITHUB_URL}/blob/master/.tools/README.md?plain=1#L1)",
            out,
        )


class TestPrepareSiteEndToEnd(unittest.TestCase):
    def _run_cli_check(self, root: Path) -> tuple[int, str, str]:
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with (
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
        ):
            exit_code = pc.main(["--root", str(root), "--check"])
        return exit_code, stdout_buf.getvalue(), stderr_buf.getvalue()

    def _create_mini_repo(self, root: Path) -> None:
        (root / "LICENSE").write_text("MIT License\n", encoding="utf-8")
        (root / "README.zh-CN.md").write_text(
            "# Today I Learned\n\n"
            "[English](README.md) | 简体中文\n\n"
            "- [2026W48](./weekly/2026/2026W48/README.zh-CN.md)\n"
            "- [LLVM](./compilers/20270105-llvm-notes/README.zh-CN.md)\n"
            "See [LICENSE](LICENSE).\n",
            encoding="utf-8",
        )
        (root / "README.md").write_text(
            "# Today I Learned\n\n"
            "English | [简体中文](README.zh-CN.md)\n\n"
            "- [2026W48](./weekly/2026/2026W48/README.md)\n"
            "- [LLVM](./compilers/20270105-llvm-notes/README.md)\n"
            "See [LICENSE](LICENSE).\n",
            encoding="utf-8",
        )

        # Weekly note with EN stub and localized assets + hidden sidecar.
        w48 = root / "weekly" / "2026" / "2026W48"
        assets = w48 / "README.zh-CN.assets"
        assets.mkdir(parents=True)
        (w48 / "README.zh-CN.md").write_text(
            "# 2026 年第 48 周\n\n[English](README.md) | 简体中文\n\n"
            "![img](README.zh-CN.assets/fig1.webp)\n",
            encoding="utf-8",
        )
        (w48 / "README.md").write_text(
            "# Week 48, 2026\n\nEnglish | [简体中文](README.zh-CN.md)\n\n"
            "> No translation available yet.\n",
            encoding="utf-8",
        )
        (assets / "fig1.webp").write_bytes(b"RIFF")
        (assets / ".image-localize-map.json").write_text(
            "{}", encoding="utf-8"
        )

        # Dynamically discovered brand-new future category with real EN note.
        llvm = root / "compilers" / "20270105-llvm-notes"
        llvm.mkdir(parents=True)
        (llvm / "README.zh-CN.md").write_text(
            "# LLVM 笔记\n\n[English](README.md) | 简体中文\n\n内容。\n",
            encoding="utf-8",
        )
        (llvm / "README.md").write_text(
            "## LLVM Notes\n\nEnglish | [简体中文](README.zh-CN.md)\n\nFull English content.\n",
            encoding="utf-8",
        )

    def test_dynamic_discovery_stub_omission_sidecar_exclusion_and_fallback_links(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._create_mini_repo(root)

            report = pc.prepare_site(root, out)
            self.assertEqual(report.errors, [])
            self.assertEqual(report.categories, ["compilers", "weekly"])
            self.assertEqual(report.zh_notes, 2)
            self.assertEqual(report.en_notes, 1)
            self.assertEqual(report.en_stubs_omitted, 1)
            self.assertEqual(report.assets_linked, 1)

            # EN stub is omitted, and empty EN weekly section is omitted.
            self.assertFalse((out / "content.en" / "weekly").exists())
            self.assertTrue(
                (
                    out
                    / "content.en"
                    / "compilers"
                    / "20270105-llvm-notes"
                    / "index.md"
                ).is_file()
            )

            # Asset linked, sidecar excluded.
            self.assertTrue(
                (
                    out
                    / "content.zh-cn"
                    / "weekly"
                    / "2026"
                    / "2026W48"
                    / "README.zh-CN.assets"
                    / "fig1.webp"
                ).is_file()
            )
            self.assertFalse(
                (
                    out
                    / "content.zh-cn"
                    / "weekly"
                    / "2026"
                    / "2026W48"
                    / "README.zh-CN.assets"
                    / ".image-localize-map.json"
                ).exists()
            )

            # EN root README routes stubbed 2026W48 to ../weekly/2026/2026W48/, real LLVM to compilers/...
            en_home = (out / "content.en" / "_index.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("[2026W48](../weekly/2026/2026W48/)", en_home)
            self.assertIn("[LLVM](compilers/20270105-llvm-notes/)", en_home)
            self.assertIn(f"{pc.REPO_GITHUB_URL}/blob/master/LICENSE", en_home)

            # H2 in LLVM EN note promoted to H1.
            en_llvm = (
                out
                / "content.en"
                / "compilers"
                / "20270105-llvm-notes"
                / "index.md"
            ).read_text(encoding="utf-8")
            self.assertIn("\n# LLVM Notes\n", en_llvm)

    def test_check_detects_broken_relative_md_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._create_mini_repo(root)
            (root / "README.zh-CN.md").write_text(
                "# Today I Learned\n\n- [Missing](./weekly/2026/2026W99/README.zh-CN.md)\n",
                encoding="utf-8",
            )
            report = pc.prepare_site(root, out)
            self.assertTrue(any("2026W99" in err for err in report.errors))

    def test_undated_english_only_note_fails_while_stub_is_ignored(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._create_mini_repo(root)

            # Undated English-only published note must fail date validation.
            undated_en = root / "robotics" / "20260230-example"
            undated_en.mkdir(parents=True)
            (undated_en / "README.md").write_text(
                "# Example Robotics Note\n\nFull English content.\n",
                encoding="utf-8",
            )

            report = pc.prepare_site(root, out)
            self.assertTrue(
                any(
                    "Could not derive date for robotics/20260230-example"
                    in err
                    for err in report.errors
                )
            )

            # Turning the undated English-only note into a stub omits it cleanly.
            (undated_en / "README.md").write_text(
                "# Example Robotics Note\n\n> No translation available yet.\n",
                encoding="utf-8",
            )

            report_stub = pc.prepare_site(root, out)
            self.assertEqual(report_stub.errors, [])
            self.assertEqual(report_stub.en_stubs_omitted, 2)

    def test_symlinked_assets_are_rejected_while_normal_assets_stage(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "repo"
            out = tmp_path / "out"
            root.mkdir()
            self._create_mini_repo(root)

            outside_dir = tmp_path / "outside_dir"
            outside_dir.mkdir()
            (outside_dir / "secret_dir_asset.webp").write_bytes(b"SECRET_DIR")
            outside_file = tmp_path / "outside_secret.webp"
            outside_file.write_bytes(b"SECRET_FILE")

            # Symlinked file inside an otherwise normal *.assets directory.
            w48 = root / "weekly" / "2026" / "2026W48"
            (w48 / "README.zh-CN.assets" / "leak.webp").symlink_to(
                outside_file
            )

            # Symlinked *.assets directory alongside a normal sibling *.assets dir.
            llvm = root / "compilers" / "20270105-llvm-notes"
            (llvm / "README.zh-CN.assets").symlink_to(
                outside_dir, target_is_directory=True
            )
            llvm_normal_assets = llvm / "README.md.assets"
            llvm_normal_assets.mkdir()
            (llvm_normal_assets / "good.webp").write_bytes(b"RIFF")

            # Full staging rejects both symlinks while staging normal sibling assets.
            report = pc.prepare_site(root, out)
            self.assertEqual(report.assets_linked, 3)
            self.assertTrue(any("leak.webp" in err for err in report.errors))
            self.assertTrue(
                any(
                    "20270105-llvm-notes/README.zh-CN.assets" in err
                    for err in report.errors
                )
            )

            zh_w48_assets = (
                out
                / "content.zh-cn"
                / "weekly"
                / "2026"
                / "2026W48"
                / "README.zh-CN.assets"
            )
            self.assertTrue((zh_w48_assets / "fig1.webp").is_file())
            self.assertFalse((zh_w48_assets / "leak.webp").exists())

            for lang_dir in ("content.zh-cn", "content.en"):
                staged_llvm = (
                    out / lang_dir / "compilers" / "20270105-llvm-notes"
                )
                self.assertTrue(
                    (staged_llvm / "README.md.assets" / "good.webp").is_file()
                )
                self.assertFalse(
                    (staged_llvm / "README.zh-CN.assets").exists()
                )

            # CLI --check reports both errors without creating site/.build.
            exit_code, _, stderr_text = self._run_cli_check(root)
            self.assertEqual(exit_code, 1)
            self.assertIn("leak.webp", stderr_text)
            self.assertIn(
                "20270105-llvm-notes/README.zh-CN.assets", stderr_text
            )
            self.assertFalse((root / "site" / ".build").exists())

    def test_symlinked_notes_dirs_categories_and_root_are_rejected(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "repo"
            out = tmp_path / "out"
            root.mkdir()
            self._create_mini_repo(root)

            outside_file = tmp_path / "private_note.md"
            outside_file.write_text(
                "# Private Secret\n\nTOP_SECRET_EXTERNAL_CONTENT\n",
                encoding="utf-8",
            )
            outside_note_dir = tmp_path / "private_note_dir"
            outside_note_dir.mkdir()
            (outside_note_dir / "README.zh-CN.md").write_text(
                "# Secret Note Dir\n\nSECRET_NOTE_DIR_CONTENT\n",
                encoding="utf-8",
            )
            outside_cat_dir = tmp_path / "private_category"
            (outside_cat_dir / "20260403-secret-cat").mkdir(parents=True)
            (
                outside_cat_dir / "20260403-secret-cat" / "README.zh-CN.md"
            ).write_text(
                "# Secret Category\n\nSECRET_CATEGORY_CONTENT\n",
                encoding="utf-8",
            )

            # 1. Symlinked note README.zh-CN.md and README.md
            sym_file_dir = root / "robotics" / "20260401-symlink-file"
            sym_file_dir.mkdir(parents=True)
            (sym_file_dir / "README.zh-CN.md").symlink_to(outside_file)
            (sym_file_dir / "README.md").symlink_to(outside_file)

            # 2. Symlinked note directory (topic and weekly) and weekly year directory
            (root / "robotics" / "20260402-symlink-note").symlink_to(
                outside_note_dir, target_is_directory=True
            )
            (root / "weekly" / "2026" / "2026W49").symlink_to(
                outside_note_dir, target_is_directory=True
            )
            (root / "weekly" / "2025").symlink_to(
                outside_cat_dir, target_is_directory=True
            )

            # 3. Symlinked and dangling category directories
            (root / "leaked-category").symlink_to(
                outside_cat_dir, target_is_directory=True
            )
            (root / "dangling-cat").symlink_to(
                tmp_path / "nonexistent_dir", target_is_directory=True
            )

            # 4. Symlinked root README.md
            (root / "README.md").unlink()
            (root / "README.md").symlink_to(outside_file)

            # Direct source-route check omits symlinked root README.md.
            discovered = pc.discover_notes(root)
            source_routes, _ = pc.build_source_routes(root, discovered)
            self.assertNotIn(Path("README.md"), source_routes)

            # Staging mode reports all symlink errors and never stages/leaks target text.
            report = pc.prepare_site(root, out)
            expected_markers = (
                "20260401-symlink-file/README.zh-CN.md",
                "20260401-symlink-file/README.md",
                "20260402-symlink-note",
                "weekly/2026/2026W49",
                "weekly/2025",
                "leaked-category",
                "dangling-cat",
                "README.md",
            )
            for marker in expected_markers:
                self.assertTrue(
                    any(marker in err for err in report.errors),
                    f"Missing error for {marker}; got: {report.errors}",
                )
            self.assertFalse(
                any(
                    "Symlinked category directory" in err
                    and err.endswith("README.md")
                    for err in report.errors
                )
            )

            self.assertFalse((out / "content.en" / "_index.md").exists())
            self.assertFalse((out / "content.zh-cn" / "robotics").exists())
            self.assertFalse(
                (out / "content.zh-cn" / "leaked-category").exists()
            )
            self.assertFalse((out / "content.zh-cn" / "dangling-cat").exists())
            self.assertFalse(
                (
                    out / "content.zh-cn" / "weekly" / "2026" / "2026W49"
                ).exists()
            )

            secrets = (
                "TOP_SECRET_EXTERNAL_CONTENT",
                "SECRET_NOTE_DIR_CONTENT",
                "SECRET_CATEGORY_CONTENT",
            )
            for staged_file in out.rglob("*"):
                if staged_file.is_file():
                    content = staged_file.read_bytes().decode(
                        "utf-8", errors="ignore"
                    )
                    for secret in secrets:
                        self.assertNotIn(secret, content)

            # CLI --check mode reports the same errors without creating site/.build.
            exit_code, _, stderr_text = self._run_cli_check(root)
            self.assertEqual(exit_code, 1)
            for marker in expected_markers:
                self.assertIn(marker, stderr_text)
            self.assertFalse((root / "site" / ".build").exists())

    def test_weekly_parent_year_validation_and_iso_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._create_mini_repo(root)

            # Genuine ISO-boundary week: 2026W01 starts on 2025-12-29 but lives under weekly/2026/.
            iso_boundary = root / "weekly" / "2026" / "2026W01"
            iso_boundary.mkdir(parents=True)
            (iso_boundary / "README.zh-CN.md").write_text(
                "# 2026 年第 1 周\n\nISO boundary week.\n",
                encoding="utf-8",
            )

            report_ok = pc.prepare_site(root, out)
            self.assertEqual(report_ok.errors, [])
            staged_w01 = (
                out
                / "content.zh-cn"
                / "weekly"
                / "2026"
                / "2026W01"
                / "index.md"
            ).read_text(encoding="utf-8")
            self.assertIn("date: 2025-12-29\n", staged_w01)

            # Misplaced weekly/2025/2026W01 must fail validation with a year-mismatch error.
            misplaced = root / "weekly" / "2025" / "2026W01"
            misplaced.mkdir(parents=True)
            (misplaced / "README.zh-CN.md").write_text(
                "# 2026 年第 1 周（放错年份目录）\n\nMisplaced.\n",
                encoding="utf-8",
            )

            report_bad = pc.prepare_site(root, out)
            self.assertTrue(
                any(
                    "Weekly folder year mismatch for weekly/2025/2026W01: "
                    "directory year 2025 != slug 2026W01" in err
                    for err in report_bad.errors
                ),
                f"Expected year mismatch error, got: {report_bad.errors}",
            )

            exit_code, _, stderr_text = self._run_cli_check(root)
            self.assertEqual(exit_code, 1)
            self.assertIn(
                "Weekly folder year mismatch for weekly/2025/2026W01",
                stderr_text,
            )
            self.assertFalse((root / "site" / ".build").exists())

    def test_root_landing_page_rejects_local_image_but_allows_external(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._create_mini_repo(root)

            root_assets = root / "README.assets"
            root_assets.mkdir()
            (root_assets / "diagram.png").write_bytes(b"PNG")

            (root / "README.md").write_text(
                "# Today I Learned\n\n"
                "![badge](https://example.com/badge.svg)\n\n"
                "![diagram](README.assets/diagram.png)\n",
                encoding="utf-8",
            )

            report_bad = pc.prepare_site(root, out)
            self.assertEqual(len(report_bad.errors), 1)
            self.assertIn(
                "Local relative image is not supported on root landing page",
                report_bad.errors[0],
            )
            self.assertIn("README.md", report_bad.errors[0])
            self.assertIn("README.assets/diagram.png", report_bad.errors[0])
            self.assertNotIn(
                "https://example.com/badge.svg", report_bad.errors[0]
            )

            exit_code, _, stderr_text = self._run_cli_check(root)
            self.assertEqual(exit_code, 1)
            self.assertIn("README.assets/diagram.png", stderr_text)
            self.assertFalse((root / "site" / ".build").exists())

            (root / "README.md").write_text(
                "# Today I Learned\n\n"
                "![badge](https://example.com/badge.svg)\n",
                encoding="utf-8",
            )
            report_ok = pc.prepare_site(root, out)
            self.assertEqual(report_ok.errors, [])
            en_home = (out / "content.en" / "_index.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("![badge](https://example.com/badge.svg)", en_home)

    def test_malformed_weekly_directory_with_note_fails_while_non_note_dir_ignored(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._create_mini_repo(root)

            # Unrelated non-note directory under weekly/2026/ is ignored cleanly.
            scratch = root / "weekly" / "2026" / "scratch"
            scratch.mkdir(parents=True)
            (scratch / "notes.txt").write_text(
                "scratch notes\n", encoding="utf-8"
            )

            report_ok = pc.prepare_site(root, out)
            self.assertEqual(report_ok.errors, [])
            exit_ok, _, stderr_ok = self._run_cli_check(root)
            self.assertEqual(exit_ok, 0)
            self.assertEqual(stderr_ok, "")

            # Malformed weekly slug containing a note README fails validation.
            malformed = root / "weekly" / "2026" / "2026W9"
            malformed.mkdir(parents=True)
            (malformed / "README.zh-CN.md").write_text(
                "# 2026 年第 9 周\n\nMalformed slug.\n", encoding="utf-8"
            )

            report_bad = pc.prepare_site(root, out)
            expected_msg = (
                "Malformed weekly directory name (expected YYYYWww): "
                "weekly/2026/2026W9"
            )
            self.assertTrue(
                any(expected_msg in err for err in report_bad.errors),
                f"Expected malformed weekly dir error, got: {report_bad.errors}",
            )
            self.assertFalse(
                any("scratch" in err for err in report_bad.errors)
            )

            exit_bad, _, stderr_bad = self._run_cli_check(root)
            self.assertEqual(exit_bad, 1)
            self.assertIn(expected_msg, stderr_bad)
            self.assertNotIn("scratch", stderr_bad)
            self.assertFalse((root / "site" / ".build").exists())

    def test_inline_math_never_crosses_backtick_or_corrupts_link_dest_and_title(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "machine-learning" / "20250312-src"
            tgt_dir = root / "machine-learning" / "20250311-tgt"
            assets_dir = src_dir / "README.zh-CN.assets"
            assets_dir.mkdir(parents=True)
            tgt_dir.mkdir(parents=True)
            (assets_dir / "cost_$a$_$b$.webp").write_bytes(b"RIFF")
            (tgt_dir / "README.zh-CN.md").write_text(
                "# Target\n", encoding="utf-8"
            )
            source_file = src_dir / "README.zh-CN.md"
            src = (
                "Cost is $5 (see `$HOME` var) and formula $x$.\n"
                "Ext [url](https://example.com/a$b$c) and "
                '[ref](../20250311-tgt/README.zh-CN.md "cost $x$").\n'
                "![img](README.zh-CN.assets/cost_$a$_$b$.webp)\n"
            )
            source_file.write_text(src, encoding="utf-8")

            notes = pc.discover_notes(root)
            source_routes, unpublished_stubs = pc.build_source_routes(
                root, notes
            )
            errors: list[str] = []
            out = pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=source_file,
                source_rel_dir=Path("machine-learning/20250312-src"),
                source_lang="zh-cn",
                source_routes=source_routes,
                unpublished_stubs=unpublished_stubs,
                heading_slugs={},
                broken_links_out=errors,
            )

        self.assertEqual(errors, [])
        self.assertIn(
            r"Cost is $5 (see `$HOME` var) and formula \(x\).",
            out,
        )
        self.assertIn("[url](https://example.com/a$b$c)", out)
        self.assertIn('[ref](../20250311-tgt/ "cost $x$")', out)
        self.assertIn("![img](README.zh-CN.assets/cost_$a$_$b$.webp)", out)

    def test_malformed_url_scheme_and_symlinked_md_link_rejected(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
            w48 = root / "weekly" / "2026" / "2026W48"
            w48.mkdir(parents=True)
            (w48 / "alias.md").symlink_to(root / "LICENSE")
            source_file = w48 / "README.zh-CN.md"
            src = (
                "Typo [a](ttps://example.com/a) and [b](HTP://example.com/b) "
                "and ![img](htps://example.com/pic.png) and "
                "[sym](alias.md).\n"
            )
            source_file.write_text(src, encoding="utf-8")

            notes = pc.discover_notes(root)
            source_routes, unpublished_stubs = pc.build_source_routes(
                root, notes
            )
            errors: list[str] = []
            pc.rewrite_links_and_wikilinks(
                src,
                repo_root=root,
                source_file=source_file,
                source_rel_dir=Path("weekly/2026/2026W48"),
                source_lang="zh-cn",
                source_routes=source_routes,
                unpublished_stubs=unpublished_stubs,
                heading_slugs={},
                broken_links_out=errors,
            )

        self.assertEqual(len(errors), 4)
        self.assertTrue(any("ttps://example.com/a" in e for e in errors))
        self.assertTrue(any("HTP://example.com/b" in e for e in errors))
        self.assertTrue(any("htps://example.com/pic.png" in e for e in errors))
        self.assertTrue(any("alias.md" in e for e in errors))

    def test_stage_site_safely_preserves_previous_output_and_rolls_back(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "site" / ".build"
            root.mkdir()
            self._create_mini_repo(root)

            # First valid run populates output directory.
            first = pc.stage_site_safely(root, out)
            self.assertEqual(first.errors, [])
            marker = out / "content.zh-cn" / "_index.md"
            original_home = marker.read_text(encoding="utf-8")

            # Introduce a broken link: stage_site_safely must fail WITHOUT
            # clobbering the previous valid staged output or leaving temp dirs.
            (root / "README.zh-CN.md").write_text(
                "# Broken\n\n- [Bad](./weekly/2026/2026W99/README.zh-CN.md)\n",
                encoding="utf-8",
            )
            second = pc.stage_site_safely(root, out)
            self.assertTrue(second.errors)
            self.assertEqual(marker.read_text(encoding="utf-8"), original_home)
            leftovers = [
                p.name
                for p in out.iterdir()
                if p.name.startswith(".til-stage.tmp.")
                or p.name.startswith(".content.")
            ]
            self.assertEqual(leftovers, [])

            # Sibling .DS_Store inside output_dir must not trigger false leak error.
            (out / ".DS_Store").write_bytes(b"DS")
            (root / "README.zh-CN.md").write_text(
                "# Today I Learned\n\nClean home intro paragraph.\n",
                encoding="utf-8",
            )
            third = pc.prepare_site(root, out)
            self.assertEqual(third.errors, [])

            # Direct rollback test on swap_directory_with_rollback (also checks
            # single-dot `.build.old.*` naming on dot-prefixed targets).
            good_dir = Path(tmp) / ".build"
            good_dir.mkdir()
            (good_dir / "keep.txt").write_text("previous", encoding="utf-8")
            missing_tmp = Path(tmp) / ".build.tmp.missing"
            with self.assertRaises(OSError):
                pc.swap_directory_with_rollback(missing_tmp, good_dir)
            self.assertEqual(
                (good_dir / "keep.txt").read_text(encoding="utf-8"),
                "previous",
            )
            self.assertFalse(
                any(
                    p.name.startswith("..build")
                    for p in good_dir.parent.iterdir()
                )
            )

            # Interrupted swap recovery: missing `content.zh-cn` with sibling
            # `.content.zh-cn.old.99999` + `.til-stage.tmp.99999` recovers
            # `content.zh-cn` and sweeps stale dirs even when validation fails.
            rec_out = Path(tmp) / "rec_site" / ".build"
            rec_out.mkdir(parents=True)
            interrupted_old = rec_out / ".content.zh-cn.old.99999"
            interrupted_old.mkdir()
            (interrupted_old / "restored.txt").write_text(
                "recovered", encoding="utf-8"
            )
            stale_tmp = rec_out / ".til-stage.tmp.99999"
            stale_tmp.mkdir()
            (stale_tmp / "junk.txt").write_text("junk", encoding="utf-8")
            (root / "README.zh-CN.md").write_text(
                "# Broken\n\n- [Bad](./weekly/2026/2026W99/README.zh-CN.md)\n",
                encoding="utf-8",
            )
            failed_rec = pc.stage_site_safely(root, rec_out)
            self.assertTrue(failed_rec.errors)
            self.assertEqual(
                (rec_out / "content.zh-cn" / "restored.txt").read_text(
                    encoding="utf-8"
                ),
                "recovered",
            )
            self.assertFalse(interrupted_old.exists())
            self.assertFalse(stale_tmp.exists())

            # Custom --out preserves unrelated files (e.g. hugo.toml, README.md)
            # and --out == repo_root is rejected.
            custom_out = Path(tmp) / "custom_site"
            custom_out.mkdir()
            (custom_out / "hugo.toml").write_text(
                'title = "Keep"\n', encoding="utf-8"
            )
            (custom_out / "README.md").write_text("# Keep\n", encoding="utf-8")
            (root / "README.zh-CN.md").write_text(
                "# Today I Learned\n\nClean home.\n", encoding="utf-8"
            )
            ok_custom = pc.stage_site_safely(root, custom_out)
            self.assertEqual(ok_custom.errors, [])
            self.assertEqual(
                (custom_out / "hugo.toml").read_text(encoding="utf-8"),
                'title = "Keep"\n',
            )
            self.assertEqual(
                (custom_out / "README.md").read_text(encoding="utf-8"),
                "# Keep\n",
            )
            self.assertTrue(
                (custom_out / "content.zh-cn" / "_index.md").is_file()
            )
            self.assertTrue(
                (custom_out / "content.en" / "_index.md").is_file()
            )

            with self.assertRaises(ValueError):
                pc.stage_site_safely(root, root)
            (root / "site").mkdir(exist_ok=True)
            with self.assertRaises(ValueError):
                pc.main(
                    ["--root", str(root), "--out", str(root / "site" / "..")]
                )

            # CLI --swap-dir recovers .old.* and swaps cleanly without sweeping
            # unrelated sibling .tmp.* dirs.
            swap_parent = Path(tmp) / "swap_area"
            swap_parent.mkdir()
            live_sibling_tmp = swap_parent / ".public.tmp.other"
            live_sibling_tmp.mkdir()
            (live_sibling_tmp / "active.txt").write_text(
                "busy", encoding="utf-8"
            )
            old_backup = swap_parent / ".public.old.111"
            old_backup.mkdir()
            (old_backup / "prev.txt").write_text("prev", encoding="utf-8")
            new_src = swap_parent / ".public.tmp.222"
            new_src.mkdir()
            (new_src / "fresh.txt").write_text("fresh", encoding="utf-8")
            dst_pub = swap_parent / "public"
            rc = pc.main(["--swap-dir", str(new_src), str(dst_pub)])
            self.assertEqual(rc, 0)
            self.assertEqual(
                (dst_pub / "fresh.txt").read_text(encoding="utf-8"), "fresh"
            )
            self.assertFalse(old_backup.exists())
            self.assertTrue((live_sibling_tmp / "active.txt").is_file())

    def test_recover_interrupted_swap_only_touches_numeric_pid_dirs(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp) / "swap_area"
            area.mkdir()
            dst_pub = area / "public"

            # Non-numeric backup dir, regular file, and dangling symlink must stay untouched.
            manual_backup = area / ".public.old.before-upgrade"
            manual_backup.mkdir()
            (manual_backup / "keep.txt").write_text("manual", encoding="utf-8")
            stray_file = area / ".public.old.123"
            stray_file.write_text("file", encoding="utf-8")
            dangling_link = area / ".public.old.456"
            dangling_link.symlink_to(area / "nonexistent_target")

            # Two genuine numeric PID backup dirs: newest restored, older swept.
            older_pid = area / ".public.old.100"
            older_pid.mkdir()
            (older_pid / "ver.txt").write_text("older", encoding="utf-8")
            os.utime(older_pid, (1_000_000, 1_000_000))
            newer_pid = area / ".public.old.200"
            newer_pid.mkdir()
            (newer_pid / "ver.txt").write_text("newer", encoding="utf-8")
            os.utime(newer_pid, (2_000_000, 2_000_000))

            pc.recover_interrupted_swap(dst_pub)

            self.assertEqual(
                (dst_pub / "ver.txt").read_text(encoding="utf-8"), "newer"
            )
            self.assertFalse(older_pid.exists())
            self.assertFalse(newer_pid.exists())
            self.assertEqual(
                (manual_backup / "keep.txt").read_text(encoding="utf-8"),
                "manual",
            )
            self.assertEqual(stray_file.read_text(encoding="utf-8"), "file")
            self.assertTrue(dangling_link.is_symlink())

    def test_symlink_destinations_rejected_without_touching_referent(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            self._create_mini_repo(root)

            referent = Path(tmp) / "important_dir"
            referent.mkdir()
            sentinel = referent / "keep.txt"
            sentinel.write_text("do not delete", encoding="utf-8")

            # locked_swap_directory must reject symlink dst and leave referent untouched.
            src_dir = Path(tmp) / "src_dir"
            src_dir.mkdir()
            (src_dir / "new.txt").write_text("new", encoding="utf-8")
            dst_link = Path(tmp) / "dst_link"
            dst_link.symlink_to(referent)
            with self.assertRaises(ValueError):
                pc.locked_swap_directory(src_dir, dst_link)
            self.assertEqual(
                sentinel.read_text(encoding="utf-8"), "do not delete"
            )

            # locked_swap_directory must reject symlink src too.
            src_link = Path(tmp) / "src_link"
            src_link.symlink_to(src_dir)
            with self.assertRaises(ValueError):
                pc.locked_swap_directory(src_link, Path(tmp) / "fresh_dst")

            # stage_site_safely and CLI --out must reject symlink output_dir
            # and symlink content.{zh-cn,en} without touching referent.
            out_link = Path(tmp) / "out_link"
            out_link.symlink_to(referent)
            with self.assertRaises(ValueError):
                pc.stage_site_safely(root, out_link)
            self.assertEqual(
                sentinel.read_text(encoding="utf-8"), "do not delete"
            )
            with self.assertRaises(ValueError):
                pc.main(["--root", str(root), "--out", str(out_link)])
            self.assertEqual(
                sentinel.read_text(encoding="utf-8"), "do not delete"
            )

            real_out = Path(tmp) / "real_out"
            real_out.mkdir()
            (real_out / "content.zh-cn").symlink_to(referent)
            with self.assertRaises(ValueError):
                pc.stage_site_safely(root, real_out)
            self.assertEqual(
                sentinel.read_text(encoding="utf-8"), "do not delete"
            )

    def test_cli_rejects_check_combined_with_out(self) -> None:
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as ctx,
        ):
            pc.parse_args(["--check", "--out", "/tmp/unused"])
        self.assertEqual(ctx.exception.code, 2)

    def test_frontmatter_enrichment_h4_outline_dedup_and_yaml_quote(
        self,
    ) -> None:
        self.assertEqual(
            pc.yaml_quote('a\nb\rc\t"d"\\e'),
            r'"a b c \"d\"\\e"',
        )
        weekly_md = (
            "# 2026 年第 48 周技术阅读汇总\n\n"
            "## 专题\n\n"
            "### 生成式人工智能\n\n"
            "#### 模型架构演进\n\n"
            "正文一。\n\n"
            "#### 模型架构演进\n\n"
            "正文二。\n"
        )
        outline = pc.extract_feed_outline(weekly_md)
        self.assertEqual(
            outline,
            [
                ("模型架构演进", "模型架构演进"),
                ("模型架构演进", "模型架构演进-1"),
            ],
        )

        # Fallback to non-rubric H3 when 0 H4 headings exist.
        h3_only_md = (
            "# 周报\n\n"
            "## 专题\n\n"
            "### 生成式人工智能\n\n"
            "### Custom Deep Dive Topic\n\n"
            "Content.\n"
        )
        self.assertEqual(
            pc.extract_feed_outline(h3_only_md),
            [("Custom Deep Dive Topic", "custom-deep-dive-topic")],
        )

        # End-to-end frontmatter fields on weekly and topic notes.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            root.mkdir()
            self._create_mini_repo(root)
            (
                root / "weekly" / "2026" / "2026W48" / "README.zh-CN.md"
            ).write_text(
                "# 2026 年第 48 周\n\n"
                "[English](README.md) | 简体中文\n\n"
                "## 专题\n\n"
                "### 生成式人工智能\n\n"
                "#### Alpha Model\n\n"
                "Summary.\n\n"
                "#### Beta Runtime\n\n"
                "Summary.\n",
                encoding="utf-8",
            )
            report = pc.prepare_site(root, out)
            self.assertEqual(report.errors, [])

            staged_weekly = (
                out
                / "content.zh-cn"
                / "weekly"
                / "2026"
                / "2026W48"
                / "index.md"
            ).read_text(encoding="utf-8")
            self.assertIn(
                'sourcePath: "weekly/2026/2026W48/README.zh-CN.md"\n',
                staged_weekly,
            )
            self.assertIn('categoryLabel: "技术阅读汇总"\n', staged_weekly)
            self.assertIn('year: "2026"\n', staged_weekly)
            self.assertIn(
                'description: "Alpha Model、Beta Runtime"\n', staged_weekly
            )
            self.assertIn("feedOutline:\n", staged_weekly)
            self.assertIn('  - text: "Alpha Model"\n', staged_weekly)
            self.assertIn('    anchor: "alpha-model"\n', staged_weekly)

            staged_topic = (
                out
                / "content.en"
                / "compilers"
                / "20270105-llvm-notes"
                / "index.md"
            ).read_text(encoding="utf-8")
            self.assertIn(
                'sourcePath: "compilers/20270105-llvm-notes/README.md"\n',
                staged_topic,
            )
            self.assertIn('categoryLabel: "Compilers"\n', staged_topic)
            self.assertIn('year: "2027"\n', staged_topic)
            self.assertIn(
                'description: "Full English content."\n', staged_topic
            )
            self.assertNotIn("feedOutline:", staged_topic)

    def test_uncapped_feed_outline_virtual_topics_and_enriched_weekly_index(
        self,
    ) -> None:
        # Uncapped extract_feed_outline preserves all items beyond 25.
        many_h4 = "\n".join(
            f"#### Article {idx}\n\nSummary {idx}.\n" for idx in range(1, 36)
        )
        self.assertEqual(len(pc.extract_feed_outline(many_h4)), 35)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            week_dir = root / "weekly" / "2026" / "2026W49"
            week_dir.mkdir(parents=True)
            (root / "README.zh-CN.md").write_text(
                "# Today I Learned\n", encoding="utf-8"
            )
            (root / "README.md").write_text(
                "# Today I Learned\n", encoding="utf-8"
            )
            (week_dir / "README.zh-CN.md").write_text(
                (
                    "# 2026 年第 49 周技术阅读汇总\n\n"
                    "[English](README.md) | 简体中文\n\n"
                    "## 学术研究\n\n"
                    "### 自动驾驶\n\n"
                    "#### PanDWM：基于 $360^\\circ$ 全景带的驾驶模型\n\n"
                    "内容一。\n\n"
                    "#### FLUX.1 Krea [dev]：端侧模型评测\n\n"
                    "内容二。\n\n"
                    "## 专题\n\n"
                    "### Kimi K2\n\n"
                    "#### Kimi K2 发布解析\n\n"
                    "内容三。\n"
                ),
                encoding="utf-8",
            )
            (week_dir / "README.md").write_text(
                "# 2026W49\n\n> No translation available yet.\n",
                encoding="utf-8",
            )

            report = pc.prepare_site(root, out)
            self.assertEqual(report.errors, [])

            # Virtual /topics/_index.md suppresses RSS/Atom via outputs: ["html"].
            topics_idx = (out / "content.zh-cn/topics/_index.md").read_text(
                encoding="utf-8"
            )
            self.assertIn('outputs:\n  - "html"\n', topics_idx)
            self.assertIn("pagefindIgnore: true\n", topics_idx)
            self.assertIn("isVirtualTopic: true\n", topics_idx)
            self.assertIn(
                "- [自动驾驶（2 篇）](autonomous-driving/)", topics_idx
            )
            self.assertIn(
                "- [专题与续闻（1 篇）](special-topics/)", topics_idx
            )

            # Virtual topic leaf escapes brackets, normalizes inline math, and links anchors.
            ad_page = (
                out / "content.zh-cn/topics/autonomous-driving/index.md"
            ).read_text(encoding="utf-8")
            self.assertIn("pagefindIgnore: true\n", ad_page)
            self.assertIn("isVirtualTopic: true\n", ad_page)
            self.assertIn(r"\(360^\circ\)", ad_page)
            self.assertIn(r"FLUX.1 Krea \[dev\]：端侧模型评测", ad_page)
            self.assertIn(
                "(../../weekly/2026/2026W49/#pandwm基于--全景带的驾驶模型)",
                ad_page,
            )

            special_page = (
                out / "content.zh-cn/topics/special-topics/index.md"
            ).read_text(encoding="utf-8")
            self.assertIn(
                "2026W49 · Kimi K2：[Kimi K2 发布解析]", special_page
            )

            # Enriched weekly/<YYYY>/_index.md emits collapsible details with blank-line separation.
            yr_idx = (out / "content.zh-cn/weekly/2026/_index.md").read_text(
                encoding="utf-8"
            )
            self.assertIn('<details class="til-week-outline">\n', yr_idx)
            self.assertIn(
                "<summary>展开本期目录（3 篇）</summary>\n\n- [", yr_idx
            )
            self.assertIn("\n\n</details>", yr_idx)
            self.assertIn(r"FLUX.1 Krea \[dev\]：端侧模型评测", yr_idx)
            self.assertIn(r"\(360^\circ\)", yr_idx)


if __name__ == "__main__":
    unittest.main()
