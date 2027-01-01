#!/usr/bin/env python3
#
# Copyright (c) 2026.
# valo.media GmbH
# All rights reserved.
#

"""Give exported xcresult PNG attachments readable names from the export log.

xcresulttool exports attachments under generated names and logs each suggested name, such as
``File: <UUID>.png, suggested name: "login-screen_1_<UUID>.png"``.
That file becomes ``login-screen.png`` in the same directory.
The whole plan is validated before anything moves, and no existing entry is overwritten.
Non-PNG attachments and export.log keep their names.
"""

from __future__ import annotations

import os
import re
import sys
import unicodedata
from pathlib import Path, PurePosixPath

_LOG = "export.log"
_ENTRY = re.compile(r'File:\s*(?P<file>.+?),\s*suggested name:\s*"(?P<suggested>.*)"\s*$')
_UUID = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
_GENERATED_SUFFIX = re.compile(rf"(?:_[0-9]+)?_{_UUID}$")
_PNG_EXTENSION = re.compile(r"\.png$", re.IGNORECASE)
# Far below the common 255-byte filename limit, leaving room for "-<n>.png".
_MAX_STEM_BYTES = 120
_FALLBACK = "attachment"


def readable_stem(suggested: str) -> str:
    """Return a lowercase, hyphenated filename stem without generated suffixes.

    Slugs such as ``login-screen`` are unchanged; ``Login Screen`` becomes ``login-screen``.
    """
    stem = _PNG_EXTENSION.sub("", unicodedata.normalize("NFC", suggested).strip())
    stem = _GENERATED_SUFFIX.sub("", stem)
    # Keep letters, combining marks, and numbers in any script; everything else separates words.
    stem = "".join(
        char if unicodedata.category(char)[0] in "LMN" else " "
        for char in unicodedata.normalize("NFC", stem.lower())
    )
    stem = "-".join(stem.split())
    stem = stem.encode()[:_MAX_STEM_BYTES].decode(errors="ignore").rstrip("-")
    return stem or _FALLBACK


def _key(name: str) -> str:
    """Compare names as macOS's default case- and normalization-insensitive APFS does."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def _is_png(name: str) -> bool:
    return name.lower().endswith(".png")


def _inventory(root: Path) -> tuple[set[PurePosixPath], dict[PurePosixPath, set[str]], set[PurePosixPath]]:
    """Return regular PNG files, reserved entry names per directory, and unsafe entries.

    Directory symlinks are never followed; they, PNG symlinks, and special PNG files are rejected
    instead, because the artifact upload could follow them outside the export tree.
    """
    pngs: set[PurePosixPath] = set()
    reserved: dict[PurePosixPath, set[str]] = {}
    unsafe: set[PurePosixPath] = set()

    def fail(error: OSError) -> None:
        raise error

    for directory, directories, files in os.walk(root, onerror=fail):
        parent = PurePosixPath(Path(directory).relative_to(root).as_posix())
        reserved[parent] = {_key(name) for name in directories + files}
        for name in directories + files:
            path = parent / name
            entry = os.path.join(directory, name)
            if os.path.islink(entry):
                if name in directories or _is_png(name):
                    unsafe.add(path)
            elif name in files and _is_png(name):
                (pngs if os.path.isfile(entry) else unsafe).add(path)
    return pngs, reserved, unsafe


def _relative(root: Path, value: str) -> PurePosixPath | None:
    """Return a logged file path relative to root, or None if it could escape root."""
    path = PurePosixPath(value)
    if path.is_absolute():
        for base in dict.fromkeys((os.path.abspath(root), os.path.realpath(root))):
            if os.path.commonpath([base, value]) == base:
                path = PurePosixPath(os.path.relpath(value, base))
                break
        else:
            return None
    if not path.parts or path == PurePosixPath(".") or ".." in path.parts:
        return None
    return path


def plan(root: Path) -> list[tuple[Path, Path]]:
    """Validate the export and return (source, destination) renames in log order.

    Raise ValueError listing every problem, so invalid input never causes partial renames.
    """
    log = root / _LOG
    if log.is_symlink() or not log.is_file():
        raise ValueError(f"Attachment export log does not exist: {str(log)!r}.")
    try:
        # Not splitlines(): attachment names may contain other Unicode line separators.
        lines = log.read_text(encoding="utf-8").split("\n")
    except UnicodeDecodeError as error:
        raise ValueError(f"Attachment export log is not UTF-8: {str(log)!r}.") from error

    pngs, reserved, unsafe = _inventory(root)
    problems = [f"Refusing symlink or special file in the export tree: {str(path)!r}." for path in sorted(unsafe)]
    seen: set[PurePosixPath] = set()
    moves: list[tuple[Path, Path]] = []
    for number, line in enumerate(lines, 1):
        match = _ENTRY.search(line)
        if not match:
            if "suggested name:" in line:
                problems.append(f"Unrecognized {_LOG} line {number}: {line.strip()!r}.")
            continue
        value = match.group("file").strip()
        if not _is_png(value):
            continue
        source = _relative(root, value)
        if source is None:
            problems.append(f"{_LOG} line {number} points outside the export tree: {value!r}.")
            continue
        if source in seen:
            problems.append(f"{_LOG} line {number} lists {str(source)!r} more than once.")
            continue
        seen.add(source)
        if source in unsafe:
            continue
        if source not in pngs:
            problems.append(f"{_LOG} line {number} lists a missing PNG file: {str(source)!r}.")
            continue

        names = reserved[source.parent]
        stem, suffix = readable_stem(match.group("suggested")), 1
        while True:
            name = f"{stem}.png" if suffix == 1 else f"{stem}-{suffix}.png"
            # Only the exact current name may be kept; case variants may be other files.
            if name == source.name or _key(name) not in names:
                break
            suffix += 1
        names.add(_key(name))
        if name != source.name:
            moves.append((root / source, root / source.parent / name))

    unmatched = sorted(str(path) for path in pngs - seen)
    if unmatched:
        problems.append(f"PNG attachments not listed in {_LOG}: {', '.join(map(repr, unmatched))}.")
    if problems:
        raise ValueError("\n".join(problems))
    return moves


def rename() -> None:
    """Rename the attachments in IOS_CI_SCREENSHOTS_PATH after validating the whole plan."""
    value = os.environ.get("IOS_CI_SCREENSHOTS_PATH", "")
    if not value.strip():
        raise ValueError("IOS_CI_SCREENSHOTS_PATH must be set.")
    root = Path(value)
    if not root.is_dir():
        raise ValueError(f"IOS_CI_SCREENSHOTS_PATH is not a directory: {value!r}.")

    moves = plan(root)
    for done, (source, destination) in enumerate(moves):
        try:
            if os.path.lexists(destination):
                raise FileExistsError(f"{str(destination)!r} appeared during renaming")
            os.rename(source, destination)
        except OSError as error:
            raise OSError(f"Renamed {done} of {len(moves)} attachments before failing: {error}") from error
        print(f"Renamed {str(source.relative_to(root))!r} to {str(destination.relative_to(root))!r}.")
    print(f"Renamed {len(moves)} PNG attachment(s).")


def main() -> int:
    """Run renaming with actionable runner diagnostics on failure."""
    try:
        rename()
    except (ValueError, OSError) as error:
        for line in str(error).splitlines():
            print(f"::error::{line}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        # Never fail midway through renaming because the runner cannot print a filename.
        stream.reconfigure(errors="backslashreplace")
    sys.exit(main())
