# Copyright (c) 2026.
# valo.media GmbH
# All rights reserved.

"""Exercise signing phases on Linux using fake material and mocked Apple tools.

Run with python3 -m unittest discover -s actions/ios-ci -p 'test_*.py'.
No test invokes security, xcodebuild, or a real signing operation.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import os
import plistlib
import shlex
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import signing


class SigningTests(unittest.TestCase):
    """Check the signing contract and rollback using an isolated fake runner."""

    def setUp(self) -> None:
        """Create fictitious secrets, profile data, and a private runner environment."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.runner = self.base / "runner temp's"
        self.home = self.base / "home"
        self.runner.mkdir()
        self.home.mkdir()
        self.root = self.runner / "ios-ci-signing"
        self.env_file = self.base / "github-env"
        self.uuid = "12345678-1234-1234-1234-123456789ABC"
        self.certificate = b"fictitious distribution DER bytes"
        self.developer_certificate = b"fictitious developer DER bytes"
        self.identity_hash = hashlib.sha1(self.certificate).hexdigest().upper()
        developer_hash = hashlib.sha1(self.developer_certificate).hexdigest().upper()
        self.identity_name = "Apple Distribution: Example & Sons <CI> (TEAM12345A)"
        self.profile = {
            "UUID": self.uuid,
            "Name": "Example & Sons <Ad Hoc>",
            "TeamIdentifier": ["TEAM12345A"],
            "ApplicationIdentifierPrefix": ["TEAM12345A"],
            "ExpirationDate": datetime.now() + timedelta(days=30),
            "ProvisionedDevices": ["fictitious-device"],
            "Entitlements": {
                "application-identifier": "TEAM12345A.com.example.app",
                "com.apple.developer.team-identifier": "TEAM12345A",
                "get-task-allow": False,
            },
            "DeveloperCertificates": [self.certificate, self.developer_certificate],
        }
        self.identities = (
            f'  1) {"A" * 40} "Apple Distribution: Unrelated"\n'
            f'  2) {developer_hash} "Apple Development: Example"\n'
            f'  3) {self.identity_hash.lower()} "{self.identity_name}"\n'
            '     3 valid identities found\n'
        ).encode()
        login = self.home / "Library/Keychains/login.keychain-db"
        login.parent.mkdir(parents=True)
        login.write_bytes(b"unrelated login keychain")
        shared = self.home / "shared keychain.keychain-db"
        shared.write_bytes(b"unrelated shared keychain")
        self.original_search_list = [str(login), str(shared)]
        self.search_list = self.original_search_list.copy()
        self.commands = []
        self.failures = set()
        environment = {
            "RUNNER_TEMP": str(self.runner),
            "HOME": str(self.home),
            "GITHUB_ENV": str(self.env_file),
            "IOS_DISTRIBUTION_CERTIFICATE_BASE64": base64.b64encode(b"fake p12").decode(),
            "IOS_DISTRIBUTION_CERTIFICATE_PASSWORD": "fictitious-p12-password",
            "IOS_ADHOC_PROVISIONING_PROFILE_BASE64": base64.b64encode(b"fake cms").decode(),
            "IOS_CI_WORKSPACE": "Example App.xcworkspace",
            "IOS_CI_SCHEME": "Example App",
        }
        self.environment = patch.dict(os.environ, environment, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.process = patch.object(signing.subprocess, "run", side_effect=self._run)
        self.process.start()
        self.addCleanup(self.process.stop)
        self.password = patch.object(signing.secrets, "token_urlsafe", return_value="fake-keychain-password")
        self.password.start()
        self.addCleanup(self.password.stop)

    def _journal(self) -> dict:
        return json.loads((self.root / "cleanup.json").read_text())

    def _installed(self) -> Path:
        return self.home / "Library/MobileDevice/Provisioning Profiles" / f"{self.uuid}.mobileprovision"

    def _run(self, arguments: list[str], **kwargs) -> subprocess.CompletedProcess:
        expected = {"check": True} if arguments[0] == "xcodebuild" else {"check": True, "capture_output": True}
        self.assertEqual(kwargs, expected)
        self.commands.append(arguments)
        operation = arguments[1]
        if operation == "list-keychains" and "-s" in arguments:
            requested = arguments[5:]
            operation = "restore-search" if requested == self.original_search_list else "add-search"
        if operation in self.failures:
            raise subprocess.CalledProcessError(
                1, arguments, output=b"sensitive stdout", stderr=b"sensitive stderr"
            )
        output = b""
        if operation == "cms":
            journal = self._journal()
            self.assertEqual(journal["paths"]["certificate"], "certificate.p12")
            self.assertEqual(journal["paths"]["profile"], "profile.mobileprovision")
            output = plistlib.dumps(self.profile)
        elif operation == "create-keychain":
            self.assertTrue(self._journal()["keychain_attempted"])
            self.assertEqual(self._journal()["search_list"], self.original_search_list)
            Path(arguments[-1]).write_bytes(b"fake keychain")
            self.search_list.append(arguments[-1])
        elif operation == "find-identity":
            output = self.identities
        elif operation == "list-keychains":
            output = "\n".join(f'    "{path}"' for path in self.search_list).encode()
        elif operation in {"add-search", "restore-search"}:
            self.assertEqual(self._journal()["search_list"], self.original_search_list)
            self.search_list = arguments[5:]
        elif operation == "delete-keychain":
            Path(arguments[-1]).unlink(missing_ok=True)
        elif operation == "archive":
            archive_path = Path(arguments[arguments.index("-archivePath") + 1])
            self.assertEqual(self._journal()["paths"]["archive"], archive_path.name)
            archive_path.mkdir()
            (archive_path / "fake-app").write_bytes(b"fake archive")
        elif operation == "-exportArchive":
            export_path = Path(arguments[arguments.index("-exportPath") + 1])
            self.assertEqual(self._journal()["paths"]["ipa"], export_path.name)
            (export_path / "Example.ipa").write_bytes(b"fake ipa")
        return subprocess.CompletedProcess(arguments, 0, stdout=output, stderr=b"")

    def _setup(self) -> dict[str, str]:
        signing.setup()
        values = dict(line.split("=", 1) for line in self.env_file.read_text().splitlines())
        os.environ.update(values)
        return values

    def _main(self, phase: str) -> tuple[int, str]:
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = signing.main([phase])
        return result, output.getvalue()

    def test_setup_selects_matching_distribution_identity_and_exports_values(self) -> None:
        """Export the matching distribution certificate and all caller hook values."""
        values = self._setup()
        self.assertEqual(values, {
            "IOS_CI_SIGNING_KEYCHAIN": str(self.root / "signing.keychain-db"),
            "IOS_CI_CODE_SIGN_IDENTITY": self.identity_name,
            "IOS_CI_CODE_SIGN_IDENTITY_SHA1": self.identity_hash,
            "IOS_CI_PROVISIONING_PROFILE_UUID": self.uuid,
            "IOS_CI_PROVISIONING_PROFILE_NAME": "Example & Sons <Ad Hoc>",
            "IOS_CI_DEVELOPMENT_TEAM_ID": "TEAM12345A",
            "IOS_CI_BUNDLE_IDENTIFIER": "com.example.app",
            "IOS_CI_ARCHIVE_PATH": str(self.root / "App.xcarchive"),
            "IOS_CI_IPA_PATH": str(self.root / "ipa"),
        })
        self.assertEqual(self._installed().read_bytes(), b"fake cms")
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        for name in ("certificate.p12", "profile.mobileprovision", "cleanup.json"):
            self.assertEqual((self.root / name).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self._installed().stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.search_list, [values["IOS_CI_SIGNING_KEYCHAIN"], *self.original_search_list])
        import_command = next(command for command in self.commands if command[1] == "import")
        self.assertNotIn("-A", import_command)
        self.assertEqual(import_command[import_command.index("-T") + 1:], ["/usr/bin/codesign"])
        partition_command = next(command for command in self.commands if command[1] == "set-key-partition-list")
        self.assertIn("apple-tool:,apple:,codesign:", partition_command)
        self.assertIn("-s", partition_command)
        self.assertIn("fake-keychain-password", partition_command)
        find_command = next(command for command in self.commands if command[1] == "find-identity")
        self.assertEqual(find_command[2:5], ["-v", "-p", "codesigning"])
        self.assertFalse(any("default-keychain" in command for command in self.commands))
        self.assertFalse(any(command[0] == "openssl" for command in self.commands))

    def test_archive_only_adds_keychain_not_global_signing_settings(self) -> None:
        """Quote the keychain path without applying app signing to dependency targets."""
        self._setup()
        signing.archive()
        arguments = self.commands[-1]
        self.assertEqual(arguments[:-1], [
            "xcodebuild", "archive", "-workspace", "Example App.xcworkspace",
            "-scheme", "Example App", "-destination", "generic/platform=iOS",
            "-archivePath", str(self.root / "App.xcarchive"),
        ])
        flag_name, flags = arguments[-1].split("=", 1)
        self.assertEqual(flag_name, "OTHER_CODE_SIGN_FLAGS")
        self.assertEqual(shlex.split(flags), ["--keychain", str(self.root / "signing.keychain-db")])
        self.assertFalse(any(argument.startswith((
            "CODE_SIGN_IDENTITY=", "DEVELOPMENT_TEAM=", "PROVISIONING_PROFILE", "CODE_SIGN_STYLE="
        )) for argument in arguments))

    def test_export_options_are_escaped_plist_and_use_selected_hash(self) -> None:
        """Generate export options with plistlib, including escaped XML metacharacters."""
        self._setup()
        signing.archive()
        signing.export()
        options_path = self.root / "export-options.plist"
        xml = options_path.read_bytes()
        self.assertIn(b"&lt;none&gt;", xml)
        self.assertEqual(plistlib.loads(xml), {
            "method": "ad-hoc", "signingStyle": "manual", "teamID": "TEAM12345A",
            "signingCertificate": self.identity_hash,
            "provisioningProfiles": {"com.example.app": self.uuid},
            "compileBitcode": False, "stripSwiftSymbols": True, "thinning": "<none>",
        })
        self.assertEqual(self.commands[-1], [
            "xcodebuild", "-exportArchive", "-archivePath", str(self.root / "App.xcarchive"),
            "-exportOptionsPlist", str(options_path), "-exportPath", str(self.root / "ipa"),
        ])
        self.assertTrue((self.root / "ipa/Example.ipa").is_file())

    def test_missing_and_malformed_secrets_fail_explicitly(self) -> None:
        """Reject absent secrets and non-strict base64 before invoking Apple tools."""
        for name in (
            "IOS_DISTRIBUTION_CERTIFICATE_BASE64", "IOS_ADHOC_PROVISIONING_PROFILE_BASE64"
        ):
            for value in (None, "", "!bad!", "Zm9v\n", "Zm9v ", "café"):
                with self.subTest(name=name, value=value), patch.dict(os.environ):
                    if value is None:
                        os.environ.pop(name)
                    else:
                        os.environ[name] = value
                    result, output = self._main("setup")
                    self.assertEqual(result, 1)
                    self.assertIn(name, output)
                    self.assertFalse(self.root.exists())
                    self.assertEqual(self.commands, [])

    def test_password_can_be_empty_or_absent(self) -> None:
        """Support passwordless PKCS#12 files without treating the password as required."""
        for password in (None, ""):
            with self.subTest(password=password), patch.dict(os.environ):
                if password is None:
                    os.environ.pop("IOS_DISTRIBUTION_CERTIFICATE_PASSWORD")
                else:
                    os.environ["IOS_DISTRIBUTION_CERTIFICATE_PASSWORD"] = password
                signing.setup()
                command = next(command for command in reversed(self.commands) if command[1] == "import")
                self.assertEqual(command[command.index("-P") + 1], "")
                signing.cleanup()

    def test_invalid_profiles_fail_and_remove_partial_material(self) -> None:
        """Reject expired, non-ad-hoc, wildcard, incomplete, and unsafe profiles."""
        original = copy.deepcopy(self.profile)
        variants = [
            {"ExpirationDate": datetime.now() - timedelta(seconds=1)},
            {"ExpirationDate": "tomorrow"},
            {"ProvisionedDevices": []},
            {"ProvisionedDevices": "not-a-list"},
            {"ProvisionedDevices": [""]},
            {"ProvisionsAllDevices": True},
            {"ProvisionsAllDevices": 1},
            {"Entitlements": {**original["Entitlements"], "get-task-allow": True}},
            {"Entitlements": {**original["Entitlements"], "get-task-allow": 0}},
            {"Entitlements": {"application-identifier": "TEAM12345A.com.example.app"}},
            {"Entitlements": []},
            {"Entitlements": {**original["Entitlements"], "application-identifier": "TEAM12345A.*"}},
            {"Entitlements": {**original["Entitlements"], "application-identifier": "OTHER.com.example.app"}},
            {"Entitlements": {**original["Entitlements"], "application-identifier": "TEAM12345A."}},
            {"Entitlements": {**original["Entitlements"], "com.apple.developer.team-identifier": "OTHER"}},
            {"Name": "Profile\nINJECTED=value"},
            {"Name": "Profile\rINJECTED=value"},
            {"Name": "Profile\u2028INJECTED=value"},
            {"UUID": "../../unrelated"},
            {"TeamIdentifier": []},
            {"TeamIdentifier": ["TEAM12345A", "OTHER"]},
            {"TeamIdentifier": "TEAM12345A"},
            {"DeveloperCertificates": []},
            {"DeveloperCertificates": ["not DER bytes"]},
            {"DeveloperCertificates": [b""]},
        ]
        for index, variant in enumerate(variants):
            with self.subTest(variant=index):
                self.profile = {**original, **variant}
                with self.assertRaises(signing.SigningError):
                    signing.setup()
                self.assertFalse(self.root.exists())
                self.assertFalse(self._installed().exists())
        for field in (
            "UUID", "Name", "TeamIdentifier", "ExpirationDate", "ProvisionedDevices",
            "DeveloperCertificates", "Entitlements"
        ):
            with self.subTest(missing=field):
                self.profile = copy.deepcopy(original)
                del self.profile[field]
                with self.assertRaises(signing.SigningError):
                    signing.setup()
                self.assertFalse(self.root.exists())

    def test_profile_plist_must_parse_and_be_a_dictionary(self) -> None:
        """Handle invalid CMS plist content without printing that content."""
        for content in (b"not a plist", b"<?xml invalid", plistlib.dumps(["not a profile"])):
            with self.subTest(content=content):
                with patch.object(signing.subprocess, "run", return_value=subprocess.CompletedProcess(
                    ["security"], 0, stdout=content, stderr=b""
                )):
                    result, output = self._main("setup")
                self.assertEqual(result, 1)
                self.assertNotIn("not a plist", output)
                self.assertFalse(self.root.exists())

    def test_legacy_application_prefix_can_differ_from_team(self) -> None:
        """Derive the bundle from a declared legacy app prefix rather than the team."""
        self.profile["ApplicationIdentifierPrefix"] = ["LEGACY1234"]
        self.profile["Entitlements"]["application-identifier"] = "LEGACY1234.com.example.app"
        values = self._setup()
        self.assertEqual(values["IOS_CI_BUNDLE_IDENTIFIER"], "com.example.app")
        self.assertEqual(values["IOS_CI_DEVELOPMENT_TEAM_ID"], "TEAM12345A")

    def test_no_valid_identity_or_mismatched_certificate_fails(self) -> None:
        """Require a valid imported identity whose DER hash appears in the profile."""
        for identities, expected in (
            (b"0 valid identities found", "no valid code-signing identity"),
            (f'  1) {"F" * 40} "Apple Distribution: Other"\n'.encode(), "matches the profile"),
            (f'  1) {self.identity_hash} "Invalid" (CSSMERR_TP_CERT_EXPIRED)\n'.encode(), "no valid"),
        ):
            with self.subTest(expected=expected):
                self.identities = identities
                with self.assertRaisesRegex(signing.SigningError, expected):
                    signing.setup()
                self.assertFalse(self.root.exists())
                self.assertEqual(self.search_list, self.original_search_list)

    def test_identity_and_environment_values_must_be_single_line(self) -> None:
        """Reject control characters in identity names, paths, and caller inputs."""
        self.identities = f'  1) {self.identity_hash} "Bad\x00identity"\n'.encode()
        with self.assertRaisesRegex(signing.SigningError, "single line"):
            signing.setup()
        self.assertFalse(self.root.exists())
        for name in ("RUNNER_TEMP", "GITHUB_ENV", "IOS_DISTRIBUTION_CERTIFICATE_PASSWORD"):
            with self.subTest(name=name), patch.dict(os.environ, {name: "invalid\nvalue"}):
                result, output = self._main("setup")
                self.assertEqual(result, 1)
                self.assertIn("single line", output)
                self.assertFalse(self.root.exists())
        self.identities = f'  1) {self.identity_hash} "Distribution"\n'.encode()
        self._setup()
        for name in ("IOS_CI_WORKSPACE", "IOS_CI_SCHEME"):
            with self.subTest(name=name), patch.dict(os.environ, {name: "invalid\nvalue"}):
                with self.assertRaisesRegex(signing.SigningError, "single line"):
                    signing.archive()
        with patch.dict(os.environ, {"IOS_CI_DEVELOPMENT_TEAM_ID": "invalid\nvalue"}):
            with self.assertRaisesRegex(signing.SigningError, "single line"):
                signing.export()

    def test_cleanup_restores_search_list_and_removes_owned_outputs(self) -> None:
        """Restore existing keychains and remove all owned signing and build material."""
        self._setup()
        signing.archive()
        signing.export()
        unrelated = self._installed().with_name("unrelated.mobileprovision")
        unrelated.write_bytes(b"unrelated profile")
        signing.cleanup()
        signing.cleanup()
        self.assertEqual(self.search_list, self.original_search_list)
        self.assertFalse(self.root.exists())
        self.assertFalse(self._installed().exists())
        self.assertEqual(unrelated.read_bytes(), b"unrelated profile")
        for path in self.original_search_list:
            self.assertTrue(Path(path).is_file())
        self.assertFalse(any("default-keychain" in command for command in self.commands))

    def test_cleanup_restores_an_empty_search_list(self) -> None:
        """Preserve the distinction between an empty list and an unmodified list."""
        self.original_search_list = []
        self.search_list = []
        self._setup()
        signing.cleanup()
        self.assertEqual(self.search_list, [])
        self.assertIn(["security", "list-keychains", "-d", "user", "-s"], self.commands)

    def test_failed_setup_cleans_up_after_each_subprocess_stage(self) -> None:
        """Remove partial material when any native setup command fails."""
        for operation in (
            "cms", "create-keychain", "set-keychain-settings", "unlock-keychain", "import",
            "set-key-partition-list", "find-identity", "list-keychains", "add-search"
        ):
            with self.subTest(operation=operation):
                self.failures = {operation}
                result, output = self._main("setup")
                self.assertEqual(result, 1)
                for sensitive in (
                    "sensitive stdout", "sensitive stderr", "fictitious-p12-password",
                    "fake-keychain-password", "fake p12", "fake cms", str(self.root)
                ):
                    self.assertNotIn(sensitive, output)
                self.assertFalse(self.root.exists())
                self.assertFalse(self._installed().exists())
                self.assertEqual(self.search_list, self.original_search_list)

    def test_failed_create_or_search_mutation_is_journaled_before_call(self) -> None:
        """Rollback native commands that mutate successfully before reporting failure."""
        for operation in ("create-keychain", "list-keychains"):
            with self.subTest(operation=operation):
                def fail_after_mutation(arguments, **kwargs):
                    result = self._run(arguments, **kwargs)
                    if arguments[1] == operation and (
                        operation != "list-keychains" or str(self.root / "signing.keychain-db") in arguments
                    ):
                        raise subprocess.CalledProcessError(1, arguments, stderr=b"private failure")
                    return result

                with patch.object(signing.subprocess, "run", side_effect=fail_after_mutation):
                    result, output = self._main("setup")
                self.assertEqual(result, 1)
                self.assertNotIn("private failure", output)
                self.assertFalse(self.root.exists())
                self.assertEqual(self.search_list, self.original_search_list)
                self.assertTrue(any(command[1] == "delete-keychain" for command in self.commands))

    def test_initial_journal_failure_leaves_no_material(self) -> None:
        """Remove the exclusively claimed directory if journal bootstrap fails."""
        with patch.object(signing, "_save", side_effect=OSError("private detail")):
            result, output = self._main("setup")
        self.assertEqual(result, 1)
        self.assertNotIn("private detail", output)
        self.assertFalse(self.root.exists())
        self.assertEqual(self.commands, [])

    def test_partial_file_write_is_registered_before_failure(self) -> None:
        """Clean a partially written certificate even before any native command runs."""
        write = signing._write_new

        def fail_write(path, data):
            if path.name == "certificate.p12":
                self.assertEqual(self._journal()["paths"]["certificate"], path.name)
                write(path, data[:2])
                raise OSError("sensitive filesystem detail")
            write(path, data)

        with patch.object(signing, "_write_new", side_effect=fail_write):
            result, output = self._main("setup")
        self.assertEqual(result, 1)
        self.assertNotIn("sensitive filesystem detail", output)
        self.assertFalse(self.root.exists())
        self.assertEqual(self.commands, [])

    def test_failed_env_write_removes_installed_profile(self) -> None:
        """Rollback profile installation when publishing setup values fails."""
        self.env_file.mkdir()
        result, output = self._main("setup")
        self.assertEqual(result, 1)
        self.assertNotIn(str(self.env_file), output)
        self.assertFalse(self.root.exists())
        self.assertFalse(self._installed().exists())
        self.assertEqual(self.search_list, self.original_search_list)

    def test_profile_ownership_is_recorded_before_data_write(self) -> None:
        """Clean an exclusively created profile even if its ownership journal fails."""
        save = signing._save

        def fail_save(root, state):
            installed = state["installed_profile"]
            if installed and installed["file_id"]:
                self.assertEqual(self._installed().read_bytes(), b"")
                self.assertEqual(self._journal()["installed_profile"]["path"], str(self._installed()))
                raise OSError("fake journal failure")
            save(root, state)

        with patch.object(signing, "_save", side_effect=fail_save):
            result, _ = self._main("setup")
        self.assertEqual(result, 1)
        self.assertFalse(self._installed().exists())
        self.assertFalse(self.root.exists())

    def test_existing_directory_and_symlink_are_never_claimed_or_removed(self) -> None:
        """Refuse both setup and cleanup for an unrelated existing signing path."""
        unrelated = self.base / "unrelated"
        unrelated.mkdir()
        sentinel = unrelated / "keep"
        sentinel.write_bytes(b"keep")
        for kind in ("directory", "symlink", "file"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    self.root.symlink_to(unrelated, target_is_directory=True)
                elif kind == "file":
                    self.root.write_bytes(b"keep")
                else:
                    self.root.mkdir()
                    (self.root / "keep").write_bytes(b"keep")
                with self.assertRaisesRegex(signing.SigningError, "already exists"):
                    signing.setup()
                with self.assertRaises(signing.SigningError):
                    signing.cleanup()
                self.assertTrue(self.root.exists())
                self.assertEqual(sentinel.read_bytes(), b"keep")
                if kind != "directory":
                    self.root.unlink()
                else:
                    (self.root / "keep").unlink()
                    self.root.rmdir()

    def test_existing_profile_or_broken_symlink_is_never_overwritten(self) -> None:
        """Refuse an installed UUID collision without registering it as owned."""
        destination = self._installed()
        destination.parent.mkdir(parents=True)
        for symlink in (False, True):
            with self.subTest(symlink=symlink):
                if symlink:
                    destination.symlink_to(self.base / "missing")
                else:
                    destination.write_bytes(b"existing profile")
                with self.assertRaisesRegex(signing.SigningError, "refusing overwrite"):
                    signing.setup()
                self.assertTrue(os.path.lexists(destination))
                if not symlink:
                    self.assertEqual(destination.read_bytes(), b"existing profile")
                self.assertFalse(self.root.exists())
                destination.unlink()

    def test_profile_created_by_another_writer_is_not_deleted(self) -> None:
        """Handle a collision between the preflight check and exclusive creation."""
        open_file = os.open

        def collide(path, flags, *args, **kwargs):
            if Path(path) == self._installed():
                self._installed().write_bytes(b"other writer")
            return open_file(path, flags, *args, **kwargs)

        with patch.object(signing.os, "open", side_effect=collide):
            result, _ = self._main("setup")
        self.assertEqual(result, 1)
        self.assertEqual(self._installed().read_bytes(), b"other writer")
        self.assertFalse(self.root.exists())

    def test_replaced_installed_profile_is_not_deleted(self) -> None:
        """Check inode ownership rather than deleting an unrelated replacement."""
        self._setup()
        replacement = self._installed().with_name("replacement.mobileprovision")
        replacement.write_bytes(b"replacement")
        replacement.replace(self._installed())
        with self.assertRaisesRegex(signing.SigningError, "ownership changed"):
            signing.cleanup()
        self.assertEqual(self._installed().read_bytes(), b"replacement")
        self.assertEqual(self.search_list, self.original_search_list)
        self.assertFalse((self.root / "certificate.p12").exists())

    def test_cleanup_attempts_every_action_and_retains_journal_for_retry(self) -> None:
        """Keep cleaning after native and filesystem errors without leaking details."""
        self._setup()
        signing.archive()
        signing.export()
        self.failures = {"restore-search", "delete-keychain"}
        unlink = Path.unlink
        attempted = []

        def fail_unlink(path, *args, **kwargs):
            attempted.append(path)
            if path in {self._installed(), self.root / "certificate.p12"}:
                raise PermissionError("sensitive unlink error")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", autospec=True, side_effect=fail_unlink):
            result, output = self._main("cleanup")
        self.assertEqual(result, 1)
        for message in (
            "restore user keychain search list", "delete signing keychain",
            "remove installed profile", "remove temporary files"
        ):
            self.assertIn(message, output)
        self.assertNotIn("sensitive", output)
        self.assertIn(self._installed(), attempted)
        self.assertIn(self.root / "certificate.p12", attempted)
        self.assertFalse((self.root / "profile.mobileprovision").exists())
        self.assertFalse((self.root / "App.xcarchive").exists())
        self.assertFalse((self.root / "ipa").exists())
        self.assertTrue((self.root / "cleanup.json").exists())
        self.failures.clear()
        signing.cleanup()
        self.assertFalse(self.root.exists())
        self.assertFalse(self._installed().exists())
        self.assertEqual(self.search_list, self.original_search_list)

    def test_setup_reports_cleanup_failures_without_exposing_secrets(self) -> None:
        """Report both setup and rollback failures while removing remaining material."""
        self.env_file.mkdir()
        self.failures = {"restore-search", "delete-keychain"}
        result, output = self._main("setup")
        self.assertEqual(result, 1)
        self.assertIn("Cleanup failed: restore", output)
        self.assertIn("Cleanup failed: delete", output)
        self.assertNotIn("sensitive", output)
        self.assertNotIn("password", output)
        self.assertFalse(self._installed().exists())
        self.assertFalse((self.root / "certificate.p12").exists())

    def test_unowned_phase_paths_and_nested_symlinks_do_not_touch_other_files(self) -> None:
        """Validate phase paths and avoid following symlinks during directory removal."""
        self._setup()
        unrelated = self.base / "unrelated"
        unrelated.mkdir()
        (unrelated / "keep").write_bytes(b"keep")
        for name in ("IOS_CI_SIGNING_KEYCHAIN", "IOS_CI_ARCHIVE_PATH", "IOS_CI_IPA_PATH"):
            with self.subTest(name=name), patch.dict(os.environ, {name: str(unrelated)}):
                with self.assertRaisesRegex(signing.SigningError, "owned signing path"):
                    signing.archive()
                with self.assertRaisesRegex(signing.SigningError, "owned signing path"):
                    signing.export()
        (self.root / "App.xcarchive").symlink_to(unrelated, target_is_directory=True)
        with self.assertRaises(signing.SigningError):
            signing.archive()
        signing.cleanup()
        self.assertEqual((unrelated / "keep").read_bytes(), b"keep")

    def test_invalid_journal_never_directs_cleanup_outside_owned_paths(self) -> None:
        """Reject a journal that points at an unrelated installed profile."""
        self._setup()
        unrelated = self.base / "unrelated.mobileprovision"
        unrelated.write_bytes(b"keep")
        journal = self._journal()
        journal["installed_profile"]["path"] = str(unrelated)
        (self.root / "cleanup.json").write_text(json.dumps(journal))
        with self.assertRaisesRegex(signing.SigningError, "manifest is missing or invalid"):
            signing.cleanup()
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertTrue((self.root / "certificate.p12").exists())

    def test_archive_and_export_stream_diagnostics_and_report_failure(self) -> None:
        """Inherit xcodebuild output streams and report failures without dumping argv."""
        self._setup()
        for phase, operation in (("archive", "archive"), ("export", "-exportArchive")):
            with self.subTest(phase=phase):
                self.failures = {operation}
                result, output = self._main(phase)
                self.assertEqual(result, 1)
                self.assertIn("see xcodebuild output above", output)
                self.assertNotIn(str(self.root), output)
                self.assertEqual(signing.subprocess.run.call_args.kwargs, {"check": True})
        self.failures.clear()
        signing.cleanup()

    def test_cli_rejects_unknown_phases_without_echoing_arguments(self) -> None:
        """Return usage errors without echoing potentially sensitive command input."""
        for arguments in ([], ["private-value"], ["setup", "private-value"]):
            with self.subTest(arguments=arguments):
                output = io.StringIO()
                with redirect_stderr(output):
                    self.assertEqual(signing.main(arguments), 2)
                self.assertNotIn("private-value", output.getvalue())
        self.assertEqual(self._main("cleanup"), (0, ""))


if __name__ == "__main__":
    unittest.main()
