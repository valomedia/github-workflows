# Copyright (c) 2026.
# valo.media GmbH
# All rights reserved.

"""Test readable xcresult attachment names without requiring Xcode or a macOS host."""

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import attachments

UUIDS = [f"{index:08X}-4F89-11D3-9A0C-0305E82C330{index}" for index in range(10)]


def content(file):
    """Return distinct fake PNG bytes identifying the originally exported file."""
    return b"\x89PNG " + file.encode()


class AttachmentTests(unittest.TestCase):
    """Rename only a fully validated export, never overwriting or dropping coverage."""

    def setUp(self):
        """Provide an isolated export directory exposed through IOS_CI_SCREENSHOTS_PATH."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.root = self.base / "Screen shots"
        self.root.mkdir()
        self.env = patch.dict(os.environ, {"IOS_CI_SCREENSHOTS_PATH": str(self.root)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def export(self, entries, *, extra="", write=True):
        """Write exported files and a Pandatrack-style export.log for (file, suggested) pairs."""
        lines = ["Exporting attachments...", "Test: LoginUITests/testLogin()"]
        for file, suggested in entries:
            if write:
                path = self.root / file
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content(file))
            lines.append(f'  File: {file}, suggested name: "{suggested}"')
        (self.root / "export.log").write_text("\n".join(lines) + "\n" + extra, encoding="utf-8")

    def tree(self):
        """Return every regular file below the export root with its contents."""
        return {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob("*") if path.is_file()
        }

    def run_main(self):
        """Run the command-line entry point, returning status, stdout, and stderr."""
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = attachments.main()
        return status, stdout.getvalue(), stderr.getvalue()

    def assert_fails(self, *patterns):
        """Fail with ::error:: diagnostics and leave every file exactly where it was."""
        before = self.tree()
        status, stdout, stderr = self.run_main()
        self.assertEqual(status, 1)
        self.assertEqual(stdout, "")
        for line in stderr.splitlines():
            self.assertTrue(line.startswith("::error::"), line)
        for pattern in patterns:
            self.assertRegex(stderr, pattern)
        self.assertEqual(self.tree(), before)
        return stderr

    def test_pandatrack_names_drop_index_and_uuid_suffixes(self):
        """Match Pandatrack: login-screen_1_<UUID>.png becomes login-screen.png."""
        self.export([
            (f"{UUIDS[0]}.png", f"login-screen_1_{UUIDS[0]}.png"),
            (f"{UUIDS[1]}.PNG", f"settings_0_{UUIDS[1].lower()}.png"),
            (f"{UUIDS[2]}.png", f"home-feed_{UUIDS[2]}.png"),
        ])
        status, stdout, stderr = self.run_main()
        self.assertEqual((status, stderr), (0, ""))
        self.assertEqual(sorted(self.tree()), ["export.log", "home-feed.png", "login-screen.png", "settings.png"])
        self.assertEqual(self.tree()["login-screen.png"], content(f"{UUIDS[0]}.png"))
        self.assertIn(f"Renamed '{UUIDS[0]}.png' to 'login-screen.png'.", stdout)
        self.assertIn("Renamed 3 PNG attachment(s).", stdout)

    def test_readable_normalization_keeps_slugs_and_bounds_bytes(self):
        """Lowercase and hyphenate separators without altering slugs or exceeding length limits."""
        for suggested, expected in [
            ("login-screen", "login-screen"),
            ("login-screen.png", "login-screen"),
            ("Login Screen_2_" + UUIDS[0] + ".PNG", "login-screen"),
            ("  Checkout / Payment: Card__Declined!.png", "checkout-payment-card-declined"),
            ("v1.2 Über Café", "v1-2-über-café"),
            ("Cafe\u0301", "café"),
            ("नमस्ते दुनिया", "नमस्ते-दुनिया"),
            ("ผลลัพธ์", "ผลลัพธ์"),
            ("../../etc/passwd", "etc-passwd"),
            (".hidden", "hidden"),
            ("", "attachment"),
            ("!!!_" + UUIDS[0], "attachment"),
        ]:
            with self.subTest(suggested=suggested):
                self.assertEqual(attachments.readable_stem(suggested), expected)
        long = attachments.readable_stem("é" * 200)
        self.assertLessEqual(len(long.encode()), 120)
        self.assertEqual(long, "é" * 60)
        self.assertEqual(attachments.readable_stem("a" * 119 + " b"), "a" * 119)

    def test_duplicates_get_deterministic_suffixes_in_log_order(self):
        """Repeated and case-colliding names are numbered, including pre-suffixed names."""
        self.export([
            (f"{UUIDS[0]}.png", f"step_1_{UUIDS[0]}.png"),
            (f"{UUIDS[1]}.png", f"Step_2_{UUIDS[1]}.png"),
            (f"{UUIDS[2]}.png", f"step-2_3_{UUIDS[2]}.png"),
            (f"{UUIDS[3]}.png", f"STEP_4_{UUIDS[3]}.png"),
        ])
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.tree()["step.png"], content(f"{UUIDS[0]}.png"))
        self.assertEqual(self.tree()["step-2.png"], content(f"{UUIDS[1]}.png"))
        self.assertEqual(self.tree()["step-2-2.png"], content(f"{UUIDS[2]}.png"))
        self.assertEqual(self.tree()["step-3.png"], content(f"{UUIDS[3]}.png"))

    def test_existing_entries_are_reserved_and_never_overwritten(self):
        """Existing files or directories with a wanted name, in any case, are skipped over."""
        self.export([(f"{UUIDS[0]}.png", "login.png"), (f"{UUIDS[1]}.png", "notes.png")])
        (self.root / "LOGIN.PNG.txt").write_text("unrelated")
        (self.root / "notes.png.d").mkdir()
        (self.root / "Notes.PNG").mkdir()
        (self.root / "login.png").write_bytes(b"keep")
        # login.png is an unlisted PNG, so validation must stop before anything moves.
        self.assert_fails(r"not listed in export\.log: 'login\.png'")
        (self.root / "login.png").unlink()
        (self.root / "Login.png.keep").write_bytes(b"keep")
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.tree()["login.png"], content(f"{UUIDS[0]}.png"))
        self.assertEqual(self.tree()["notes-2.png"], content(f"{UUIDS[1]}.png"))
        self.assertEqual(self.tree()["Login.png.keep"], b"keep")
        self.assertTrue((self.root / "Notes.PNG").is_dir())

    def test_source_names_are_reserved_until_the_whole_plan_runs(self):
        """A later source's current name is never a destination for an earlier source."""
        self.export([(f"{UUIDS[0]}.png", "b.png"), ("b.png", "a.png"), ("a.png", "a.png")])
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.tree(), {
            "export.log": (self.root / "export.log").read_bytes(),
            "b-2.png": content(f"{UUIDS[0]}.png"),
            "a-2.png": content("b.png"),
            "a.png": content("a.png"),
        })

    def test_case_variants_are_never_treated_as_the_same_file(self):
        """On case-sensitive volumes, Login.png and login.png are distinct and both survive."""
        (self.root / "Login.png").write_bytes(b"A")
        (self.root / "login.png").write_bytes(b"B")
        if len(list(self.root.iterdir())) != 2:
            self.skipTest("case-insensitive filesystem")
        self.export([], extra='File: Login.png, suggested name: "login.png"\n'
                              'File: login.png, suggested name: "other.png"\n')
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.tree()["login-2.png"], b"A")
        self.assertEqual(self.tree()["other.png"], b"B")

    def test_only_newlines_end_log_lines(self):
        """Unicode line separators inside suggested names do not split entries."""
        self.export([(f"{UUIDS[0]}.png", "Step\u2028two\x0c.png")])
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(sorted(self.tree()), ["export.log", "step-two.png"])

    def test_all_validation_happens_before_any_rename(self):
        """One bad entry after good ones leaves the good ones unrenamed."""
        self.export([(f"{UUIDS[0]}.png", "first.png"), (f"{UUIDS[1]}.png", "second.png")])
        with open(self.root / "export.log", "a", encoding="utf-8") as log:
            log.write(f'  File: {UUIDS[2]}.png, suggested name: "third.png"\n')
        self.assert_fails(rf"line 5 lists a missing PNG file: '{UUIDS[2]}\.png'")
        self.assertFalse((self.root / "first.png").exists())

    def test_missing_and_malformed_logs_are_errors(self):
        """Require a regular UTF-8 log with recognizable attachment lines."""
        (self.root / f"{UUIDS[0]}.png").write_bytes(b"png")
        self.assert_fails(r"export log does not exist: .*export\.log")
        (self.root / "export.log").mkdir()
        self.assert_fails(r"export log does not exist")
        (self.root / "export.log").rmdir()
        (self.root / "export.log").write_bytes(b"\xff\xfe")
        self.assert_fails(r"not UTF-8")
        (self.root / "export.log").write_text(f"File: {UUIDS[0]}.png suggested name: 'login.png'\n")
        self.assert_fails(
            r"Unrecognized export\.log line 1: ",
            rf"PNG attachments not listed in export\.log: '{UUIDS[0]}\.png'",
        )

    def test_duplicate_missing_and_unmatched_files_are_all_reported(self):
        """Report every inconsistency together, without renaming anything."""
        self.export([(f"{UUIDS[0]}.png", "a.png"), (f"{UUIDS[1]}.png", "b.png")])
        (self.root / f"{UUIDS[1]}.png").unlink()
        (self.root / "extra.png").write_bytes(b"png")
        (self.root / "nested").mkdir()
        (self.root / "nested" / "Other.Png").write_bytes(b"png")
        with open(self.root / "export.log", "a", encoding="utf-8") as log:
            log.write(f'File: ./{UUIDS[0]}.png, suggested name: "again.png"\n')
        self.assert_fails(
            rf"line 4 lists a missing PNG file: '{UUIDS[1]}\.png'",
            rf"line 5 lists '{UUIDS[0]}\.png' more than once",
            r"not listed in export\.log: 'extra\.png', 'nested/Other\.Png'",
        )

    def test_non_png_attachments_and_log_are_preserved(self):
        """Only PNGs are renamed; other exported attachments keep generated names."""
        self.export([(f"{UUIDS[0]}.png", "login.png"), (f"{UUIDS[1]}.txt", "console.txt")])
        (self.root / "manifest.json").write_text("[]")
        log = (self.root / "export.log").read_bytes()
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(sorted(self.tree()), sorted(["export.log", "login.png", "manifest.json", f"{UUIDS[1]}.txt"]))
        self.assertEqual((self.root / "export.log").read_bytes(), log)

    def test_empty_export_is_a_no_op(self):
        """An export without PNGs is left for the upload step to report."""
        self.export([])
        status, stdout, _ = self.run_main()
        self.assertEqual(status, 0)
        self.assertIn("Renamed 0 PNG attachment(s).", stdout)

    def test_environment_must_name_a_directory(self):
        """Reject a missing, blank, or non-directory export path before reading anything."""
        for value in ("", "  ", str(self.base / "missing"), __file__):
            with self.subTest(value=value), patch.dict(os.environ, {"IOS_CI_SCREENSHOTS_PATH": value}):
                self.assert_fails(r"IOS_CI_SCREENSHOTS_PATH")
        with patch.dict(os.environ, clear=True):
            self.assert_fails(r"IOS_CI_SCREENSHOTS_PATH must be set")

    def test_nested_relative_and_absolute_logged_paths_stay_in_their_directory(self):
        """Nested exports rename in place, with collisions scoped to each directory."""
        self.export([
            (f"Login Tests/{UUIDS[0]}.png", f"screen_1_{UUIDS[0]}.png"),
            (f"Settings/{UUIDS[1]}.png", f"screen_1_{UUIDS[1]}.png"),
            (f"{UUIDS[2]}.png", f"screen_1_{UUIDS[2]}.png"),
        ])
        log = self.root / "export.log"
        log.write_text(log.read_text().replace(f"File: {UUIDS[2]}", f"File: {self.root}/{UUIDS[2]}"))
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(sorted(self.tree()), [
            "Login Tests/screen.png", "Settings/screen.png", "export.log", "screen.png",
        ])

    def test_paths_escaping_the_export_tree_are_rejected(self):
        """Never act on files outside IOS_CI_SCREENSHOTS_PATH."""
        outside = self.base / "outside.png"
        outside.write_bytes(b"png")
        self.export([], extra="".join(
            f'File: {value}, suggested name: "x.png"\n'
            for value in ("../outside.png", str(outside), "nested/../../outside.png", f"{self.root}/../outside.png")
        ))
        stderr = self.assert_fails(r"points outside the export tree: '\.\./outside\.png'")
        self.assertEqual(stderr.count("points outside"), 4)
        self.assertEqual(outside.read_bytes(), b"png")

    def test_symlinks_are_never_followed_or_renamed(self):
        """Reject PNG and directory symlinks, including those leading out of the tree."""
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "secret.png").write_bytes(b"png")
        self.export([(f"{UUIDS[0]}.png", "ok.png")])
        (self.root / f"{UUIDS[1]}.png").symlink_to(outside / "secret.png")
        (self.root / "linked").symlink_to(outside, target_is_directory=True)
        with open(self.root / "export.log", "a", encoding="utf-8") as log:
            log.write(f'File: {UUIDS[1]}.png, suggested name: "link.png"\n')
            log.write('File: linked/secret.png, suggested name: "secret.png"\n')
        self.assert_fails(
            rf"Refusing symlink or special file in the export tree: '{UUIDS[1]}\.png'",
            r"Refusing symlink or special file in the export tree: 'linked'",
            r"missing PNG file: 'linked/secret\.png'",
        )
        self.assertTrue((self.root / f"{UUIDS[1]}.png").is_symlink())
        (self.root / f"{UUIDS[1]}.png").unlink()
        (self.root / "linked").unlink()
        os.mkfifo(self.root / "pipe.png")
        self.assert_fails(r"special file in the export tree: 'pipe\.png'")
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["secret.png"])

    def test_export_log_symlink_is_rejected(self):
        """Do not read an export log that points elsewhere."""
        (self.base / "other.log").write_text("")
        (self.root / "export.log").symlink_to(self.base / "other.log")
        self.assert_fails(r"export log does not exist")

    def test_rename_failure_reports_progress(self):
        """Unexpected filesystem failures after validation say how far renaming got."""
        self.export([(f"{UUIDS[0]}.png", "a.png"), (f"{UUIDS[1]}.png", "b.png")])
        real = os.rename
        calls = []

        def rename(source, destination):
            calls.append(source)
            if len(calls) == 2:
                raise PermissionError("denied")
            real(source, destination)

        with patch.object(attachments.os, "rename", side_effect=rename):
            status, _, stderr = self.run_main()
        self.assertEqual(status, 1)
        self.assertRegex(stderr, r"^::error::Renamed 1 of 2 attachments before failing: denied")


if __name__ == "__main__":
    unittest.main()
