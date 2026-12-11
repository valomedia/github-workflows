#!/usr/bin/env bash
#
# Copyright (c) 2026.
# valo.media GmbH
# All rights reserved.
#

# Stage release output in two phases, called from the caller's repository root.
# Both phases require GITHUB_WORKSPACE for source validation.
# `screenshots` requires RUNNER_TEMP, GITHUB_OUTPUT, and SCREENSHOTS_PATH (may be empty).
# It snapshots screenshots before the build and writes directory=<staging path> to GITHUB_OUTPUT.
# `build` requires BUILD_ARTIFACT_PATH and RELEASE_FILES set to that staging path.
# It adds build output and creates build.zip and build.tar.gz for release publication.
set -euo pipefail

# Print the canonical path of an existing source directory inside the workspace.
# Reject the repository root, workflow tools, and Git metadata rather than publish them.
validate_directory() {
  local directory workspace
  directory="$(realpath -e -- "$1")"
  workspace="$(realpath -e -- "$GITHUB_WORKSPACE")"
  if [[ ! -d "$directory" || "$directory" != "$workspace/"* || "$directory" == "$workspace/.sematic-release-tools" || "$directory" == "$workspace/.sematic-release-tools/"* ]]; then
    echo '::error::Archive sources must be directories inside the caller repository, not its root or workflow tools.' >&2
    exit 1
  fi
  if [[ "$directory/" == *'/.git/'* || -n "$(find "$directory" -name .git -print -quit)" ]]; then
    echo '::error::Archive sources must not contain Git metadata.' >&2
    exit 1
  fi
  printf '%s\n' "$directory"
}

case "${1:-}" in
  screenshots)
    staging_directory="$(mktemp -d "$RUNNER_TEMP/sematic-release.XXXXXX")"
    mkdir "$staging_directory/payload"
    if [[ -n "$SCREENSHOTS_PATH" ]]; then
      directory="$(validate_directory "$SCREENSHOTS_PATH")"
      cp -a -- "$directory" "$staging_directory/payload/screenshots"
    fi
    printf 'directory=%s\n' "$staging_directory" >> "$GITHUB_OUTPUT"
    ;;
  build)
    directory="$(validate_directory "$BUILD_ARTIFACT_PATH")"
    cp -a -- "$directory" "$RELEASE_FILES/payload/build"
    cd -- "$RELEASE_FILES/payload"
    # Both formats preserve dotfiles, empty directories, and symlinks without following them.
    zip -q -r -y "$RELEASE_FILES/build.zip" .
    tar -czf "$RELEASE_FILES/build.tar.gz" .
    ;;
  *)
    echo 'Usage: archive.sh screenshots|build' >&2
    exit 1
    ;;
esac
