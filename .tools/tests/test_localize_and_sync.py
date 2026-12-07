"""Unit tests for hardened .tools/localize_markdown_images.py and .tools/sync_unique_notes_to_daily.py."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tempfile
import types
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import localize_markdown_images as lmi
import sync_unique_notes_to_daily as sync


def _make_config(
    root: Path, *, apply: bool = True, strict: bool = False
) -> lmi.Config:
    return lmi.Config(
        root=root,
        apply=apply,
        include=["**/*.md"],
        exclude=list(lmi.DEFAULT_EXCLUDE),
        strict=strict,
        quality=82,
        method=6,
        jobs=1,
        progress_mode="off",
        verbose=False,
        metadata_name=".image-localize-map.json",
        report_json=None,
    )


class TestLocalizeMarkdownImagesHardening(unittest.TestCase):
    def test_default_exclude_and_glob_matching(self) -> None:
        self.assertIn("site/**", lmi.DEFAULT_EXCLUDE)
        self.assertTrue(
            lmi.should_exclude("site/README.md", lmi.DEFAULT_EXCLUDE)
        )
        self.assertTrue(
            lmi.should_exclude("site/.build/x.md", lmi.DEFAULT_EXCLUDE)
        )
        self.assertTrue(
            lmi.should_exclude("__pycache__/foo.md", lmi.DEFAULT_EXCLUDE)
        )
        self.assertTrue(
            lmi.should_exclude("a/b/__pycache__/foo.md", lmi.DEFAULT_EXCLUDE)
        )
        self.assertFalse(
            lmi.should_exclude(
                "weekly/2026/2026W48/README.zh-CN.md", lmi.DEFAULT_EXCLUDE
            )
        )

    def test_fence_and_inline_code_protection(self) -> None:
        md = (
            "```markdown\n"
            "~~~\n"
            "> ```\n"
            "![fenced](https://example.com/in-fence.png)\n"
            "```\n\n"
            "~~~\n"
            "~~~ ~\n"
            "![tilde-fenced](https://example.com/in-tilde-fence.png)\n"
            "~~~\n\n"
            "> ```markdown\n"
            "> > ```\n"
            "> ![quoted](https://example.com/in-quoted-fence.png)\n"
            "> ```\n\n"
            "> ```\n"
            "> ![unclosed-quoted](https://example.com/unclosed-quoted.png)\n"
            "![after-quote](https://example.com/after-quote.png)\n\n"
            "Inline `![code](https://example.com/inline.png)` and "
            "``![code2](https://example.com/inline2.png)``.\n\n"
            "Real ![ok](https://example.com/real.png)\n"
        )
        matches = list(lmi.iter_external_image_matches(md))
        self.assertEqual(
            [m.url for m in matches],
            [
                "https://example.com/after-quote.png",
                "https://example.com/real.png",
            ],
        )

    def test_load_metadata_fails_loud_on_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta_path = Path(tmp) / ".image-localize-map.json"
            meta_path.write_text("{corrupt json", encoding="utf-8")
            with self.assertRaises(ValueError):
                lmi.load_metadata(meta_path)

            meta_path.write_text("[]", encoding="utf-8")
            with self.assertRaises(TypeError):
                lmi.load_metadata(meta_path)

    def test_startup_sweeps_only_tool_owned_temp_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            asset_dir = Path(tmp) / "README.assets"
            asset_dir.mkdir()
            stale1 = asset_dir / ".til-img-dl-abc123"
            stale2 = asset_dir / ".til-img-stage-def456"
            stale3 = asset_dir / ".til-img-meta-map.json.xyz.tmp"
            unrelated_hidden_tmp = asset_dir / ".editor-backup.tmp"
            keep = asset_dir / "README_001.webp"
            for p in (stale1, stale2, stale3, unrelated_hidden_tmp, keep):
                p.write_bytes(b"data")

            removed = lmi.sweep_stale_temp_files(asset_dir)
            self.assertEqual(removed, 3)
            self.assertTrue(keep.exists())
            self.assertTrue(unrelated_hidden_tmp.exists())
            for p in (stale1, stale2, stale3):
                self.assertFalse(p.exists())

    def test_classify_storage_mode_validates_svg_xml_and_rejects_bad_payloads(
        self,
    ) -> None:
        class _FakeUnidentified(Exception):
            pass

        class _FakeImageMod:
            @staticmethod
            def open(_path: Path):
                raise _FakeUnidentified("not an image")

        fake_pil = types.ModuleType("PIL")
        fake_pil.Image = _FakeImageMod  # type: ignore[attr-defined]
        fake_pil.UnidentifiedImageError = _FakeUnidentified  # type: ignore[attr-defined]

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(sys.modules, {"PIL": fake_pil}),
        ):
            bad_cases = [
                (
                    "html.gif",
                    "<!DOCTYPE html><html><body>403 Blocked</body></html>",
                    "https://cdn.example.com/anim.gif",
                ),
                (
                    "wrong_root.svg",
                    '<?xml version="1.0"?><other><svg/></other>',
                    "https://cdn.example.com/wrong.svg",
                ),
                (
                    "truncated.svg",
                    "<svg><g>",
                    "https://cdn.example.com/trunc.svg",
                ),
                (
                    "xss.svg",
                    '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
                    "https://cdn.example.com/xss.svg",
                ),
                (
                    "onload.svg",
                    '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
                    "https://cdn.example.com/onload.svg",
                ),
                (
                    "js_href.svg",
                    (
                        '<svg xmlns="http://www.w3.org/2000/svg" '
                        'xmlns:xlink="http://www.w3.org/1999/xlink">'
                        '<a xlink:href="javascript:alert(1)">'
                        '<rect width="10" height="10"/></a></svg>'
                    ),
                    "https://cdn.example.com/js_href.svg",
                ),
                (
                    "data_html.svg",
                    (
                        '<svg xmlns="http://www.w3.org/2000/svg">'
                        '<a href="data:text/html,'
                        '&lt;script&gt;alert(1)&lt;/script&gt;"/></svg>'
                    ),
                    "https://cdn.example.com/data_html.svg",
                ),
                (
                    "smil_set.svg",
                    (
                        '<svg xmlns="http://www.w3.org/2000/svg">'
                        '<set attributeName="href" to="javascript:alert(1)"/>'
                        "</svg>"
                    ),
                    "https://cdn.example.com/smil_set.svg",
                ),
            ]
            for name, payload, url in bad_cases:
                bad_file = Path(tmp) / name
                bad_file.write_text(payload, encoding="utf-8")
                with self.assertRaises(ValueError, msg=name):
                    lmi.classify_storage_mode(bad_file, url, "text/html")

            # Cached invalid SVG must be rejected by _verify_reusable_asset even
            # when content_sha256 matches.
            bad_svg = Path(tmp) / "xss.svg"
            bad_svg_sha = lmi.sha256_file(bad_svg)
            self.assertFalse(
                lmi._verify_reusable_asset(
                    bad_svg,
                    {"content_sha256": bad_svg_sha, "stored_format": "svg"},
                )
            )

            for name, payload in (
                (
                    "simple.svg",
                    '<svg xmlns="http://www.w3.org/2000/svg"></svg>',
                ),
                (
                    "doctype.svg",
                    (
                        '<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
                        '"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">'
                        '<svg width="10" height="10"/>'
                    ),
                ),
                (
                    "styled_raster.svg",
                    (
                        '<svg xmlns="http://www.w3.org/2000/svg">'
                        "<style>.a{fill:#fff;}</style>"
                        '<image href="data:image/png;base64,iVBORw0KGgo=" width="4" height="4"/>'
                        "</svg>"
                    ),
                ),
            ):
                svg_file = Path(tmp) / name
                svg_file.write_text(payload, encoding="utf-8")
                self.assertEqual(
                    lmi.classify_storage_mode(
                        svg_file,
                        f"https://cdn.example.com/{name}",
                        "image/svg+xml",
                    ),
                    ("passthrough", ".svg"),
                )

    def test_new_metadata_file_respects_umask_not_0600(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meta = Path(tmp) / ".image-localize-map.json"
            lmi.write_json(meta, {"a": 1})
            mode = stat.S_IMODE(meta.stat().st_mode)
            self.assertEqual(mode, lmi._DEFAULT_FILE_MODE)
            self.assertNotEqual(mode, 0o600)

    def test_wal_strict_abort_leaves_zero_orphan_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md_path = root / "README.md"
            md_content = (
                "![a](https://example.com/1.png)\n"
                "![b](https://example.com/2.png)\n"
            )
            md_path.write_text(md_content, encoding="utf-8")
            asset_dir = root / "README.assets"

            def fake_stage(
                *, url: str, asset_dir: Path, stem: str, index: int, **_kw
            ):
                if url.endswith("2.png"):
                    raise RuntimeError("network timeout")
                asset_dir.mkdir(parents=True, exist_ok=True)
                tmp_file = asset_dir / ".til-img-stage-fake1"
                payload = b"RIFF0000WEBP"
                tmp_file.write_bytes(payload)
                digest = hashlib.sha256(payload).hexdigest()
                return (
                    tmp_file,
                    f"{stem}_{index:03d}.webp",
                    "webp",
                    "image/png",
                    digest,
                    digest,
                )

            config = _make_config(root, apply=True, strict=True)
            with mock.patch.object(
                lmi, "stage_url_asset", side_effect=fake_stage
            ):
                res = lmi.process_markdown_file(md_path, config, session=None)

            self.assertEqual(len(res.errors), 1)
            self.assertEqual(res.image_links_found, 2)
            self.assertFalse(res.wrote_markdown)
            self.assertFalse(res.wrote_metadata)
            self.assertEqual(md_path.read_text(encoding="utf-8"), md_content)
            # Zero orphaned final assets AND zero leftover temp files on disk!
            remaining = list(asset_dir.iterdir()) if asset_dir.exists() else []
            self.assertEqual(remaining, [])

    def test_concurrent_markdown_edit_aborts_step3_and_keeps_wal_cache(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md_path = root / "README.md"
            md_path.write_text(
                "![a](https://example.com/1.png)\n", encoding="utf-8"
            )
            asset_dir = root / "README.assets"
            edited_text = "![a](https://example.com/1.png)\n\nUser edit during download.\n"

            def fake_stage_with_concurrent_edit(
                *, url: str, asset_dir: Path, stem: str, index: int, **_kw
            ):
                asset_dir.mkdir(parents=True, exist_ok=True)
                tmp_file = asset_dir / ".til-img-stage-fake1"
                payload = b"RIFF0000WEBP"
                tmp_file.write_bytes(payload)
                digest = hashlib.sha256(payload).hexdigest()
                # Simulate user editing the markdown file while download is in flight.
                md_path.write_text(edited_text, encoding="utf-8")
                return (
                    tmp_file,
                    f"{stem}_{index:03d}.webp",
                    "webp",
                    "image/png",
                    digest,
                    digest,
                )

            config = _make_config(root, apply=True, strict=False)
            with mock.patch.object(
                lmi,
                "stage_url_asset",
                side_effect=fake_stage_with_concurrent_edit,
            ):
                res = lmi.process_markdown_file(md_path, config, session=None)

            self.assertEqual(len(res.errors), 1)
            self.assertIn("modified concurrently", res.errors[0])
            self.assertFalse(res.wrote_markdown)
            # User edit is preserved verbatim, while WAL metadata + asset stay cached.
            self.assertEqual(md_path.read_text(encoding="utf-8"), edited_text)
            self.assertTrue((asset_dir / "README_001.webp").is_file())
            self.assertTrue((asset_dir / ".image-localize-map.json").is_file())

    def test_sha256_reuse_rejects_mismatched_file_and_avoids_slot_collision(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            md_path = root / "README.md"
            url = "https://example.com/pic.png"
            md_path.write_text(f"![p]({url})\n", encoding="utf-8")
            asset_dir = root / "README.assets"
            asset_dir.mkdir()

            # Pre-existing unrelated file occupies slot 1 with a different hash.
            preexisting = asset_dir / "README_001.webp"
            preexisting.write_bytes(b"UNRELATED_PREEXISTING_CONTENT")
            meta_path = asset_dir / ".image-localize-map.json"
            meta_path.write_text(
                json.dumps(
                    {
                        url: {
                            "relative_path": "README.assets/README_001.webp",
                            "stored_sha256": "0" * 64,
                            "content_sha256": "0" * 64,
                            "stored_format": "webp",
                        }
                    }
                ),
                encoding="utf-8",
            )

            commit_order: list[str] = []
            orig_write_json = lmi.write_json
            orig_replace = os.replace
            orig_atomic_text = lmi.atomic_write_text

            def track_write_json(path: Path, payload: object) -> None:
                commit_order.append("meta")
                orig_write_json(path, payload)

            def track_replace(src: Path | str, dst: Path | str) -> None:
                if Path(dst).name.startswith("README_"):
                    commit_order.append("asset")
                orig_replace(src, dst)

            def track_atomic_text(path: Path, text: str) -> None:
                if path == md_path:
                    commit_order.append("md")
                orig_atomic_text(path, text)

            def fake_stage(*, asset_dir: Path, stem: str, index: int, **_kw):
                tmp_file = asset_dir / f".tmp.slot{index}"
                payload = b"RIFF1234WEBP_NEW"
                tmp_file.write_bytes(payload)
                digest = hashlib.sha256(payload).hexdigest()
                return (
                    tmp_file,
                    f"{stem}_{index:03d}.webp",
                    "webp",
                    "image/png",
                    digest,
                    digest,
                )

            config = _make_config(root, apply=True, strict=False)
            with (
                mock.patch.object(
                    lmi, "stage_url_asset", side_effect=fake_stage
                ),
                mock.patch.object(
                    lmi, "write_json", side_effect=track_write_json
                ),
                mock.patch.object(os, "replace", side_effect=track_replace),
                mock.patch.object(
                    lmi, "atomic_write_text", side_effect=track_atomic_text
                ),
            ):
                res = lmi.process_markdown_file(md_path, config, session=None)

            self.assertEqual(res.errors, [])
            self.assertEqual(res.reused_urls, 0)
            self.assertEqual(res.downloaded_urls, 1)
            # Pre-existing slot 1 was NOT clobbered; fresh slot 2 allocated.
            self.assertEqual(
                preexisting.read_bytes(), b"UNRELATED_PREEXISTING_CONTENT"
            )
            self.assertTrue((asset_dir / "README_002.webp").is_file())
            self.assertIn("README.assets/README_002.webp", md_path.read_text())
            # Exact 3-step POSIX WAL commit order verified.
            self.assertEqual(commit_order, ["meta", "asset", "md"])


class TestSyncUniqueNotesToDailyHardening(unittest.TestCase):
    def _build_vault(self, root: Path) -> sync.DailyNoteConfig:
        vault = root / "vault"
        (vault / "Templates").mkdir(parents=True)
        (vault / "Templates" / "Daily.md").write_text(
            "# Daily\n\n## Daily Record\n\n## Notes\n",
            encoding="utf-8",
        )
        return sync.resolve_daily_note_config(
            vault,
            daily_notes_root="Daily",
            daily_template="Templates/Daily.md",
            daily_notes_format="YYYY/MM/YYYY-MM-DD",
        )

    def test_mask_state_fence_close_and_stray_backtick_bounds(self) -> None:
        # Inner ```python must NOT close an outer ```markdown fence.
        text = (
            "```markdown\n"
            "```python\n"
            "## Daily Record\n"
            "[[202601011200_hidden]]\n"
            "```\n\n"
            "Stray ` backtick in prose\n\n"
            "## Daily Record\n\n"
            "- [[202601011200_visible]]\n"
        )
        visible = sync.mask_nonrendered_markdown(text)
        self.assertEqual(
            sync.extract_wikilink_keys(text),
            frozenset({sync.normalize_note_key("202601011200_visible")}),
        )
        heading = sync._daily_record_heading(text)
        self.assertGreater(heading.start(), text.index("Stray"))
        self.assertNotIn("202601011200_hidden", visible)

        # Backslash-escaped backtick must not swallow subsequent wikilinks.
        escaped = "Literal \\` tick and [[202601011200_ok]]\n"
        self.assertEqual(
            sync.extract_wikilink_keys(escaped),
            frozenset({sync.normalize_note_key("202601011200_ok")}),
        )

    def test_vault_lock_rejects_concurrent_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            with (
                sync.vault_lock(vault),
                self.assertRaises(sync.SyncError) as ctx,
                sync.vault_lock(vault),
            ):
                pass
            self.assertIn("vault lock", str(ctx.exception))

    def test_os_link_prevents_overwriting_concurrently_created_daily(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._build_vault(Path(tmp))
            note_path = config.vault / "202605011000_alpha.md"
            note_path.write_text("# Alpha\n", encoding="utf-8")

            candidates, _ = sync.discover_unique_notes(config.vault)
            dailies = sync.discover_daily_notes(config)
            cls = sync.classify_notes(config, candidates, dailies)
            groups, _, tpl = sync.prepare_proposal_groups(
                config, cls.proposals, dailies
            )
            writes = sync.build_planned_writes(groups, frozenset({1}))
            target = writes[0].path

            # Inject concurrent creation RIGHT AFTER locked validate_snapshots (#2)!
            orig_validate = sync.validate_snapshots
            call_count = 0

            def validate_then_race(w, t, *, config=None):
                nonlocal call_count
                orig_validate(w, t, config=config)
                call_count += 1
                if call_count == 2:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("USER_NEW_DAILY", encoding="utf-8")

            with (
                mock.patch.object(
                    sync, "validate_snapshots", side_effect=validate_then_race
                ),
                self.assertRaises(sync.SyncError),
            ):
                sync.apply_writes(writes, tpl, config=config)

            # Kernel os.link EEXIST preserved the concurrently created file!
            self.assertEqual(
                target.read_text(encoding="utf-8"), "USER_NEW_DAILY"
            )

    def test_per_item_stat_check_detects_edit_before_replace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._build_vault(Path(tmp))
            d1 = config.target_path(date(2026, 5, 1))
            d1.parent.mkdir(parents=True, exist_ok=True)
            d1.write_text("# D1\n\n## Daily Record\n", encoding="utf-8")
            note_path = config.vault / "202605011000_alpha.md"
            note_path.write_text("# Alpha\n", encoding="utf-8")

            candidates, _ = sync.discover_unique_notes(config.vault)
            dailies = sync.discover_daily_notes(config)
            cls = sync.classify_notes(config, candidates, dailies)
            groups, _, tpl = sync.prepare_proposal_groups(
                config, cls.proposals, dailies
            )
            writes = sync.build_planned_writes(groups, frozenset({1}))

            orig_validate = sync.validate_snapshots
            calls = 0

            def validate_then_edit(w, t, *, config=None):
                nonlocal calls
                orig_validate(w, t, config=config)
                calls += 1
                if calls == 2:
                    d1.write_text(
                        "# D1\n\n## Daily Record\n\n- User edit\n",
                        encoding="utf-8",
                    )

            with (
                mock.patch.object(
                    sync, "validate_snapshots", side_effect=validate_then_edit
                ),
                self.assertRaises(sync.SyncError) as ctx,
            ):
                sync.apply_writes(writes, tpl, config=config)

            self.assertIn("immediately before commit", str(ctx.exception))
            self.assertIn("User edit", d1.read_text(encoding="utf-8"))

    def test_validate_detects_deleted_unique_note_and_cross_date_drift(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._build_vault(Path(tmp))
            d1 = config.target_path(date(2026, 5, 1))
            d1.parent.mkdir(parents=True, exist_ok=True)
            d1.write_text("# D1\n\n## Daily Record\n", encoding="utf-8")
            note_path = config.vault / "202605021000_beta.md"
            note_path.write_text("# Beta\n", encoding="utf-8")

            candidates, _ = sync.discover_unique_notes(config.vault)
            dailies = sync.discover_daily_notes(config)
            cls = sync.classify_notes(config, candidates, dailies)
            groups, _, tpl = sync.prepare_proposal_groups(
                config, cls.proposals, dailies
            )
            writes = sync.build_planned_writes(groups, frozenset({1}))

            # 1. Cross-date link added to d1 after preview must fail validation.
            d1.write_text(
                "# D1\n\n## Daily Record\n\n- [[202605021000_beta]]\n",
                encoding="utf-8",
            )
            with self.assertRaises(sync.SyncError) as ctx1:
                sync.validate_snapshots(writes, tpl, config=config)
            self.assertIn("link already present", str(ctx1.exception))

            # Reset d1, then delete unique note after preview.
            d1.write_text("# D1\n\n## Daily Record\n", encoding="utf-8")
            note_path.unlink()
            with self.assertRaises(sync.SyncError) as ctx2:
                sync.validate_snapshots(writes, tpl, config=config)
            self.assertIn("Unique note disappeared", str(ctx2.exception))

    def test_partial_batch_reports_committed_vs_pending_and_cleans_empty_dirs(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._build_vault(Path(tmp))
            d1 = config.target_path(date(2026, 5, 1))
            d1.parent.mkdir(parents=True, exist_ok=True)
            d1.write_text("# D1\n\n## Daily Record\n", encoding="utf-8")
            n1 = config.vault / "202605011000_one.md"
            n2 = config.vault / "202606021000_two.md"
            n1.write_text("# One\n", encoding="utf-8")
            n2.write_text("# Two\n", encoding="utf-8")

            candidates, _ = sync.discover_unique_notes(config.vault)
            dailies = sync.discover_daily_notes(config)
            cls = sync.classify_notes(config, candidates, dailies)
            groups, _, tpl = sync.prepare_proposal_groups(
                config, cls.proposals, dailies
            )
            writes = sync.build_planned_writes(groups, frozenset({1, 2}))
            d2_dir = writes[1].path.parent
            self.assertFalse(d2_dir.exists())

            # Fail os.link on target #2 after target #1 succeeds.
            with (
                mock.patch.object(
                    os, "link", side_effect=OSError("disk full")
                ),
                self.assertRaises(sync.SyncError) as ctx,
            ):
                sync.apply_writes(writes, tpl, config=config)

            msg = str(ctx.exception)
            self.assertIn("committed:", msg)
            self.assertIn("pending:", msg)
            self.assertIn(str(writes[0].path), msg)
            self.assertIn(str(writes[1].path), msg)
            # Newly created empty month dir for target #2 was cleaned up!
            self.assertFalse(d2_dir.exists())

    def test_per_item_recheck_catches_mid_batch_note_delete(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._build_vault(Path(tmp))
            d1 = config.target_path(date(2026, 5, 1))
            d1.parent.mkdir(parents=True, exist_ok=True)
            d1.write_text("# D1\n\n## Daily Record\n", encoding="utf-8")
            n1 = config.vault / "202605011000_one.md"
            n2 = config.vault / "202606021000_two.md"
            n1.write_text("# One\n", encoding="utf-8")
            n2.write_text("# Two\n", encoding="utf-8")

            candidates, _ = sync.discover_unique_notes(config.vault)
            dailies = sync.discover_daily_notes(config)
            cls = sync.classify_notes(config, candidates, dailies)
            groups, _, tpl = sync.prepare_proposal_groups(
                config, cls.proposals, dailies
            )
            writes = sync.build_planned_writes(groups, frozenset({1, 2}))

            # Delete n2 immediately after target #1 is committed via os.replace.
            orig_replace = os.replace

            def replace_then_delete_n2(src, dst):
                orig_replace(src, dst)
                if Path(dst) == d1 and n2.exists():
                    n2.unlink()

            with (
                mock.patch.object(
                    os, "replace", side_effect=replace_then_delete_n2
                ),
                self.assertRaises(sync.SyncError) as ctx,
            ):
                sync.apply_writes(writes, tpl, config=config)

            msg = str(ctx.exception)
            self.assertIn("Unique note disappeared", msg)
            self.assertIn("committed:", msg)
            self.assertIn("pending:", msg)
            self.assertFalse(writes[1].path.exists())

    def test_apply_writes_scans_vault_once_under_lock_and_catches_staging_cross_link(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._build_vault(Path(tmp))
            d_other = config.target_path(date(2026, 4, 1))
            d_other.parent.mkdir(parents=True, exist_ok=True)
            d_other.write_text(
                "# Other\n\n## Daily Record\n", encoding="utf-8"
            )

            n1 = config.vault / "202605011000_one.md"
            n2 = config.vault / "202606021000_two.md"
            n1.write_text("# One\n", encoding="utf-8")
            n2.write_text("# Two\n", encoding="utf-8")

            candidates, _ = sync.discover_unique_notes(config.vault)
            dailies = sync.discover_daily_notes(config)
            cls = sync.classify_notes(config, candidates, dailies)
            groups, _, tpl = sync.prepare_proposal_groups(
                config, cls.proposals, dailies
            )
            writes = sync.build_planned_writes(groups, frozenset({1, 2}))

            # Multi-date batch calls discover_daily_notes strictly once (under lock).
            with mock.patch.object(
                sync,
                "discover_daily_notes",
                wraps=sync.discover_daily_notes,
            ) as spy:
                sync.apply_writes(writes, tpl, config=config)
            self.assertEqual(spy.call_count, 1)

            # Cross-date link added during staging (before locked validation) is caught.
            n3 = config.vault / "202607011000_three.md"
            n4 = config.vault / "202608021000_four.md"
            n3.write_text("# Three\n", encoding="utf-8")
            n4.write_text("# Four\n", encoding="utf-8")
            candidates2, _ = sync.discover_unique_notes(config.vault)
            dailies2 = sync.discover_daily_notes(config)
            cls2 = sync.classify_notes(config, candidates2, dailies2)
            groups2, _, tpl2 = sync.prepare_proposal_groups(
                config, cls2.proposals, dailies2
            )
            writes2 = sync.build_planned_writes(groups2, frozenset({1, 2}))

            orig_mkstemp = tempfile.mkstemp
            injected = False

            def mkstemp_then_cross_link(*args, **kwargs):
                nonlocal injected
                res = orig_mkstemp(*args, **kwargs)
                if not injected:
                    injected = True
                    d_other.write_text(
                        "# Other\n\n## Daily Record\n\n- [[202608021000_four]]\n",
                        encoding="utf-8",
                    )
                return res

            with (
                mock.patch.object(
                    tempfile, "mkstemp", side_effect=mkstemp_then_cross_link
                ),
                self.assertRaises(sync.SyncError) as ctx,
            ):
                sync.apply_writes(writes2, tpl2, config=config)
            self.assertTrue(injected)
            self.assertIn("link already present", str(ctx.exception))
            self.assertFalse(writes2[0].path.exists())
            self.assertFalse(writes2[1].path.exists())

    def test_preview_window_note_symlink_swap_detected_by_validate(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._build_vault(Path(tmp))
            note_path = config.vault / "202605021000_gamma.md"
            note_path.write_text("# Gamma\n", encoding="utf-8")
            external = Path(tmp) / "outside.md"
            external.write_text("# Outside\n", encoding="utf-8")

            candidates, _ = sync.discover_unique_notes(config.vault)
            dailies = sync.discover_daily_notes(config)
            cls = sync.classify_notes(config, candidates, dailies)
            groups, _, tpl = sync.prepare_proposal_groups(
                config, cls.proposals, dailies
            )

            # Replace note with a symlink during interactive preview window
            # (before build_planned_writes runs).
            note_path.unlink()
            note_path.symlink_to(external)

            writes = sync.build_planned_writes(groups, frozenset({1}))
            with self.assertRaises(sync.SyncError) as ctx:
                sync.validate_snapshots(writes, tpl, config=config)
            self.assertIn("Unique note disappeared", str(ctx.exception))

    def test_os_link_unlink_error_reports_created_file_as_committed(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = self._build_vault(Path(tmp))
            n1 = config.vault / "202605011000_one.md"
            n2 = config.vault / "202606021000_two.md"
            n1.write_text("# One\n", encoding="utf-8")
            n2.write_text("# Two\n", encoding="utf-8")

            candidates, _ = sync.discover_unique_notes(config.vault)
            dailies = sync.discover_daily_notes(config)
            cls = sync.classify_notes(config, candidates, dailies)
            groups, _, tpl = sync.prepare_proposal_groups(
                config, cls.proposals, dailies
            )
            writes = sync.build_planned_writes(groups, frozenset({1, 2}))

            orig_unlink = Path.unlink

            def fail_tmp_unlink(self_path: Path, missing_ok: bool = False):
                if self_path.name.endswith(".tmp") and (
                    self_path.parent == writes[0].path.parent
                ):
                    raise OSError("permission denied unlinking tmp")
                return orig_unlink(self_path, missing_ok=missing_ok)

            with (
                mock.patch.object(Path, "unlink", fail_tmp_unlink),
                self.assertRaises(sync.SyncError) as ctx,
            ):
                sync.apply_writes(writes, tpl, config=config)

            msg = str(ctx.exception)
            self.assertTrue(writes[0].path.exists())
            self.assertFalse(writes[1].path.exists())
            self.assertIn(f"committed: [{writes[0].path}]", msg)
            self.assertIn(f"pending: [{writes[1].path}]", msg)


if __name__ == "__main__":
    unittest.main()
