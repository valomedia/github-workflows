#!/usr/bin/env python3
#
# Copyright (c) 2026.
# valo.media GmbH
# All rights reserved.
#

"""Manage isolated, single-profile ad-hoc signing on a macOS runner.

Use setup, the caller's app-target configuration hook, archive, export, then cleanup.
Python's standard library handles plists and certificate hashes without extra tools.
Only security and xcodebuild require macOS.
Secret-bearing security output stays private; xcodebuild diagnostics stream to CI logs.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import plistlib
import re
import secrets
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from xml.parsers.expat import ExpatError


_DIRECTORY = "ios-ci-signing"
_MANIFEST = "cleanup.json"
_PATHS = {
    "certificate": "certificate.p12",
    "profile": "profile.mobileprovision",
    "keychain": "signing.keychain-db",
    "archive": "App.xcarchive",
    "ipa": "ipa",
    "options": "export-options.plist",
}
_UUID = re.compile(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")
_HASH = re.compile(r"[0-9A-Fa-f]{40}")
_IDENTITY = re.compile(r'^\s*\d+\)\s+([0-9A-Fa-f]{40})\s+"(.+)"\s*$')
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


class SigningError(RuntimeError):
    """Report a signing failure using a message safe for CI logs."""


def _line(value: object, label: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not value and not empty):
        raise SigningError(f"{label} is required.")
    if _CONTROLS.search(value):
        raise SigningError(f"{label} must be a single line without control characters.")
    return value


def _env(name: str, *, empty: bool = False) -> str:
    return _line(os.environ.get(name, ""), name, empty=empty)


def _absolute_env(name: str) -> Path:
    path = Path(_env(name))
    if not path.is_absolute():
        raise SigningError(f"{name} must be an absolute path.")
    return path


def _root() -> Path:
    return _absolute_env("RUNNER_TEMP") / _DIRECTORY


def _profile_directory() -> Path:
    return _absolute_env("HOME") / "Library/MobileDevice/Provisioning Profiles"


def _run(arguments: list[str], label: str) -> bytes:
    try:
        return subprocess.run(
            arguments, check=True, capture_output=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        # Exceptions can include password-bearing argv and sensitive tool output.
        raise SigningError(f"{label} failed; subprocess output suppressed.") from None


def _xcodebuild(arguments: list[str], label: str) -> None:
    # Archive/export steps receive no certificate passwords or base64 secrets.
    # Keep native diagnostics visible instead of hiding actionable build failures.
    try:
        subprocess.run(arguments, check=True)
    except (OSError, subprocess.CalledProcessError):
        raise SigningError(f"{label} failed; see xcodebuild output above.") from None


def _decode(name: str) -> bytes:
    value = _env(name)
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise SigningError(f"{name} must contain strict base64.") from None
    if not decoded:
        raise SigningError(f"{name} must contain nonempty signing material.")
    return decoded


def _file_id(path: Path) -> list[int]:
    info = path.lstat()
    return [info.st_dev, info.st_ino]


def _write_new(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)


def _save(root: Path, state: dict) -> None:
    # Replace the journal atomically before touching any registered resource.
    # The directory itself is claimed with exclusive mkdir before this bootstrap.
    pending = root / "cleanup.next"
    _write_new(pending, json.dumps(state).encode("utf-8"))
    pending.replace(root / _MANIFEST)


def _valid_id(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(type(part) is int and part >= 0 for part in value)
    )


def _load(root: Path) -> dict:
    try:
        if root.is_symlink() or not root.is_dir():
            raise ValueError
        journal = root / _MANIFEST
        if journal.is_symlink():
            raise ValueError
        state = json.loads(journal.read_text(encoding="utf-8"))
        if (
            state["version"] != 1
            or state["directory_id"] != _file_id(root)
            or state["paths"] != _PATHS
            or type(state["keychain_attempted"]) is not bool
        ):
            raise ValueError
        search_list = state["search_list"]
        if search_list is not None:
            if not isinstance(search_list, list):
                raise ValueError
            for value in search_list:
                if not Path(_line(value, "Saved keychain path")).is_absolute():
                    raise ValueError
        installed = state["installed_profile"]
        if installed is not None:
            uuid = installed["uuid"]
            if not isinstance(uuid, str) or not _UUID.fullmatch(uuid):
                raise ValueError
            expected = _profile_directory() / f"{uuid}.mobileprovision"
            if installed["path"] != str(expected):
                raise ValueError
            if installed["file_id"] is not None and not _valid_id(installed["file_id"]):
                raise ValueError
        return state
    except (OSError, ValueError, TypeError, KeyError, SigningError):
        raise SigningError(
            "Cleanup manifest is missing or invalid; existing paths left untouched."
        ) from None


def _profile(data: bytes) -> dict:
    try:
        profile = plistlib.loads(data)
    except (ValueError, TypeError, OverflowError, ExpatError, plistlib.InvalidFileException):
        raise SigningError("Provisioning profile is not a valid plist.") from None
    if not isinstance(profile, dict):
        raise SigningError("Provisioning profile must be a dictionary.")
    entitlements = profile.get("Entitlements")
    devices = profile.get("ProvisionedDevices")
    if (
        not isinstance(entitlements, dict)
        or entitlements.get("get-task-allow") is not False
        or profile.get("ProvisionsAllDevices", False) is not False
        or not isinstance(devices, list)
        or not devices
    ):
        raise SigningError("An ad-hoc device provisioning profile is required.")
    for device in devices:
        _line(device, "Provisioned device identifier")
    expiration = profile.get("ExpirationDate")
    if not isinstance(expiration, datetime):
        raise SigningError("Provisioning profile expiration is required.")
    if expiration.tzinfo is None:
        expiration = expiration.replace(tzinfo=timezone.utc)
    if expiration <= datetime.now(timezone.utc):
        raise SigningError("Provisioning profile has expired.")
    uuid = _line(profile.get("UUID"), "Provisioning profile UUID")
    if not _UUID.fullmatch(uuid):
        raise SigningError("Provisioning profile UUID is invalid.")
    name = _line(profile.get("Name"), "Provisioning profile name")
    teams = profile.get("TeamIdentifier")
    if not isinstance(teams, list) or len(teams) != 1:
        raise SigningError("Exactly one provisioning profile team is required.")
    team = _line(teams[0], "Provisioning profile team")
    if not re.fullmatch(r"[A-Za-z0-9]+", team):
        raise SigningError("Provisioning profile team is invalid.")
    application = _line(
        entitlements.get("application-identifier"), "Profile application identifier"
    )
    prefix, separator, bundle = application.partition(".")
    prefixes = profile.get("ApplicationIdentifierPrefix", [team])
    if (
        not isinstance(prefixes, list)
        or prefix not in prefixes
        or not re.fullmatch(r"[A-Za-z0-9]+", prefix)
        or not separator
        or not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*", bundle)
    ):
        raise SigningError("Provisioning profile must have an explicit bundle identifier.")
    if entitlements.get("com.apple.developer.team-identifier", team) != team:
        raise SigningError("Provisioning profile team identifiers disagree.")
    certificates = profile.get("DeveloperCertificates")
    if (
        not isinstance(certificates, list)
        or not certificates
        or any(not isinstance(cert, bytes) or not cert for cert in certificates)
    ):
        raise SigningError("Provisioning profile DeveloperCertificates are required.")
    return {
        "uuid": uuid,
        "name": name,
        "team": team,
        "bundle": bundle,
        "hashes": {hashlib.sha1(cert).hexdigest().upper() for cert in certificates},
    }


def _select_identity(output: bytes, hashes: set[str]) -> tuple[str, str]:
    try:
        lines = output.decode("utf-8").splitlines()
    except UnicodeError:
        raise SigningError("Code-signing identities could not be decoded.") from None
    identities = []
    for line in lines:
        match = _IDENTITY.fullmatch(line)
        if match:
            identities.append((match[1].upper(), _line(match[2], "Signing identity name")))
    if not identities:
        raise SigningError("The imported certificate has no valid code-signing identity.")
    matching = [identity for identity in identities if identity[0] in hashes]
    if not matching:
        raise SigningError("No valid imported identity matches the profile certificates.")
    return next((item for item in matching if "Distribution" in item[1]), matching[0])


def _install_profile(root: Path, state: dict, uuid: str, data: bytes) -> None:
    destination = _profile_directory() / f"{uuid}.mobileprovision"
    if os.path.lexists(destination):
        raise SigningError("An installed profile with this UUID already exists; refusing overwrite.")
    state["installed_profile"] = {
        "uuid": uuid, "path": str(destination), "file_id": None
    }
    _save(root, state)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation also protects against a profile appearing after the check.
    # Record inode ownership before writing any signing data, including partial writes.
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        info = os.fstat(handle.fileno())
        state["installed_profile"]["file_id"] = [info.st_dev, info.st_ino]
        _save(root, state)
        handle.write(data)


def _remove(path: Path, failures: list[str]) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            # Continue across individual filesystem errors, including nested outputs.
            shutil.rmtree(path, onerror=lambda *_: failures.append("remove temporary files"))
        else:
            path.unlink(missing_ok=True)
    except OSError:
        failures.append("remove temporary files")


def _cleanup(root: Path, state: dict) -> list[str]:
    failures = []
    if state["search_list"] is not None:
        try:
            _run(
                ["security", "list-keychains", "-d", "user", "-s", *state["search_list"]],
                "Restore user keychain search list",
            )
        except SigningError:
            failures.append("restore user keychain search list")
    keychain = root / _PATHS["keychain"]
    if state["keychain_attempted"] and os.path.lexists(keychain):
        try:
            _run(["security", "delete-keychain", str(keychain)], "Delete signing keychain")
        except SigningError:
            failures.append("delete signing keychain")
    installed = state["installed_profile"]
    if installed is not None and installed["file_id"] is not None:
        path = Path(installed["path"])
        try:
            if os.path.lexists(path):
                if path.is_symlink() or _file_id(path) != installed["file_id"]:
                    failures.append("installed profile ownership changed; left untouched")
                else:
                    path.unlink()
        except OSError:
            failures.append("remove installed profile")
    try:
        for path in root.iterdir():
            if path.name not in {_MANIFEST, "cleanup.next"}:
                _remove(path, failures)
    except OSError:
        failures.append("enumerate temporary files")
    # Retain the non-secret journal for retry when any cleanup action fails.
    if not failures:
        _remove(root, failures)
    return failures


def setup() -> None:
    """Import secrets and export app-target signing values to GITHUB_ENV.

    Claim RUNNER_TEMP/ios-ci-signing exclusively and journal all resources first.
    Roll back failed setup without touching an existing directory or profile.
    An absent or empty certificate password supports passwordless PKCS#12 files.
    """
    certificate = _decode("IOS_DISTRIBUTION_CERTIFICATE_BASE64")
    profile_data = _decode("IOS_ADHOC_PROVISIONING_PROFILE_BASE64")
    certificate_password = _env("IOS_DISTRIBUTION_CERTIFICATE_PASSWORD", empty=True)
    github_env = _absolute_env("GITHUB_ENV")
    _profile_directory()
    root = _root()
    try:
        root.mkdir(mode=0o700)
    except FileExistsError:
        raise SigningError("Signing temporary directory already exists; refusing overwrite.") from None
    state = {
        "version": 1,
        "directory_id": None,
        "paths": _PATHS.copy(),
        "keychain_attempted": False,
        "search_list": None,
        "installed_profile": None,
    }
    try:
        state["directory_id"] = _file_id(root)
        _save(root, state)
        _write_new(root / _PATHS["certificate"], certificate)
        _write_new(root / _PATHS["profile"], profile_data)
        profile = _profile(_run(
            ["security", "cms", "-D", "-i", str(root / _PATHS["profile"])],
            "Decode provisioning profile",
        ))
        keychain = str(root / _PATHS["keychain"])
        keychain_password = secrets.token_urlsafe(32)
        try:
            search_list = shlex.split(_run(
                ["security", "list-keychains", "-d", "user"], "Read user keychain search list"
            ).decode("utf-8"))
        except (ValueError, UnicodeError):
            raise SigningError("User keychain search list could not be decoded.") from None
        for path in search_list:
            if not Path(_line(path, "User keychain path")).is_absolute():
                raise SigningError("User keychain search list contains a nonabsolute path.")
        # Creating a keychain can itself change the search list.
        # Snapshot it before creation, not merely before the explicit list update.
        state["search_list"] = search_list
        state["keychain_attempted"] = True
        _save(root, state)
        _run(["security", "create-keychain", "-p", keychain_password, keychain], "Create signing keychain")
        _run(["security", "set-keychain-settings", "-lut", "21600", keychain], "Configure signing keychain")
        _run(["security", "unlock-keychain", "-p", keychain_password, keychain], "Unlock signing keychain")
        _run([
            "security", "import", str(root / _PATHS["certificate"]), "-f", "pkcs12",
            "-k", keychain, "-P", certificate_password, "-T", "/usr/bin/codesign",
        ], "Import distribution certificate")
        _run([
            "security", "set-key-partition-list", "-S", "apple-tool:,apple:,codesign:",
            "-s", "-k", keychain_password, keychain,
        ], "Enable noninteractive signing")
        identity_hash, identity_name = _select_identity(_run(
            ["security", "find-identity", "-v", "-p", "codesigning", keychain],
            "Find valid code-signing identities",
        ), profile["hashes"])
        _run(
            ["security", "list-keychains", "-d", "user", "-s", keychain, *search_list],
            "Add signing keychain to user search list",
        )
        _install_profile(root, state, profile["uuid"], profile_data)
        values = {
            "IOS_CI_SIGNING_KEYCHAIN": keychain,
            "IOS_CI_CODE_SIGN_IDENTITY": identity_name,
            "IOS_CI_CODE_SIGN_IDENTITY_SHA1": identity_hash,
            "IOS_CI_PROVISIONING_PROFILE_UUID": profile["uuid"],
            "IOS_CI_PROVISIONING_PROFILE_NAME": profile["name"],
            "IOS_CI_DEVELOPMENT_TEAM_ID": profile["team"],
            "IOS_CI_BUNDLE_IDENTIFIER": profile["bundle"],
            "IOS_CI_ARCHIVE_PATH": str(root / _PATHS["archive"]),
            "IOS_CI_IPA_PATH": str(root / _PATHS["ipa"]),
        }
        lines = [f"{name}={_line(value, name)}\n" for name, value in values.items()]
        with github_env.open("a", encoding="utf-8") as handle:
            handle.writelines(lines)
    except BaseException:
        for failure in _cleanup(root, state):
            print(f"::error::Cleanup failed: {failure}.", file=sys.stderr)
        raise


def _phase_paths() -> dict[str, str]:
    root = _root()
    _load(root)
    paths = {}
    for key, name in (
        ("keychain", "IOS_CI_SIGNING_KEYCHAIN"),
        ("archive", "IOS_CI_ARCHIVE_PATH"),
        ("ipa", "IOS_CI_IPA_PATH"),
    ):
        value = _env(name)
        if value != str(root / _PATHS[key]) or Path(value).is_symlink():
            raise SigningError(f"{name} must reference its owned signing path.")
        paths[key] = value
    return paths


def archive() -> None:
    """Archive the caller-configured app without overriding dependency signing."""
    paths = _phase_paths()
    _xcodebuild([
        "xcodebuild", "archive", "-workspace", _env("IOS_CI_WORKSPACE"),
        "-scheme", _env("IOS_CI_SCHEME"), "-destination", "generic/platform=iOS",
        "-archivePath", paths["archive"],
        f"OTHER_CODE_SIGN_FLAGS=--keychain {shlex.quote(paths['keychain'])}",
    ], "Archive app")


def export() -> None:
    """Export an ad-hoc IPA directory using setup's selected certificate and profile."""
    paths = _phase_paths()
    identity = _env("IOS_CI_CODE_SIGN_IDENTITY_SHA1")
    uuid = _env("IOS_CI_PROVISIONING_PROFILE_UUID")
    if not _HASH.fullmatch(identity) or not _UUID.fullmatch(uuid):
        raise SigningError("Export requires setup's identity hash and profile UUID.")
    options = {
        "method": "ad-hoc",
        "signingStyle": "manual",
        "teamID": _env("IOS_CI_DEVELOPMENT_TEAM_ID"),
        "signingCertificate": identity,
        "provisioningProfiles": {_env("IOS_CI_BUNDLE_IDENTIFIER"): uuid},
        "compileBitcode": False,
        "stripSwiftSymbols": True,
        "thinning": "<none>",
    }
    options_path = _root() / _PATHS["options"]
    _write_new(options_path, plistlib.dumps(options))
    Path(paths["ipa"]).mkdir(mode=0o700)
    _xcodebuild([
        "xcodebuild", "-exportArchive", "-archivePath", paths["archive"],
        "-exportOptionsPlist", str(options_path), "-exportPath", paths["ipa"],
    ], "Export ad-hoc IPA")


def cleanup() -> None:
    """Attempt every cleanup operation and report failures without sensitive values.

    Restore the original user search list and remove only owned signing assets.
    A missing directory is a successful no-op; an unowned one is never removed.
    Keep the journal if cleanup fails so a later invocation can retry.
    """
    root = _root()
    if not os.path.lexists(root):
        return
    failures = _cleanup(root, _load(root))
    if failures:
        raise SigningError("Cleanup failed: " + "; ".join(failures) + ".")


def main(arguments: list[str] | None = None) -> int:
    """Run a signing phase and emit only sanitized diagnostics on failure."""
    arguments = sys.argv[1:] if arguments is None else arguments
    phases = {"setup": setup, "archive": archive, "export": export, "cleanup": cleanup}
    if len(arguments) != 1 or arguments[0] not in phases:
        print("Usage: signing.py setup|archive|export|cleanup", file=sys.stderr)
        return 2
    try:
        phases[arguments[0]]()
    except SigningError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    except Exception:
        # Filesystem and parser exceptions can also contain sensitive values.
        print("::error::Signing phase failed; diagnostic details suppressed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
