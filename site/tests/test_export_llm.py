"""Unit and integration tests for site/export_llm.py."""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SITE_DIR = Path(__file__).resolve().parent.parent
if str(SITE_DIR) not in sys.path:
    sys.path.insert(0, str(SITE_DIR))

import export_llm as ex
import til_corpus as tc


def _make_note_entry(
    rel_dir: str,
    *,
    category: str,
    slug: str,
    year: str | None = None,
    date_iso: str | None = "2026-11-30",
    zh_source: Path | None = None,
    en_source: Path | None = None,
    en_is_stub: bool = False,
) -> tc.NoteEntry:
    weight = -int(date_iso.replace("-", "")) if date_iso else 0
    return tc.NoteEntry(
        category=category,
        rel_dir=Path(rel_dir),
        slug=slug,
        year=year,
        zh_source=zh_source,
        en_source=en_source,
        en_is_stub=en_is_stub,
        date_iso=date_iso,
        weight=weight,
    )


def _create_mini_repo(root: Path) -> Path:
    """Create a miniature fixture repository exercising all export paths."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    (root / "README.zh-CN.md").write_text("# 首页\n", encoding="utf-8")
    (root / "README.md").write_text("# Home\n", encoding="utf-8")

    # Topic essay with both ZH and published EN, math, wikilinks, image, links.
    essay_dir = root / "machine-learning" / "20250311-demo-essay"
    essay_assets = essay_dir / "README.zh-CN.assets"
    essay_assets.mkdir(parents=True)
    (essay_assets / "diagram.webp").write_bytes(b"WEBP")
    (essay_dir / "README.zh-CN.md").write_text(
        "## Demo [Essay] 深度解析\n\n"
        "[English](README.md) | 简体中文\n\n"
        "## 目录\n\n"
        "- [核心公式](#核心公式)\n\n"
        "这是一篇关于视觉模型的笔记，参见 [[#核心公式|公式部分]] 与 "
        "[[notes/Ref|参考别名]] 以及 [[PlainNote]]。\n\n"
        "## 核心公式\n\n"
        "行内公式 $E = mc^2$ 与矩阵 $[[1, 2]]$ 保持原样，"
        "价格从 $5 到 $10 之间的 [[CurrencyLink]] 正常展开。\n\n"
        "$$\nL = \\sum_i x_i^2\n$$\n\n"
        "行内代码 `` `[[CodeLink]]` `` 与 `$x$` 保持原样。\n\n"
        "![架构图](README.zh-CN.assets/diagram.webp)\n"
        "详见 [英文版](README.md) 与 [许可证](../../LICENSE)。\n",
        encoding="utf-8",
    )
    (essay_dir / "README.md").write_text(
        "# Demo [Essay] Deep Dive\n\n"
        "English | [简体中文](README.zh-CN.md)\n\n"
        "Summary paragraph for the English translation.\n",
        encoding="utf-8",
    )

    # Weekly 2025W10 (ZH + EN stub omitted)
    w25_dir = root / "weekly" / "2025" / "2025W10"
    w25_dir.mkdir(parents=True)
    (w25_dir / "README.zh-CN.md").write_text(
        "# 2025 年第 10 周技术阅读汇总\n\n"
        "[English](README.md) | 简体中文\n\n"
        "## 目录\n\n"
        "- [学术研究](#学术研究)\n\n"
        "## 学术研究\n\n"
        "### 机器人\n\n"
        "#### 机器人控制 [v1] 综述\n\n"
        "关于机器人控制策略的总结。\n\n"
        "##### 实现细节\n\n"
        "五级标题应留在同一 H4 切片中。\n\n"
        "```markdown\n"
        "#### Fenced Heading Must Not Split\n"
        "```\n",
        encoding="utf-8",
    )
    (w25_dir / "README.md").write_text(
        "# 2025 Week 10\n\n> No translation available yet.\n",
        encoding="utf-8",
    )

    # Weekly 2026W49 (ZH + published EN)
    w26_dir = root / "weekly" / "2026" / "2026W49"
    w26_dir.mkdir(parents=True)
    (w26_dir / "README.zh-CN.md").write_text(
        "# 2026 年第 49 周技术阅读汇总\n\n"
        "## 专题\n\n"
        "### Kimi K2\n\n"
        "#### Kimi K2 模型架构解析\n\n"
        "专题事件文章内容，引用 [示例笔记](../../../machine-learning/20250311-demo-essay/README.zh-CN.md#核心公式)。\n\n"
        "## 学术研究\n\n"
        "### 机器人\n\n"
        "#### 具身智能 $360^\\circ$ 视觉导航\n\n"
        "这是 2026 年的机器人论文阅读。\n",
        encoding="utf-8",
    )
    (w26_dir / "README.md").write_text(
        "# 2026 Week 49 Technical Reading Summary\n\n"
        "English | [简体中文](README.zh-CN.md)\n\n"
        "## Academic Research\n\n"
        "### Robotics\n\n"
        "#### Embodied Navigation Paper\n\n"
        "Short English digest summary.\n",
        encoding="utf-8",
    )
    return root


class TestNormalizeMarkdownForLLM(unittest.TestCase):
    def test_normalization_preserves_math_unwraps_wikilinks_and_rewrites_urls(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _create_mini_repo(Path(tmp))
            notes = tc.discover_notes(root)
            routes = ex.build_source_routes(root, notes)
            essay = next(n for n in notes if n.slug == "20250311-demo-essay")
            assert essay.zh_source is not None
            raw = essay.zh_source.read_text(encoding="utf-8")

            title, normalized = ex.normalize_markdown_for_llm(
                raw,
                repo_root=root,
                source_file=essay.zh_source,
                entry=essay,
                lang="zh-cn",
                base_url="https://www.yuthon.com/today-i-learned",
                source_routes=routes,
            )

            self.assertEqual(title, "Demo [Essay] 深度解析")
            # Leading H1 appears exactly once (no duplication from source body).
            h1_lines = [
                line
                for line in normalized.splitlines()
                if line.startswith("# ")
            ]
            self.assertEqual(h1_lines, ["# Demo [Essay] 深度解析"])

            # Provenance header lines present.
            self.assertIn(
                "> Source: https://www.yuthon.com/today-i-learned/"
                "machine-learning/20250311-demo-essay/",
                normalized,
            )
            self.assertIn(
                "> Date: 2025-03-11 | Category: 机器学习 | Language: zh-cn",
                normalized,
            )
            self.assertIn(
                f"> Repository: {tc.REPO_GITHUB_URL}/blob/master/"
                "machine-learning/20250311-demo-essay/README.zh-CN.md",
                normalized,
            )

            # Language switcher and embedded TOC stripped.
            self.assertNotIn("[English](README.md) | 简体中文", normalized)
            self.assertNotIn("## 目录", normalized)

            # Inline & display LaTeX preserved verbatim (no \(...\) rewrite).
            self.assertIn("$E = mc^2$", normalized)
            self.assertIn("$[[1, 2]]$", normalized)
            self.assertIn("$$\nL = \\sum_i x_i^2\n$$", normalized)
            self.assertNotIn(r"\(E = mc^2\)", normalized)

            # Prose wikilinks unwrapped without HTML spans; code spans protected.
            self.assertIn("公式部分", normalized)
            self.assertIn("参考别名", normalized)
            self.assertIn("PlainNote", normalized)
            self.assertIn("CurrencyLink", normalized)
            self.assertNotIn("[[#核心公式", normalized)
            self.assertNotIn("til-wikilink", normalized)
            self.assertIn("`` `[[CodeLink]]` ``", normalized)
            self.assertIn("`$x$`", normalized)

            # Relative local image, note link, and LICENSE rewritten.
            self.assertIn(
                "![架构图](https://www.yuthon.com/today-i-learned/"
                "machine-learning/20250311-demo-essay/"
                "README.zh-CN.assets/diagram.webp)",
                normalized,
            )
            self.assertIn(
                "[英文版](https://www.yuthon.com/today-i-learned/"
                "en/machine-learning/20250311-demo-essay/)",
                normalized,
            )
            self.assertIn(
                f"[许可证]({tc.REPO_GITHUB_URL}/blob/master/LICENSE)",
                normalized,
            )

    def test_podcast_pipe_wikilink_and_url_with_dollars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            note_dir = root / "weekly" / "2026" / "2026W01"
            note_dir.mkdir(parents=True)
            src = note_dir / "README.zh-CN.md"
            raw = (
                "# Test Note\n\n"
                "听播客 [[E187 |关税战难解美国制造业困境]]，"
                "以及 [美元链接](https://example.com/$a$b) 与 $x^2$。\n"
            )
            src.write_text(raw, encoding="utf-8")
            entry = _make_note_entry(
                "weekly/2026/2026W01",
                category="weekly",
                slug="2026W01",
                year="2026",
                zh_source=src,
            )
            _, normalized = ex.normalize_markdown_for_llm(
                raw,
                repo_root=root,
                source_file=src,
                entry=entry,
                lang="zh-cn",
                base_url=ex.DEFAULT_BASE_URL,
                source_routes={},
            )
            self.assertIn("E187 |关税战难解美国制造业困境", normalized)
            self.assertIn("[美元链接](https://example.com/$a$b)", normalized)
            self.assertIn("$x^2$", normalized)


class TestSplitDocumentToBudget(unittest.TestCase):
    def setUp(self) -> None:
        self.header = [
            "# Test Weekly",
            "",
            "> Source: https://example.com/weekly/2026/2026W49/",
            "> Date: 2026-11-30 | Category: Weekly | Language: zh-cn",
            "> Repository: https://github.com/example/repo/blob/master/w.md",
        ]

    def test_intact_document_not_split(self) -> None:
        body = ["## Section A", "", "Short paragraph here."]
        parts = ex.split_document_to_budget(self.header, body, max_words=100)
        self.assertEqual(len(parts), 1)
        self.assertIn("## Section A", parts[0])
        self.assertLessEqual(tc.count_word_units(parts[0]), 100)

    def test_h2_split_ignores_fenced_headings(self) -> None:
        body = [
            "## Section One",
            "",
            "```markdown",
            "## Fake Heading Inside Fence",
            "```",
            "",
            " ".join(f"alpha{i}" for i in range(25)),
            "",
            "## Section Two",
            "",
            " ".join(f"beta{i}" for i in range(25)),
        ]
        parts = ex.split_document_to_budget(self.header, body, max_words=55)
        self.assertEqual(len(parts), 2)
        for part in parts:
            self.assertLessEqual(tc.count_word_units(part), 55)
            self.assertIn("# Test Weekly", part)
            self.assertIn("> Source: https://example.com/", part)
        self.assertIn("## Fake Heading Inside Fence", parts[0])
        self.assertIn("## Section Two", parts[1])

    def test_cascades_h2_to_h3_to_h4_to_paragraphs_and_repeats_context(
        self,
    ) -> None:
        body = [
            "## Research",
            "",
            "### Robotics",
            "",
            "#### Paper Alpha",
            "",
            " ".join(f"p1w{i}" for i in range(20)),
            "",
            " ".join(f"p2w{i}" for i in range(20)),
            "",
            "#### Paper Beta",
            "",
            " ".join(f"p3w{i}" for i in range(20)),
            "",
            "### Vision",
            "",
            "#### Paper Gamma",
            "",
            " ".join(f"p4w{i}" for i in range(20)),
        ]
        max_words = 48
        parts = ex.split_document_to_budget(
            self.header, body, max_words=max_words
        )
        self.assertGreaterEqual(len(parts), 4)
        for part in parts:
            self.assertLessEqual(tc.count_word_units(part), max_words)
            self.assertIn("# Test Weekly", part)
            self.assertIn("## Research", part)

        # Verify Paper Alpha was split at paragraph level with full parent context.
        alpha_parts = [p for p in parts if "#### Paper Alpha" in p]
        self.assertEqual(len(alpha_parts), 2)
        for ap in alpha_parts:
            self.assertIn("### Robotics", ap)
        self.assertIn("p1w0", alpha_parts[0])
        self.assertIn("p2w0", alpha_parts[1])

        # Verify Paper Gamma carries Vision heading.
        gamma_parts = [p for p in parts if "#### Paper Gamma" in p]
        self.assertEqual(len(gamma_parts), 1)
        self.assertIn("### Vision", gamma_parts[0])

    def test_single_oversized_line_falls_back_to_token_split(self) -> None:
        giant_line = " ".join(f"tok{i}" for i in range(80))
        parts = ex.split_document_to_budget(
            self.header, [giant_line], max_words=45
        )
        self.assertGreaterEqual(len(parts), 3)
        for part in parts:
            self.assertLessEqual(tc.count_word_units(part), 45)
        joined = "\n".join(parts)
        self.assertIn("tok0", joined)
        self.assertIn("tok79", joined)

        # Also enforce budget on a zero-space comma-separated line.
        csv_line = ",".join(f"cell{i}" for i in range(80))
        csv_parts = ex.split_document_to_budget(
            self.header, [csv_line], max_words=45
        )
        self.assertGreaterEqual(len(csv_parts), 3)
        for part in csv_parts:
            self.assertLessEqual(tc.count_word_units(part), 45)

    def test_rejects_budget_not_exceeding_header(self) -> None:
        with self.assertRaises(ValueError):
            ex.split_document_to_budget(self.header, ["hello"], max_words=5)

    def test_preserves_code_fence_blockquote_fence_and_display_math(
        self,
    ) -> None:
        code_body = ["```python", *[f"val{i} = {i}" for i in range(40)], "```"]
        code_parts = ex.split_document_to_budget(
            self.header, code_body, max_words=45
        )
        self.assertGreaterEqual(len(code_parts), 3)
        for part in code_parts:
            self.assertLessEqual(tc.count_word_units(part), 45)
            fences = [ln for ln in part.splitlines() if ln.startswith("```")]
            self.assertEqual(fences, ["```python", "```"])

        bq_body = [
            "> ```python",
            *[f"> item{i} = {i}" for i in range(30)],
            "> ```",
        ]
        bq_parts = ex.split_document_to_budget(
            self.header, bq_body, max_words=45
        )
        self.assertGreaterEqual(len(bq_parts), 2)
        for part in bq_parts:
            self.assertLessEqual(tc.count_word_units(part), 45)
            fences = [ln for ln in part.splitlines() if ln.startswith("> ```")]
            self.assertEqual(fences, ["> ```python", "> ```"])

        math_body = [
            "$$",
            *[f"a_{i} + b_{i} = c_{i}" for i in range(40)],
            "$$",
        ]
        math_parts = ex.split_document_to_budget(
            self.header, math_body, max_words=45
        )
        self.assertGreaterEqual(len(math_parts), 3)
        for part in math_parts:
            self.assertLessEqual(tc.count_word_units(part), 45)
            delims = [ln for ln in part.splitlines() if ln.strip() == "$$"]
            self.assertEqual(delims, ["$$", "$$"])

    def test_preserves_oversized_heading_without_dropping(self) -> None:
        long_h2 = "## " + " ".join(f"headtok{i}" for i in range(35))
        body = [long_h2, "", "Body paragraph remains intact."]
        parts = ex.split_document_to_budget(self.header, body, max_words=40)
        self.assertGreaterEqual(len(parts), 2)
        for part in parts:
            self.assertLessEqual(tc.count_word_units(part), 40)
        joined = "\n".join(parts)
        self.assertIn("headtok0", joined)
        self.assertIn("headtok34", joined)
        self.assertIn("Body paragraph remains intact.", joined)


class TestPackersAndCLI(unittest.TestCase):
    def test_chronological_and_topic_packers_and_determinism(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _create_mini_repo(Path(tmp) / "repo")
            site_out = Path(tmp) / "site_out"
            exp_chrono_1 = Path(tmp) / "exp_chrono_1"
            exp_chrono_2 = Path(tmp) / "exp_chrono_2"
            exp_topic = Path(tmp) / "exp_topic"

            m_site = ex.export_site_llm_assets(
                repo_root=root,
                site_out=site_out,
                base_url="https://example.org/til/",
                max_words=1000,
                group_by="chronological",
            )
            self.assertEqual(m_site["schema_version"], 1)
            self.assertEqual(m_site["total_notes"], 3)
            self.assertEqual(m_site["total_articles"], 3)
            self.assertEqual(m_site["language"], "zh-cn")

            # Per-page index.md emitted for ZH notes and non-stub EN only.
            self.assertTrue(
                (
                    site_out / "machine-learning/20250311-demo-essay/index.md"
                ).is_file()
            )
            self.assertTrue(
                (
                    site_out
                    / "en/machine-learning/20250311-demo-essay/index.md"
                ).is_file()
            )
            self.assertTrue(
                (site_out / "weekly/2025/2025W10/index.md").is_file()
            )
            self.assertFalse(
                (site_out / "en/weekly/2025/2025W10/index.md").exists()
            )
            self.assertTrue(
                (site_out / "en/weekly/2026/2026W49/index.md").is_file()
            )

            # llms.txt & llms-index.md escape literal [ ] in titles.
            llms_txt = (site_out / "llms.txt").read_text(encoding="utf-8")
            llms_index = (site_out / "llms-index.md").read_text(
                encoding="utf-8"
            )
            self.assertIn(r"Demo \[Essay\] 深度解析", llms_txt)
            self.assertIn(r"机器人控制 \[v1\] 综述", llms_index)
            self.assertIn(
                "https://example.org/til/weekly/2026/2026W49/#",
                llms_index,
            )
            self.assertIn("exports/til-notebooklm-zh.zip", llms_txt)

            # Consecutive runs produce byte-identical ZIPs & identical SHA256.
            m1 = ex.export_local_pack(
                repo_root=root,
                exports_dir=exp_chrono_1,
                base_url="https://example.org/til/",
                max_words=1000,
                group_by="chronological",
            )
            m2 = ex.export_local_pack(
                repo_root=root,
                exports_dir=exp_chrono_2,
                base_url="https://example.org/til/",
                max_words=1000,
                group_by="chronological",
            )
            z1 = (exp_chrono_1 / ex.ZIP_FILENAME).read_bytes()
            z2 = (exp_chrono_2 / ex.ZIP_FILENAME).read_bytes()
            self.assertEqual(z1, z2)
            self.assertEqual(m1["zip_sha256"], m2["zip_sha256"])
            self.assertEqual(m1["zip_sha256"], hashlib.sha256(z1).hexdigest())
            self.assertEqual(m1["zip_bytes"], len(z1))

            # Verify ZIP entries are sorted, carry fixed timestamps, and valid JSON.
            with zipfile.ZipFile(exp_chrono_1 / ex.ZIP_FILENAME) as zf:
                names = zf.namelist()
                self.assertEqual(names, sorted(names))
                self.assertIn("README.txt", names)
                self.assertIn("manifest.json", names)
                self.assertIn("essays.md", names)
                for info in zf.infolist():
                    self.assertEqual(info.date_time, ex.ZIP_DATE_TIME)
                inner_manifest = json.loads(
                    zf.read("manifest.json").decode("utf-8")
                )
                self.assertEqual(
                    inner_manifest["total_shards"], m1["total_shards"]
                )

            disk_manifest = json.loads(
                (exp_chrono_1 / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(disk_manifest["zip_sha256"], m1["zip_sha256"])
            self.assertEqual(disk_manifest["zip_bytes"], len(z1))
            for shard_meta in disk_manifest["shards"]:
                self.assertIn("sha256", shard_meta)
                self.assertIn("bytes", shard_meta)
                self.assertIn("date_range", shard_meta)
                self.assertLessEqual(shard_meta["word_units"], 1000)

            # Verify --group-by topic slices H4 bodies with provenance & subheadings.
            m_topic = ex.export_local_pack(
                repo_root=root,
                exports_dir=exp_topic,
                base_url="https://example.org/til/",
                max_words=1000,
                group_by="topic",
            )
            self.assertEqual(m_topic["group_by"], "topic")
            robotics_shard = (
                exp_topic / "shards/topics/robotics.md"
            ).read_text(encoding="utf-8")
            self.assertIn("# 机器人", robotics_shard)
            self.assertIn(
                "> Source: https://example.org/til/weekly/2025/2025W10/#",
                robotics_shard,
            )
            self.assertIn("##### 实现细节", robotics_shard)
            self.assertIn("#### Fenced Heading Must Not Split", robotics_shard)
            self.assertTrue(
                (exp_topic / "shards/topics/special-topics.md").is_file()
            )
            self.assertTrue((exp_topic / "shards/essays.md").is_file())

            # Re-exporting over an existing --exports-dir atomically replaces stale files.
            stale = exp_topic / "shards/stale.md"
            stale.write_text("stale", encoding="utf-8")
            ex.export_local_pack(
                repo_root=root,
                exports_dir=exp_topic,
                base_url="https://example.org/til/",
                max_words=1000,
                group_by="chronological",
            )
            self.assertFalse(stale.exists())
            self.assertFalse((exp_topic / "shards/topics").exists())
            self.assertTrue((exp_topic / "shards/essays.md").is_file())

    def test_cli_smoke_and_error_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _create_mini_repo(Path(tmp) / "repo")
            out_dir = Path(tmp) / "cli_exports"

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                rc = ex.main(
                    [
                        "--root",
                        str(root),
                        "--exports-dir",
                        str(out_dir),
                        "--group-by",
                        "chronological",
                        "--max-words",
                        "1000",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("[EXPORT] OK", stdout.getvalue())
            self.assertTrue((out_dir / "manifest.json").is_file())

            # --max-words below minimum is rejected by argparse.
            stderr = io.StringIO()
            with (
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as ctx,
            ):
                ex.main(
                    [
                        "--root",
                        str(root),
                        "--exports-dir",
                        str(out_dir),
                        "--max-words",
                        "500",
                    ]
                )
            self.assertEqual(ctx.exception.code, 2)

            # Symlinked output directory is rejected with non-zero exit.
            sym_out = Path(tmp) / "sym_exports"
            sym_out.symlink_to(out_dir)
            stderr2 = io.StringIO()
            with redirect_stderr(stderr2):
                rc_sym = ex.main(
                    [
                        "--root",
                        str(root),
                        "--exports-dir",
                        str(sym_out),
                    ]
                )
            self.assertEqual(rc_sym, 1)
            self.assertIn("symlink", stderr2.getvalue().lower())

            # Symlinked --site-out directory is also rejected.
            stderr3 = io.StringIO()
            with redirect_stderr(stderr3):
                rc_site_sym = ex.main(
                    [
                        "--root",
                        str(root),
                        "--site-out",
                        str(sym_out),
                    ]
                )
            self.assertEqual(rc_site_sym, 1)
            self.assertIn("symlink", stderr3.getvalue().lower())

            # Destructive output paths targeting repo_root, ancestors, or
            # tracked/protected directories are rejected and leave root intact.
            (root / "site").mkdir(exist_ok=True)
            for flag, bad_target in (
                ("--exports-dir", root),
                ("--exports-dir", root / "site" / ".."),
                ("--exports-dir", root.parent),
                ("--exports-dir", root / "site"),
                ("--exports-dir", root / "weekly"),
                ("--exports-dir", root / ".git"),
                ("--site-out", root),
                ("--site-out", root / "site"),
                ("--site-out", root / "machine-learning"),
            ):
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc_bad = ex.main(
                        [
                            "--root",
                            str(root),
                            flag,
                            str(bad_target),
                        ]
                    )
                self.assertEqual(
                    rc_bad, 1, f"Expected failure for {flag} {bad_target}"
                )
                self.assertTrue((root / "LICENSE").is_file())
                self.assertFalse((root / "llms.txt").exists())

            # Allowed in-repo targets (exports/ and site/public) succeed and
            # preserve non-0700 directory permissions on exports/.
            in_repo_exports = root / "exports"
            with redirect_stdout(io.StringIO()):
                rc_ok = ex.main(
                    [
                        "--root",
                        str(root),
                        "--exports-dir",
                        str(in_repo_exports),
                        "--max-words",
                        "1000",
                    ]
                )
            self.assertEqual(rc_ok, 0)
            self.assertEqual(
                stat.S_IMODE(in_repo_exports.stat().st_mode),
                0o755,
            )
            in_repo_site = root / "site" / "public"
            with redirect_stdout(io.StringIO()):
                rc_site_ok = ex.main(
                    [
                        "--root",
                        str(root),
                        "--site-out",
                        str(in_repo_site),
                        "--max-words",
                        "1000",
                    ]
                )
            self.assertEqual(rc_site_ok, 0)
            self.assertTrue((in_repo_site / "llms.txt").is_file())

    def test_oversized_weekly_topic_and_essays_sub_sharding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "big_repo"
            root.mkdir()

            # Two topic essays totaling > 1000 word-units to trigger essays-partK.
            for idx in (1, 2):
                edir = root / "robotics" / f"2026010{idx}-essay-{idx}"
                edir.mkdir(parents=True)
                body = " ".join(f"essay{idx}w{j}" for j in range(650))
                (edir / "README.zh-CN.md").write_text(
                    f"# Essay {idx}\n\n{body}\n", encoding="utf-8"
                )

            # One oversized weekly (> 1000 word-units) with oversized H2 (> 1000)
            # requiring H2 -> H3 split and sub-sharded topic output.
            wdir = root / "weekly" / "2026" / "2026W49"
            wdir.mkdir(parents=True)
            sec_a = " ".join(f"rob{j}" for j in range(600))
            sec_b = " ".join(f"rob2w{j}" for j in range(600))
            sec_c = " ".join(f"llm{j}" for j in range(550))
            (wdir / "README.zh-CN.md").write_text(
                "# 2026 年第 49 周技术阅读汇总\n\n"
                "## 学术研究\n\n"
                "### 机器人\n\n"
                "#### 机器人论文一\n\n"
                f"{sec_a}\n\n"
                "#### 机器人论文二\n\n"
                f"{sec_b}\n\n"
                "### 语言模型\n\n"
                "#### 大模型论文一\n\n"
                f"{sec_c}\n",
                encoding="utf-8",
            )

            chrono_out = Path(tmp) / "chrono_out"
            m_chrono = ex.export_local_pack(
                repo_root=root,
                exports_dir=chrono_out,
                max_words=1000,
                group_by="chronological",
            )
            chrono_paths = [s["path"] for s in m_chrono["shards"]]  # type: ignore[index]
            self.assertTrue(any("2026W49-part1.md" in p for p in chrono_paths))
            self.assertTrue(any("2026W49-part2.md" in p for p in chrono_paths))
            self.assertIn("essays-part1.md", chrono_paths)
            self.assertIn("essays-part2.md", chrono_paths)
            for s in m_chrono["shards"]:  # type: ignore[index]
                self.assertLessEqual(s["word_units"], 1000)

            topic_out = Path(tmp) / "topic_out"
            m_topic = ex.export_local_pack(
                repo_root=root,
                exports_dir=topic_out,
                max_words=1000,
                group_by="topic",
            )
            topic_paths = [s["path"] for s in m_topic["shards"]]  # type: ignore[index]
            self.assertIn("topics/robotics/part-01.md", topic_paths)
            self.assertIn("topics/robotics/part-02.md", topic_paths)
            self.assertIn("topics/llm.md", topic_paths)
            self.assertIn("essays-part1.md", topic_paths)
            self.assertIn("essays-part2.md", topic_paths)
            for s in m_topic["shards"]:  # type: ignore[index]
                self.assertLessEqual(s["word_units"], 1000)

    def test_rejects_symlinked_zip_and_manifest_in_site_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _create_mini_repo(Path(tmp) / "repo")
            victim_zip = Path(tmp) / "victim.zip"
            victim_man = Path(tmp) / "victim.json"
            victim_zip.write_bytes(b"KEEP_ZIP")
            victim_man.write_text("KEEP_MANIFEST", encoding="utf-8")

            site_out_zip = Path(tmp) / "site_zip"
            (site_out_zip / "exports").mkdir(parents=True)
            (site_out_zip / "exports" / ex.ZIP_FILENAME).symlink_to(victim_zip)
            with self.assertRaises(ValueError):
                ex.export_site_llm_assets(
                    repo_root=root, site_out=site_out_zip, max_words=1000
                )
            self.assertEqual(victim_zip.read_bytes(), b"KEEP_ZIP")

            site_out_man = Path(tmp) / "site_man"
            (site_out_man / "exports").mkdir(parents=True)
            (site_out_man / "exports" / "manifest.json").symlink_to(victim_man)
            with self.assertRaises(ValueError):
                ex.export_site_llm_assets(
                    repo_root=root, site_out=site_out_man, max_words=1000
                )
            self.assertEqual(
                victim_man.read_text(encoding="utf-8"), "KEEP_MANIFEST"
            )

    def test_topic_slug_robotics_part1_never_collides_with_sharded_robotics(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            wdir = root / "weekly" / "2026" / "2026W01"
            wdir.mkdir(parents=True)
            big_a = " ".join(f"robA{i}" for i in range(600))
            big_b = " ".join(f"robB{i}" for i in range(600))
            (wdir / "README.zh-CN.md").write_text(
                "# 2026W01\n\n## 学术研究\n\n### 机器人\n\n"
                f"#### Rob1\n\n{big_a}\n\n#### Rob2\n\n{big_b}\n\n"
                "### robotics-part1\n\n#### Literal Part1 Topic\n\n"
                "Unique literal topic body.\n",
                encoding="utf-8",
            )
            out = Path(tmp) / "out"
            manifest = ex.export_local_pack(
                repo_root=root,
                exports_dir=out,
                max_words=1000,
                group_by="topic",
            )
            paths = [s["path"] for s in manifest["shards"]]  # type: ignore[index]
            self.assertEqual(len(paths), len(set(paths)))
            self.assertIn("topics/robotics/part-01.md", paths)
            self.assertIn("topics/robotics/part-02.md", paths)
            self.assertIn("topics/robotics-part1.md", paths)
            self.assertIn(
                "robA0",
                (out / "shards/topics/robotics/part-01.md").read_text(
                    encoding="utf-8"
                ),
            )
            self.assertIn(
                "Unique literal topic body.",
                (out / "shards/topics/robotics-part1.md").read_text(
                    encoding="utf-8"
                ),
            )

    def test_pack_readme_adapts_to_group_shard_count_and_word_cap(
        self,
    ) -> None:
        small_topic = ex._build_pack_readme(
            base_url="https://example.com/",
            group_by="topic",
            max_words=300_000,
            max_shard_words=120_000,
            total_notes=10,
            total_articles=100,
            total_shards=12,
        )
        self.assertIn(
            "all 12 shards fit within a single 50-source", small_topic
        )
        self.assertIn("selected topics/ files", small_topic)
        self.assertIn(
            "Conservative word-unit estimate stays below NotebookLM's 500,000-word",
            small_topic,
        )
        self.assertIn("conservative Unicode word-units / shard", small_topic)

        oversized = ex._build_pack_readme(
            base_url="https://example.com/",
            group_by="chronological",
            max_words=600_000,
            max_shard_words=550_000,
            total_notes=102,
            total_articles=6026,
            total_shards=64,
        )
        self.assertIn("64 shards, exceeding a single 50-source", oversized)
        self.assertIn("550,000 word-units, exceeding NotebookLM's", oversized)
        self.assertNotIn("fit within a single 50-source", oversized)

    def test_case_insensitive_protected_paths_and_unowned_exports_dir(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _create_mini_repo(Path(tmp) / "repo")
            (root / "site" / "layouts").mkdir(parents=True)
            (root / "site" / "assets").mkdir(parents=True)
            (root / "site" / "hugo.toml").write_text("", encoding="utf-8")

            for bad in (
                root / "site" / "Layouts",
                root / "site" / "Layouts" / "sub",
                root / "site" / "Assets" / "css",
                root / "site" / "hugo.toml" / "sub",
                root / "Site",
                root / "Weekly",
            ):
                with self.assertRaises(ValueError, msg=str(bad)):
                    ex.export_local_pack(
                        repo_root=root, exports_dir=bad, max_words=1000
                    )

            # On case-insensitive filesystems, mixed-case repo ancestor must fail.
            mixed_repo = root.parent / "Repo"
            if mixed_repo.exists() and mixed_repo.samefile(root):
                with self.assertRaises(ValueError):
                    ex.export_local_pack(
                        repo_root=root,
                        exports_dir=mixed_repo / "weekly",
                        max_words=1000,
                    )

            # Non-empty arbitrary external dir is rejected without data loss.
            user_dir = Path(tmp) / "some-user-dir"
            user_dir.mkdir()
            (user_dir / "notes.txt").write_text("precious", encoding="utf-8")
            with self.assertRaises(ValueError):
                ex.export_local_pack(
                    repo_root=root, exports_dir=user_dir, max_words=1000
                )
            self.assertEqual(
                (user_dir / "notes.txt").read_text(encoding="utf-8"),
                "precious",
            )

            # Forged manifest.json + shards/ with wrong schema is rejected.
            forged = Path(tmp) / "forged"
            (forged / "shards").mkdir(parents=True)
            (forged / "manifest.json").write_text(
                '{"name": "pwa"}', encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                ex.export_local_pack(
                    repo_root=root, exports_dir=forged, max_words=1000
                )

            # Empty existing dir and valid prior export dir both succeed.
            empty_dir = Path(tmp) / "empty-out"
            empty_dir.mkdir()
            ex.export_local_pack(
                repo_root=root, exports_dir=empty_dir, max_words=1000
            )
            self.assertTrue((empty_dir / "manifest.json").is_file())
            ex.export_local_pack(
                repo_root=root, exports_dir=empty_dir, max_words=1000
            )

            # Additive --site-out still allows existing non-empty site output.
            site_out = root / "site" / "public"
            site_out.mkdir(parents=True)
            (site_out / "index.html").write_text("<html/>", encoding="utf-8")
            ex.export_site_llm_assets(
                repo_root=root, site_out=site_out, max_words=1000
            )
            self.assertTrue((site_out / "index.html").is_file())
            self.assertTrue((site_out / "llms.txt").is_file())

    def test_display_math_closing_lines_and_diff_fences_preserved(
        self,
    ) -> None:
        header = ["# Math And Fence Test"]
        body = [
            "$$",
            "a",
            "-b$$",
            "",
            "$$",
            "a",
            "- b$$",
            "",
            "$$",
            "a",
            "+ b$$",
            "",
            "$$",
            "a",
            "* b$$",
            "",
            "$$",
            "a",
            "1. b$$",
            "",
            "$$",
            "a",
            "  - b$$",
            "",
            "$$",
            "x",
            "> 0$$",
            "",
            "> $$",
            "> a",
            "> - b$$",
            "",
            "> $$",
            "> x",
            "> > 0$$",
            "",
            "- $$a",
            "  b",
            "  $$",
            "",
            "```diff",
            "-```",
            "+```",
            "> ```",
            "    ```",
            "```",
        ]
        parts = ex.split_document_to_budget(header, body, max_words=18)
        joined = "\n".join(parts)
        for expected in (
            "-b",
            "- b",
            "+ b",
            "* b",
            "1. b",
            "  - b",
            "> 0",
            "> - b",
            "> > 0",
            "- $$",
            "-```",
            "+```",
            "> ```",
            "    ```",
        ):
            self.assertIn(expected, joined)
        for p in parts:
            self.assertLessEqual(tc.count_word_units(p), 18)

    def test_split_topic_article_preserves_source_on_all_parts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            wdir = root / "weekly" / "2026" / "2026W05"
            wdir.mkdir(parents=True)
            big_body = "\n\n".join(
                f"Paragraph {i}: "
                + " ".join(f"tok{i}w{j}" for j in range(180))
                for i in range(8)
            )
            (wdir / "README.zh-CN.md").write_text(
                "# 2026W05\n\n"
                "## 专题\n\n"
                "### Standalone Brief\n\n"
                "Standalone special topic body.\n\n"
                "## 学术研究\n\n"
                "### 机器人\n\n"
                "#### Giant Robotics Paper\n\n"
                f"{big_body}\n",
                encoding="utf-8",
            )
            out = Path(tmp) / "topic_out"
            m = ex.export_local_pack(
                repo_root=root,
                exports_dir=out,
                base_url="https://example.org/til/",
                max_words=1000,
                group_by="topic",
            )
            rob_parts = sorted((out / "shards/topics/robotics").glob("*.md"))
            self.assertGreaterEqual(len(rob_parts), 2)
            expected_src = (
                "> Source: https://example.org/til/weekly/2026/2026W05/"
                "#giant-robotics-paper (2026-01-26)"
            )
            for p in rob_parts:
                text = p.read_text(encoding="utf-8")
                self.assertEqual(text.count(expected_src), 1, p.name)
                self.assertIn("#### Giant Robotics Paper", text)
                self.assertLessEqual(tc.count_word_units(text), 1000)

            # Standalone H3 is included in special-topics and avoids stutter.
            special = (out / "shards/topics/special-topics.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("### Standalone Brief", special)
            self.assertIn("Standalone special topic body.", special)
            idx = (out / "llms-index.md").read_text(encoding="utf-8")
            self.assertIn("- [专题] [Standalone Brief](", idx)
            self.assertEqual(m["total_articles"], 2)

    def test_topic_export_preserves_unheaded_spans_and_colliding_anchors(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            wdir = root / "weekly" / "2025" / "2025W21"
            wdir.mkdir(parents=True)
            (wdir / "README.zh-CN.md").write_text(
                "# 2025W21\n\n"
                "by @corenel\n\n"
                "Weekly boilerplate intro.\n\n"
                "## 推荐\n\n"
                "- [E14](https://example.org/e14)\n\n"
                "## 有趣的事与物\n\n"
                "### 播客与视频\n\n"
                "Container intro notes.\n\n"
                "#### Episode One\n\n"
                "Episode body.\n\n"
                "## 摘录\n\n"
                "[No docs, no bugs](https://example.org/no-docs)\n\n"
                "> If your library doesn't have any documentation.\n\n"
                "## 学术研究\n\n"
                "### 语言模型\n\n"
                "#### Model\n\n"
                "First model body.\n\n"
                "#### Model\n\n"
                "Second model body.\n\n"
                "#### Model-1\n\n"
                "Explicit dash-one body.\n",
                encoding="utf-8",
            )
            out = Path(tmp) / "topic_out"
            m = ex.export_local_pack(
                repo_root=root,
                exports_dir=out,
                base_url="https://example.org/til/",
                max_words=10_000,
                group_by="topic",
            )
            # Only standard articles count toward total_articles / llms-index.
            self.assertEqual(m["total_articles"], 4)
            idx = (out / "llms-index.md").read_text(encoding="utf-8")
            self.assertNotIn("[摘录]", idx)
            self.assertNotIn("[推荐]", idx)

            excerpts = (out / "shards/topics/excerpts.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("No docs, no bugs", excerpts)
            self.assertIn("## 摘录", excerpts)

            special = (out / "shards/topics/special-topics.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("https://example.org/e14", special)
            self.assertNotIn("Weekly boilerplate intro.", special)

            podcasts = (out / "shards/topics/podcasts-videos.md").read_text(
                encoding="utf-8"
            )
            self.assertIn("Container intro notes.", podcasts)
            self.assertIn("Episode body.", podcasts)

            llm = (out / "shards/topics/llm.md").read_text(encoding="utf-8")
            self.assertIn("First model body.", llm)
            self.assertIn("Second model body.", llm)
            self.assertIn("Explicit dash-one body.", llm)
            self.assertIn("#model (2025-05-19)", llm)
            self.assertIn("#model-1 (2025-05-19)", llm)
            self.assertIn("#model-1-1 (2025-05-19)", llm)
            self.assertIn("> Source: https://example.org/til/topics/llm/", llm)
            self.assertIn(
                "> Source: https://example.org/til/weekly/", excerpts
            )
            self.assertNotIn("/topics/excerpts/", excerpts)

    def test_export_only_topic_bucket_links_to_weekly_not_missing_topic(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            wdir = root / "weekly" / "2026" / "2026W01"
            wdir.mkdir(parents=True)
            (wdir / "README.zh-CN.md").write_text(
                "# 2026W01\n\n## 摘录\n\n仅有一段未分段摘录。\n",
                encoding="utf-8",
            )
            out = Path(tmp) / "topic_only"
            ex.export_local_pack(
                repo_root=root,
                exports_dir=out,
                base_url="https://example.org/til/",
                max_words=10_000,
                group_by="topic",
            )
            excerpts = (out / "shards/topics/excerpts.md").read_text(
                encoding="utf-8"
            )
            self.assertIn(
                "> Source: https://example.org/til/weekly/", excerpts
            )
            self.assertNotIn(
                "https://example.org/til/topics/excerpts/", excerpts
            )
            self.assertIn(
                "> Topic: 文章与简报摘录 (excerpts) | Articles: 0", excerpts
            )

    def test_local_pack_preserves_unowned_old_backup_sibling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _create_mini_repo(Path(tmp) / "repo")
            area = Path(tmp) / "area"
            area.mkdir()
            dst = area / "exports"

            old_dated = area / ".exports.old.20251208"
            old_dated.mkdir()
            (old_dated / "important.txt").write_text("KEEP", encoding="utf-8")
            old_pid = area / f".exports.old.{os.getpid()}"
            old_pid.mkdir()
            (old_pid / "pid.txt").write_text("PID_KEEP", encoding="utf-8")

            # Missing exports/ -> creates exports/ and preserves both siblings.
            ex.export_local_pack(
                repo_root=root, exports_dir=dst, max_words=1000
            )
            self.assertEqual(
                (old_dated / "important.txt").read_text(encoding="utf-8"),
                "KEEP",
            )
            self.assertEqual(
                (old_pid / "pid.txt").read_text(encoding="utf-8"), "PID_KEEP"
            )

            # Owned exports/ re-export -> preserves both siblings.
            ex.export_local_pack(
                repo_root=root, exports_dir=dst, max_words=1000
            )
            self.assertEqual(
                (old_dated / "important.txt").read_text(encoding="utf-8"),
                "KEEP",
            )
            self.assertEqual(
                (old_pid / "pid.txt").read_text(encoding="utf-8"), "PID_KEEP"
            )

            # Empty exports/ -> preserves unowned sibling.
            area2 = Path(tmp) / "area2"
            (area2 / "exports").mkdir(parents=True)
            old2 = area2 / ".exports.old.20251208"
            old2.mkdir()
            (old2 / "important.txt").write_text("KEEP2", encoding="utf-8")
            ex.export_local_pack(
                repo_root=root, exports_dir=area2 / "exports", max_words=1000
            )
            self.assertEqual(
                (old2 / "important.txt").read_text(encoding="utf-8"), "KEEP2"
            )

    def test_fragment_only_links_rewritten_to_canonical_page_anchor(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            wdir = root / "weekly" / "2025" / "2025W19"
            wdir.mkdir(parents=True)
            (wdir / "README.zh-CN.md").write_text(
                "# 2025W19\n\n"
                "## 推荐阅读\n\n"
                '- [编译与链接](#编译与链接 "导读")\n'
                "- 保留行内代码 `[code](#编译与链接)` 不变。\n\n"
                "## 有趣的事与物\n\n"
                "### 软件与开发\n\n"
                "#### 编译与链接\n\n"
                "详细内容。\n",
                encoding="utf-8",
            )
            out = Path(tmp) / "topic_out"
            ex.export_local_pack(
                repo_root=root,
                exports_dir=out,
                base_url="https://example.org/til/",
                max_words=10_000,
                group_by="topic",
            )
            special = (out / "shards/topics/special-topics.md").read_text(
                encoding="utf-8"
            )
            self.assertIn(
                "[编译与链接](https://example.org/til/weekly/2025/2025W19/"
                '#编译与链接 "导读")',
                special,
            )
            self.assertIn("`[code](#编译与链接)`", special)
            self.assertNotIn("[编译与链接](#编译与链接", special)

    def test_empty_and_stub_only_corpus_rejected_preserving_exports(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            good_repo = _create_mini_repo(Path(tmp) / "good")
            out = Path(tmp) / "exports"
            before = ex.export_local_pack(
                repo_root=good_repo, exports_dir=out, max_words=1000
            )

            empty_repo = Path(tmp) / "empty"
            empty_repo.mkdir()
            stub_repo = Path(tmp) / "stub_only"
            stub_dir = stub_repo / "robotics" / "20260101-stub"
            stub_dir.mkdir(parents=True)
            (stub_dir / "README.md").write_text(
                "# Stub\n\n> No translation available yet.\n",
                encoding="utf-8",
            )

            for bad_repo in (empty_repo, stub_repo):
                with self.assertRaisesRegex(
                    ValueError, "No publishable notes"
                ):
                    ex.export_local_pack(
                        repo_root=bad_repo, exports_dir=out, max_words=1000
                    )
                with self.assertRaisesRegex(
                    ValueError, "No publishable notes"
                ):
                    ex.export_site_llm_assets(
                        repo_root=bad_repo,
                        site_out=Path(tmp) / "site_out",
                        max_words=1000,
                    )

            after = json.loads((out / "manifest.json").read_text("utf-8"))
            self.assertEqual(after["total_notes"], before["total_notes"])
            self.assertEqual(after["zip_sha256"], before["zip_sha256"])

    def test_local_vs_site_catalog_links_and_topic_article_counts(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _create_mini_repo(Path(tmp) / "repo")
            site_out = Path(tmp) / "site_out"
            local_out = Path(tmp) / "local_out"

            m_site = ex.export_site_llm_assets(
                repo_root=root,
                site_out=site_out,
                base_url="https://example.org/til/",
                max_words=1000,
                group_by="chronological",
            )
            m_local = ex.export_local_pack(
                repo_root=root,
                exports_dir=local_out,
                base_url="https://example.org/til/",
                max_words=1000,
                group_by="chronological",
            )
            self.assertEqual(m_site["zip_sha256"], m_local["zip_sha256"])

            site_txt = (site_out / "llms.txt").read_text("utf-8")
            site_idx = (site_out / "llms-index.md").read_text("utf-8")
            self.assertIn("](https://example.org/til/llms-index.md)", site_txt)
            self.assertIn(
                f"](https://example.org/til/exports/{ex.ZIP_FILENAME})",
                site_txt,
            )
            self.assertIn(
                "](https://example.org/til/exports/manifest.json)", site_txt
            )
            self.assertIn(
                "Overview: https://example.org/til/llms.txt", site_idx
            )

            local_txt = (local_out / "llms.txt").read_text("utf-8")
            local_idx = (local_out / "llms-index.md").read_text("utf-8")
            self.assertIn("](llms-index.md)", local_txt)
            self.assertIn(f"]({ex.ZIP_FILENAME})", local_txt)
            self.assertIn("](manifest.json)", local_txt)
            self.assertNotIn(
                f"https://example.org/til/exports/{ex.ZIP_FILENAME}",
                local_txt,
            )
            self.assertNotIn(
                "https://example.org/til/exports/manifest.json", local_txt
            )
            self.assertIn("](https://example.org/til/index.xml)", local_txt)
            self.assertIn("Overview: llms.txt", local_idx)

            # Verify topic shard Articles: counts headed articles only.
            wdir = root / "weekly" / "2025" / "2025W10"
            (wdir / "README.zh-CN.md").write_text(
                "# 2025W10\n\n"
                "## 有趣的事与物\n\n"
                "### 播客与视频\n\n"
                "Unheaded container intro.\n\n"
                "#### Episode One\n\n"
                "Body.\n\n"
                "## 摘录\n\n"
                "Unheaded excerpt.\n",
                encoding="utf-8",
            )
            topic_out = Path(tmp) / "topic_out"
            ex.export_local_pack(
                repo_root=root,
                exports_dir=topic_out,
                base_url="https://example.org/til/",
                max_words=10_000,
                group_by="topic",
            )
            pod = (topic_out / "shards/topics/podcasts-videos.md").read_text(
                "utf-8"
            )
            exc = (topic_out / "shards/topics/excerpts.md").read_text("utf-8")
            self.assertIn(
                "> Topic: 播客与视频 (podcasts-videos) | Articles: 1", pod
            )
            self.assertIn(
                "> Topic: 文章与简报摘录 (excerpts) | Articles: 0", exc
            )

    def test_export_local_pack_rejects_bad_dates_and_week_year_safely(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            good = _create_mini_repo(Path(tmp) / "good")
            # ISO-boundary weekly and EN-only stub with invalid date both pass.
            iso_dir = good / "weekly" / "2026" / "2026W01"
            iso_dir.mkdir(parents=True)
            (iso_dir / "README.zh-CN.md").write_text(
                "# 2026W01\n\nISO boundary week.\n", encoding="utf-8"
            )
            stub_dir = good / "robotics" / "20260230-example"
            stub_dir.mkdir(parents=True)
            (stub_dir / "README.md").write_text(
                "# Stub\n\n> No translation available yet.\n",
                encoding="utf-8",
            )
            out = Path(tmp) / "exports"
            before = ex.export_local_pack(
                repo_root=good, exports_dir=out, max_words=1000
            )

            cases = [
                (
                    "mismatch",
                    "weekly/2025/2026W01",
                    "Weekly folder year mismatch for weekly/2025/2026W01",
                ),
                (
                    "bad_week",
                    "weekly/2025/2025W54",
                    "Could not derive date for weekly/2025/2025W54",
                ),
                (
                    "bad_date",
                    "robotics/20260230-foo",
                    "Could not derive date for robotics/20260230-foo",
                ),
            ]
            for name, rel, pattern in cases:
                bad = _create_mini_repo(Path(tmp) / name)
                d = bad / rel
                d.mkdir(parents=True)
                (d / "README.zh-CN.md").write_text(
                    "# Bad\n\nBody.\n", encoding="utf-8"
                )
                with self.assertRaisesRegex(ValueError, pattern):
                    ex.export_local_pack(
                        repo_root=bad, exports_dir=out, max_words=1000
                    )

            after = json.loads((out / "manifest.json").read_text("utf-8"))
            self.assertEqual(after["zip_sha256"], before["zip_sha256"])

    def test_pack_lines_and_split_preserve_fenced_code_indentation(
        self,
    ) -> None:
        # Top-level fenced Python line preserves 4-space indent on all chunks.
        top = ex._pack_lines(
            ["    alpha beta gamma delta epsilon"], 2, "", True
        )
        flat_top = [ln for grp in top for ln in grp]
        self.assertGreater(len(flat_top), 1)
        self.assertTrue(all(ln.startswith("    ") for ln in flat_top))

        # Blockquote fenced line preserves container prefix + inner indent.
        bq = ex._pack_lines(
            [">     alpha beta gamma delta epsilon"], 2, "> ", True
        )
        flat_bq = [ln for grp in bq for ln in grp]
        self.assertGreater(len(flat_bq), 1)
        self.assertTrue(all(ln.startswith(">     ") for ln in flat_bq))

        # Lazy continuation not starting with pfx must not double-add indent.
        lazy = ex._pack_lines(
            ["  alpha beta gamma delta epsilon"], 2, "    ", True
        )
        flat_lazy = [ln for grp in lazy for ln in grp]
        self.assertGreater(len(flat_lazy), 1)
        self.assertTrue(
            all(
                ln.startswith("    ") and not ln.startswith("      ")
                for ln in flat_lazy
            )
        )

        # Prose splits (keep_ind=False) remain stripped as before.
        prose = ex._pack_lines(
            ["    alpha beta gamma delta epsilon"], 2, "", False
        )
        flat_prose = [ln for grp in prose for ln in grp]
        self.assertGreater(len(flat_prose), 1)
        self.assertTrue(all(not ln.startswith(" ") for ln in flat_prose))

        # End-to-end split_document_to_budget preserves fenced Python indent
        # and keeps indented inner fence tokens off column 0, while leaving
        # prose and display math splits untouched.
        body_lines = [
            "    " + " ".join(f"prose{i}" for i in range(40)),
            "",
            "```python",
            "    " + " ".join(f"var_{i}" for i in range(40)),
            "```",
            "",
            "````markdown",
            "    " + " ".join(f"tok{i}" for i in range(25)) + " ``` inner",
            "````",
            "",
            "$$",
            "    " + " + ".join(f"x_{i}" for i in range(40)),
            "$$",
        ]
        parts = ex.split_document_to_budget(
            ["# Code Split"], body_lines, max_words=30
        )
        self.assertGreater(len(parts), 3)
        saw_py = False
        saw_inner_fence = False
        saw_math = False
        for part in parts:
            self.assertLessEqual(tc.count_word_units(part), 30)
            in_py = False
            in_md = False
            in_math = False
            for ln in part.splitlines():
                if ln == "```python":
                    in_py = True
                    continue
                if ln == "````markdown":
                    in_md = True
                    continue
                if ln == "$$":
                    in_math = not in_math
                    continue
                if in_py and ln == "```":
                    in_py = False
                    continue
                if in_md and ln == "````":
                    in_md = False
                    continue
                if in_py and ln.strip():
                    saw_py = True
                    self.assertTrue(
                        ln.startswith("    "),
                        f"Lost Python indentation: {ln!r}",
                    )
                if in_md and "```" in ln:
                    saw_inner_fence = True
                    self.assertTrue(
                        ln.startswith("    "),
                        f"Inner fence dropped to col 0: {ln!r}",
                    )
                if in_math and ln.strip():
                    saw_math = True
                    self.assertFalse(ln.startswith(" "))
                if "prose0" in ln:
                    self.assertFalse(ln.startswith(" "))
        self.assertTrue(saw_py and saw_inner_fence and saw_math)


if __name__ == "__main__":
    unittest.main()
