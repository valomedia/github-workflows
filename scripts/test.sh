#!/usr/bin/env bash
#
# Copyright (c) 2026.
# valo.media GmbH
# All rights reserved.
#

# Run the shared workflow tests from the repository root, stopping on failure.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

node --test \
  actions/sematic-release/release.test.mts \
  actions/ios-ci/workflow.test.mts \
  actions/sftp-deploy/deploy.test.mts

PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \
  -s actions/ios-ci -p 'test_*.py'
