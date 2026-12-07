"""Unit tests for wikilink utilities and Outline-style TOC generation."""

from __future__ import annotations

import importlib
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

agg = importlib.import_module("aggregate_wikilinks")
toc_gen = importlib.import_module("generate_outline_style_toc")
repl = importlib.import_module("replace_wikilinks_with_urls")


class TestAggregateWikilinks(unittest.TestCase):
    def test_ignores_fenced_and_inline_code(self) -> None:
        md = (
            "Real link [[Alpha]] and [[Beta|Alias]] and [[#LocalHeading]].\n"
            "Code alias [[Parser|Use `parse()`]].\n"
            "Inline code `[[InlineIgnored]]` and ``[[DoubleTick]]``.\n"
            "Straddling [[StraddleA `bar]]` and `[[StraddleB` bar]].\n"
            "```markdown\n"
            "[[FenceIgnored]]\n"
            "```\n"
            "~~~text\n"
            "~~~ ~\n"
            "[[TildeFenceIgnored]]\n"
            "~~~\n"
            "After fence [[Gamma#Section]].\n"
        )
        links = agg.extract_wiki_links_from_text(md)
        self.assertEqual(links, ["Alpha", "Beta", "Parser", "Gamma"])

    def test_vault_index_exact_stem_no_glob_injection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "note1.md").write_text("One\n", encoding="utf-8")
            (vault / "note2.md").write_text("Two\n", encoding="utf-8")
            (vault / "a[1].md").write_text("Literal\n", encoding="utf-8")

            index = agg.VaultIndex(vault)
            # Glob metacharacters must not match arbitrary files.
            self.assertIsNone(index.find("note*"))
            self.assertIsNone(index.find("note?"))
            # Exact stem with bracket characters matches only itself.
            self.assertEqual(index.find("a[1]"), vault / "a[1].md")

    def test_empty_links_truncates_existing_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            vault.mkdir()
            src = root / "input.md"
            out = root / "out.md"
            src.write_text(
                "No links here, only `[[CodeOnly]]`.\n", encoding="utf-8"
            )
            out.write_text("STALE CONTENT MUST BE CLEARED\n", encoding="utf-8")

            agg.main(
                [
                    "--input-file",
                    str(src),
                    "--vault-dir",
                    str(vault),
                    "--output-file",
                    str(out),
                ]
            )
            self.assertEqual(out.read_text(encoding="utf-8"), "")

    def test_unreadable_non_utf8_input_preserves_existing_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            vault.mkdir()
            src = root / "bad.md"
            out = root / "out.md"
            src.write_bytes(b"\xff\xfe invalid utf-8")
            out.write_text("KEEP EXISTING CONTENT\n", encoding="utf-8")

            with self.assertRaises(SystemExit) as ctx:
                agg.main(
                    [
                        "--input-file",
                        str(src),
                        "--vault-dir",
                        str(vault),
                        "--output-file",
                        str(out),
                    ]
                )
            self.assertNotEqual(ctx.exception.code, 0)
            self.assertEqual(
                out.read_text(encoding="utf-8"), "KEEP EXISTING CONTENT\n"
            )

    def test_non_utf8_linked_note_skipped_without_abort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            vault.mkdir()
            (vault / "Bad.md").write_bytes(b"\x80\x81 invalid")
            (vault / "Good.md").write_text("Good body\n", encoding="utf-8")
            src = root / "in.md"
            out = root / "out.md"
            src.write_text("See [[Bad]] and [[Good]].\n", encoding="utf-8")

            agg.main(
                [
                    "--input-file",
                    str(src),
                    "--vault-dir",
                    str(vault),
                    "--output-file",
                    str(out),
                ]
            )
            text = out.read_text(encoding="utf-8")
            self.assertIn("Good body", text)
            self.assertNotIn("Source: [[Bad]]", text)

    def test_permissions_preserved_and_new_file_respects_umask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            existing = root / "existing.md"
            existing.write_text("old\n", encoding="utf-8")
            os.chmod(existing, 0o644)
            agg.atomic_write_text(existing, "new\n")
            self.assertEqual(stat.S_IMODE(existing.stat().st_mode), 0o644)

            fresh = root / "fresh.md"
            agg.atomic_write_text(fresh, "created\n")
            self.assertEqual(
                stat.S_IMODE(fresh.stat().st_mode), agg._DEFAULT_MODE
            )
            self.assertNotEqual(stat.S_IMODE(fresh.stat().st_mode), 0o600)

    def test_vault_index_ignores_dot_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            trash = vault / ".trash"
            trash.mkdir()
            (trash / "Deleted.md").write_text("gone\n", encoding="utf-8")
            obsidian = vault / ".obsidian"
            obsidian.mkdir()
            (obsidian / "Config.md").write_text("cfg\n", encoding="utf-8")
            (vault / "Live.md").write_text("alive\n", encoding="utf-8")

            index = agg.VaultIndex(vault)
            self.assertIsNone(index.find("Deleted"))
            self.assertIsNone(index.find("Config"))
            self.assertEqual(index.find("Live"), vault / "Live.md")

    def test_path_qualified_suffix_and_exact_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            nested = vault / "archive" / "projects"
            nested.mkdir(parents=True)
            (nested / "Note.md").write_text("Nested\n", encoding="utf-8")
            (nested / "a[1].md").write_text("Literal\n", encoding="utf-8")

            index = agg.VaultIndex(vault)
            # Suffix path resolves nested directory cleanly.
            self.assertEqual(index.find("projects/Note"), nested / "Note.md")
            # Partial segment must not match mid-folder name.
            self.assertIsNone(index.find("ects/Note"))
            # Glob metacharacters stay literal in suffix paths too.
            self.assertIsNone(index.find("projects/Not*"))
            self.assertEqual(index.find("projects/a[1]"), nested / "a[1].md")

            # Exact vault-relative path takes precedence over suffix match.
            root_proj = vault / "projects"
            root_proj.mkdir()
            (root_proj / "Note.md").write_text("Root\n", encoding="utf-8")
            index2 = agg.VaultIndex(vault)
            self.assertEqual(
                index2.find("projects/Note"), root_proj / "Note.md"
            )


class TestReplaceWikilinksWithUrls(unittest.TestCase):
    def test_multi_pipe_alias_and_code_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / "Podcast.md").write_text(
                "---\nsource: https://example.com/ep1\n---\nBody\n",
                encoding="utf-8",
            )
            (vault / "Parser.md").write_text(
                "---\nurl: https://example.com/parser\n---\nBody\n",
                encoding="utf-8",
            )
            src_text = (
                "Listen: [[Podcast|Ep 1 | Deep Dive]]\n"
                "API: [[Parser|Use `parse()`]]\n"
                "Code: `[[Podcast|InCode]]`\n"
                "Straddle: [[Parser `x]]` and `[[Parser` y]]\n"
                "```\n[[Podcast|InFence]]\n```\n"
                "~~~\n~~~ ~\n[[Podcast|StillInTildeFence]]\n~~~\n"
            )
            link_map = repl.build_link_url_map(src_text, vault)
            self.assertEqual(
                link_map,
                {
                    "Podcast|Ep 1 | Deep Dive": (
                        "Ep 1 | Deep Dive",
                        "https://example.com/ep1",
                    ),
                    "Parser|Use `parse()`": (
                        "Use `parse()`",
                        "https://example.com/parser",
                    ),
                },
            )
            rendered = repl.replace_wikilinks(src_text, link_map)
            self.assertIn(
                "Listen: [Ep 1 | Deep Dive](https://example.com/ep1)",
                rendered,
            )
            self.assertIn(
                "API: [Use `parse()`](https://example.com/parser)",
                rendered,
            )
            self.assertIn("`[[Podcast|InCode]]`", rendered)
            self.assertIn("[[Parser `x]]` and `[[Parser` y]]", rendered)
            self.assertIn("```\n[[Podcast|InFence]]\n```", rendered)
            self.assertIn(
                "~~~\n~~~ ~\n[[Podcast|StillInTildeFence]]\n~~~", rendered
            )

    def test_vault_index_no_glob_injection_and_atomic_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            vault.mkdir()
            (vault / "target.md").write_text(
                "---\nurl: https://example.org/t\n---\n",
                encoding="utf-8",
            )
            src = root / "in.md"
            out = root / "out.md"
            src.write_text("[[tar*]] and [[target]]\n", encoding="utf-8")

            repl.main(
                [
                    "--input-file",
                    str(src),
                    "--vault-dir",
                    str(vault),
                    "--output-file",
                    str(out),
                ]
            )
            result = out.read_text(encoding="utf-8")
            self.assertEqual(
                result, "[[tar*]] and [target](https://example.org/t)\n"
            )

    def test_non_utf8_linked_and_input_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            vault.mkdir()
            (vault / "Bad.md").write_bytes(b"\xff\xfe bad")
            (vault / "Good.md").write_text(
                "---\nsource: https://example.com/ok\n---\n",
                encoding="utf-8",
            )
            src = root / "in.md"
            out = root / "out.md"
            src.write_text("[[Bad]] and [[Good]]\n", encoding="utf-8")

            repl.main(
                [
                    "--input-file",
                    str(src),
                    "--vault-dir",
                    str(vault),
                    "--output-file",
                    str(out),
                ]
            )
            self.assertEqual(
                out.read_text(encoding="utf-8"),
                "[[Bad]] and [Good](https://example.com/ok)\n",
            )

            bad_src = root / "bad_in.md"
            bad_src.write_bytes(b"\xff\xfe invalid")
            with self.assertRaises(SystemExit) as ctx:
                repl.main(
                    [
                        "--input-file",
                        str(bad_src),
                        "--vault-dir",
                        str(vault),
                        "--output-file",
                        str(out),
                    ]
                )
            self.assertNotEqual(ctx.exception.code, 0)
            self.assertEqual(
                out.read_text(encoding="utf-8"),
                "[[Bad]] and [Good](https://example.com/ok)\n",
            )

    def test_permissions_and_dot_dir_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            existing = root / "existing.md"
            existing.write_text("old\n", encoding="utf-8")
            os.chmod(existing, 0o644)
            repl.atomic_write_text(existing, "new\n")
            self.assertEqual(stat.S_IMODE(existing.stat().st_mode), 0o644)

            fresh = root / "fresh.md"
            repl.atomic_write_text(fresh, "created\n")
            self.assertEqual(
                stat.S_IMODE(fresh.stat().st_mode), repl._DEFAULT_MODE
            )
            self.assertNotEqual(stat.S_IMODE(fresh.stat().st_mode), 0o600)

            vault = root / "vault"
            (vault / ".trash").mkdir(parents=True)
            (vault / ".trash" / "Ghost.md").write_text(
                "---\nurl: https://example.com/ghost\n---\n",
                encoding="utf-8",
            )
            (vault / "Real.md").write_text("ok\n", encoding="utf-8")
            index = repl.VaultIndex(vault)
            self.assertIsNone(index.find("Ghost"))
            self.assertEqual(index.find("Real"), vault / "Real.md")

    def test_path_qualified_suffix_and_exact_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            nested = vault / "archive" / "projects"
            nested.mkdir(parents=True)
            (nested / "Note.md").write_text(
                "---\nurl: https://example.com/nested\n---\n",
                encoding="utf-8",
            )
            (nested / "a[1].md").write_text(
                "---\nurl: https://example.com/lit\n---\n",
                encoding="utf-8",
            )

            index = repl.VaultIndex(vault)
            self.assertEqual(index.find("projects/Note"), nested / "Note.md")
            self.assertIsNone(index.find("ects/Note"))
            self.assertIsNone(index.find("projects/Not*"))
            self.assertEqual(index.find("projects/a[1]"), nested / "a[1].md")

            rendered = repl.replace_wikilinks(
                "See [[projects/Note]]\n",
                repl.build_link_url_map(
                    "See [[projects/Note]]\n", vault, vault_index=index
                ),
            )
            self.assertEqual(
                rendered,
                "See [projects/Note](https://example.com/nested)\n",
            )

            # Exact vault-relative path takes precedence over suffix match.
            root_proj = vault / "projects"
            root_proj.mkdir()
            (root_proj / "Note.md").write_text(
                "---\nurl: https://example.com/root\n---\n",
                encoding="utf-8",
            )
            index2 = repl.VaultIndex(vault)
            self.assertEqual(
                index2.find("projects/Note"), root_proj / "Note.md"
            )


class TestGenerateOutlineStyleToc(unittest.TestCase):
    def test_thematic_break_after_closing_fence_not_setext_heading(
        self,
    ) -> None:
        lines = [
            "# Title",
            "",
            "```python",
            "# Not a heading",
            "~~~",
            "```",
            "---",
            "## Real Section",
            "",
            "Setext Title",
            "---",
        ]
        headings = list(toc_gen.iter_headings(lines))
        self.assertEqual(
            headings,
            [
                (1, "Title", 1),
                (2, "Real Section", 8),
                (2, "Setext Title", 10),
            ],
        )

    def test_longer_fence_and_closing_requires_matching_marker(self) -> None:
        lines = [
            "````markdown",
            "```python",
            "# Inside Nested Fence",
            "```",
            "## Still Inside",
            "````",
            "---",
            "~~~text",
            "~~~ ~",
            "# Still Inside Tilde Fence",
            "~~~",
            "## Outside",
        ]
        headings = list(toc_gen.iter_headings(lines))
        self.assertEqual(headings, [(2, "Outside", 12)])


if __name__ == "__main__":
    unittest.main()
