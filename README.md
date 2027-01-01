# valo.media GitHub Workflows

Reusable workflows shared across valo.media repositories.

Each one owns its concurrency group, so a caller needs no `concurrency:` block.
Groups are scoped to the calling repository,
so repositories sharing a workflow never queue behind each other.

Each one runs on a fixed OS version rather than a `-latest` runner label,
so a new OS version reaches callers only through a release of these workflows.

## `node-npm-ci.yml`

`build`, `check`, `lint`, `unit-tests`, and `integration-tests`.

| Input | What it does | Default |
| --- | --- | --- |
| `node-version` | Node.js every job sets up | Newest Node LTS |
| `build-command` | What `build` runs; empty skips it | `npm run build` |
| `build-artifact-path` | Directory `build` uploads as a `.zip` and a `.tar.gz` artifact; empty skips the upload | Nothing is uploaded |
| `build-artifact-name` | Name both artifacts get, before their extension | `node-build` |
| `check-command` | What `check` runs | The job does not run |
| `lint-command` | What `lint` runs; empty skips it | `npm run lint` |
| `unit-test-command` | What `unit-tests` runs | `NODE_ENV=test npm run test` |
| `integration-test-command` | What `integration-tests` runs | The job does not run |
| `integration-install-command` | Extra install before the integration tests, such as browser downloads | No install step |
| `concurrency-group` | Group this call joins; name one where two of your workflows call this on the same ref, or they cancel each other | This workflow and the caller's ref |
| `concurrency-cancel-in-progress` | Whether joining cancels the run it supersedes | `true` |

`build-artifact-path` is relative to the caller's repository
and has to be a directory inside it, not the repository root.
Each archive holds that directory under its own name,
so `dist/index.html` extracts to `dist/index.html`,
with hidden files, empty directories, and symlinks as they are.
Each archive is its own artifact, uploaded without the usual ZIP wrapper
and named `<build-artifact-name>.zip` or `<build-artifact-name>.tar.gz`,
so the name may only contain letters, digits, dots, underscores, and hyphens.
Download one with `actions/download-artifact` v8 or newer,
passing that full name,
and `skip-decompress: true` to keep the ZIP from being extracted.
When several calls in one run upload, such as a matrix,
give each its own `build-artifact-name`.

## `sematic-release.yml`

Creates a GitHub release from the exact `main` commit that triggered the caller.
Call it from a scheduled or manually dispatched workflow;
other events and branches fail rather than silently skipping.
The caller needs `actions: read` and `contents: write`.
No additional secret or npm publishing token is required.

The latest run of `ci-workflow` for that SHA on `main` must have completed successfully.
Missing, pending, failed, cancelled, or inaccessible CI fails CD before installation or build.
It does not wait for CI, so schedule CD after your normal CI window,
or dispatch it once CI has finished.
Then it installs dependencies with `npm ci --include=dev`,
runs optional release tests, preserves optional screenshots, builds, and releases.
A release test failure prevents the build and release.

| Input | What it does | Default |
| --- | --- | --- |
| `ci-workflow` | Caller CI workflow filename or ID whose latest run gates the release | `ci.yml` |
| `node-version` | Node.js used for release tests and the build | Newest Node LTS |
| `build-command` | Produces the release build; must not be empty | `npm run build` |
| `build-artifact-path` | Directory containing the build output; empty skips all asset uploads, including screenshots | `dist` |
| `release-test-command` | Release test command; empty skips release tests | No release tests |
| `release-install-command` | Extra install before enabled release tests, such as browser downloads | No install step |
| `release-screenshots-path` | Directory of screenshots to include; requires `release-test-command` | No screenshots |
| `concurrency-group` | Group this call joins; empty derives one | This workflow and `main` |

Set `build-artifact-path: ''` to release without uploaded assets.
CI verification, release tests, and the build still run;
screenshot staging and archiving are skipped.
GitHub's automatic source archives remain available.

When uploads are enabled, both path inputs select directories inside the caller's repository,
not its root, Git metadata, or the reserved `.sematic-release-tools` checkout.
A configured directory that does not exist fails the release.
Each release then has two assets, `<repository>-<version>.zip` and `<repository>-<version>.tar.gz`,
for example `froobnicator-1.2.3.zip` and `froobnicator-1.2.3.tar.gz`.
Both contain the build output under `build/`
and optional screenshots under `screenshots/`.
They preserve hidden files, empty directories, and symlinks without following the links.
Screenshots are copied before the build so build cleanup cannot remove them from the release.
Only select output intended for publication, including any hidden files and screenshots.

The workflow uses its own locked semantic-release tooling and release runtime,
not the caller's release dependencies or configuration.
Conventional Commits determine the next version and release notes:
`fix:` and `perf:` produce patches, `feat:` a minor, and breaking changes a major.
Tags use `v<version>`; the caller's `package.json` version is not used or changed.
It publishes on GitHub only, not npm, and does not comment on or label issues or PRs.
No release-worthy commits is a successful no-op after the CI, release tests, and build checks,
provided the last stable tag selected by semantic-release has a published GitHub release
with both completed archive assets when uploads are enabled
(or no previous release tag exists).
The current `build-artifact-path` setting determines whether baseline assets are required;
enabling uploads after an assetless release requires completing that baseline's archives
before a no-op can succeed.
A tag alone is not proof of publication:
semantic-release pushes it before creating the release and uploading assets.
If a retry finds a missing release, an unpublished draft,
or incomplete assets when uploads are enabled,
it fails with recovery guidance instead of reporting success.
Inspect the original run and restore the correct release notes from that tagged commit,
plus both archives if uploads are enabled.
Finish publication manually before retrying.
Preserve the tag and do not upload a later `main` build under an older version.
This check also applies to an existing release tag when first adopting the workflow.
API lookup failures must be resolved before the no-op can be verified.
If the run is already behind `main` when publication starts,
it fails rather than switching to an unverified commit;
start another run after CI passes for the new SHA.
Concurrency protects an active release from cancellation.
GitHub keeps at most one pending run, replacing it when a newer invocation arrives.
Use `sftp-deploy.yml` separately to deploy a release to SFTP.

Example caller, stored in the consuming repository's `.github/workflows/cd.yml`:

```yaml
name: CD
on:
  schedule:
    - cron: '21 3 * * 5'
  workflow_dispatch:

permissions:
  actions: read
  contents: write

jobs:
  release:
    # Replace <full-commit-sha> with the commit of a released workflow version.
    uses: valomedia/github-workflows/.github/workflows/sematic-release.yml@<full-commit-sha>
    with:
      ci-workflow: ci.yml
      build-artifact-path: dist
      release-install-command: npx playwright install --with-deps
      release-test-command: npm run test:release
      release-screenshots-path: test-results/screenshots
```

The repository's default branch must be `main` for the scheduled invocation.
For a manual invocation, select `main` in the dispatch dialog.
Omit the three `release-*` inputs when release tests are not needed.

## `sftp-deploy.yml`

Builds and deploys an existing tag by default;
set `deploy-head: true` to deploy the current HEAD of the caller's default branch instead.
It does not create tags or GitHub releases, upload assets, or run semantic-release.
Call it from `schedule` or `workflow_dispatch` on the default branch,
with `actions: read` and `contents: read` permissions.
The branch need not be named `main`.

The workflow captures default-branch HEAD when checking out the repository,
not the older event SHA of a queued run.
Tagged mode selects Git's nearest reachable tag using `git describe --tags --abbrev=0`,
including annotated and lightweight tags.
This is ancestry-based, not sorted by version number or tag timestamp;
a tag on an unrelated branch is not selected.
No reachable tag is an error, not a fallback to HEAD.
It builds the tag's exact commit and does not require CI or release assets.

HEAD mode requires the latest `ci-workflow` run for that exact SHA and default branch
to have completed successfully in the calling repository.
Missing, pending, failed, cancelled, PR, or inaccessible CI fails before dependency installation.
The workflow does not wait for CI.
CI is checked once, before installing dependencies or building; tagged mode does not check CI.
The selected SHA is pinned by detaching the checkout there,
and both modes install with `npm ci --include=dev` and run `build-command` on that commit.
Later default-branch advances, tag moves, or CI changes during the build are ignored:
the deployment uploads the SHA it started with.

| Input | What it does | Default |
| --- | --- | --- |
| `deploy-head` | Deploy default-branch HEAD instead of its nearest reachable tag | `false` |
| `ci-workflow` | Caller CI workflow filename or ID used for HEAD deployments | `ci.yml` |
| `node-version` | Node.js used for the build | Newest Node LTS |
| `build-command` | Produces the deployable directory | `npm run build` |
| `dist-path` | Build output directory inside the caller's repository | `dist` |
| `concurrency-group` | Override only for independent deployment destinations | `sftp-deploy` |

Configure these Actions variables in the calling repository
(or as organization variables accessible to it):

| Variable | What it does | Default |
| --- | --- | --- |
| `SFTP_HOST` | Server hostname, IPv4 address, or bracketed IPv6 address | Required |
| `SFTP_PORT` | Server port | `22` |
| `SFTP_USERNAME` | Server username | Required |
| `SFTP_REMOTE_PATH` | Dedicated remote directory to mirror | Required |
| `SFTP_KNOWN_HOSTS` | Trusted OpenSSH `known_hosts` entries for the server | Required |

Verify `SFTP_KNOWN_HOSTS` with the server administrator or another trusted channel.
Nonstandard ports use `[hostname]:port` entries.
Do not trust an unverified `ssh-keyscan` result obtained during deployment.
The reusable workflow reads these variables directly;
do not pass them as inputs or secrets.

Pass `SFTP_PASSWORD` or `SFTP_PRIVATE_KEY` explicitly or with `secrets: inherit`;
at least one is required.
Private keys must be unencrypted; key passphrases are not supported.

SFTP credentials are supplied only to the deployment step.
Host-key checking is strict, and temporary keys are removed after success or failure.
The workflow trusts the supplied inputs, variables, and secrets and does not validate their formats;
operators must provide valid settings.
Supply `SFTP_REMOTE_PATH` as a filesystem path, not a URL,
and verify it resolves to a directory dedicated to this deployment,
not a home directory or one shared with other applications.
Values are quoted before reaching lftp or its SSH command, and control characters are rejected.
Reserve `.sftp-deploy-tools` for this workflow's pinned helper checkout.
The build output is still checked:
`dist-path` must contain deployable files and cannot select the repository root,
Git metadata, workflow tools, symlinks, or special files.

**Deployment deletes obsolete remote files.**
It uploads with lftp's reverse mirror, `--transfer-all`, and the `(^|/)\.ht` exclusion.
Every deployable file is transferred, even if its size and timestamp match the remote file
or its timestamp is older, so stale content cannot retain references to assets deleted during cleanup.
This uses more bandwidth than an incremental mirror.
After a successful upload, it deletes obsolete entries individually and removes only empty directories.
This preserves `.ht`-prefixed files and directories at every depth,
such as `.htaccess` and `subdir/.htaccess`, rather than uploading or deleting them.
Protected descendants and their ancestor directories survive even when absent from the build;
unprotected obsolete siblings are still deleted.
File/directory type conflicts fail before upload instead of recursively replacing remote directories.
Resolve those conflicts on the server before retrying, preserving any server-managed configuration.
Incomplete or unsafe remote listings fail before upload or deletion.
Hidden files not excluded are uploaded too; select only output intended for publication.
Mirroring is not atomic: an error, timeout, or manual cancellation can leave a partially updated site.
Runs share non-cancelling concurrency across both modes;
calls targeting the same destination must use the same group.
Repeated invocations rebuild and deploy again.

Example caller, stored in the consuming repository's `.github/workflows/deploy.yml`:

```yaml
name: Deploy
on:
  workflow_dispatch:
    inputs:
      deploy-head:
        description: Deploy default-branch HEAD instead of the latest tag
        type: boolean
        default: false

permissions:
  actions: read
  contents: read

jobs:
  deploy:
    # Replace <full-commit-sha> with the commit of a released workflow version.
    uses: valomedia/github-workflows/.github/workflows/sftp-deploy.yml@<full-commit-sha>
    with:
      deploy-head: ${{ inputs.deploy-head }}
      ci-workflow: ci.yml
      dist-path: dist
    secrets:
      SFTP_PRIVATE_KEY: ${{ secrets.SFTP_PRIVATE_KEY }}
```

Select the default branch in the dispatch dialog.
For scheduled deployments, omit the caller's `deploy-head` expression to use tagged mode,
or pass a fixed boolean.
Schedule deployment after release publication, or dispatch it when the desired tag exists.

## `android-ci.yml`

`build`, `lint`, and `unit-tests` in parallel,
plus `instrumented-tests` on an emulator.
`build` uploads the APK it produced.

| Input | What it does | Default |
| --- | --- | --- |
| `runs-on` | Runner every job takes | Newest Ubuntu runner |
| `java-version` | JDK every job sets up | Newest Java release |
| `java-distribution` | Vendor that JDK comes from | `temurin` |
| `gradle-version` | Gradle installed before the wrapper is generated | The runner image's Gradle |
| `gradle-wrapper-command` | Generates the wrapper every job then uses; empty keeps a checked-in one | `gradle :wrapper` |
| `build-command` | What `build` runs; empty skips it | `./gradlew :app:assembleDebug --stacktrace` |
| `build-artifact-path` | What `build` uploads; empty skips the upload | `app/build/outputs/apk/debug/*.apk` |
| `build-artifact-name` | Name that upload gets | `android-debug-apk` |
| `lint-command` | What `lint` runs; empty skips it | `./gradlew :app:lintDebug --stacktrace` |
| `unit-test-command` | What `unit-tests` runs | `./gradlew :app:testDebugUnitTest --stacktrace` |
| `instrumented-test-command` | What the emulator runs | The job does not run |
| `instrumented-test-api-level` | Android version the emulator boots | Newest Android API level |
| `instrumented-test-arch` | ABI the emulator runs | `x86_64` |
| `instrumented-test-artifact-path` | What `instrumented-tests` uploads, pass or fail | Nothing is uploaded |
| `instrumented-test-artifact-name` | Name that upload gets | `instrumented-test-artifacts` |
| `concurrency-group` | Group this call joins; name one where two of your workflows call this on the same ref, or they cancel each other | This workflow and the caller's ref |
| `concurrency-cancel-in-progress` | Whether joining cancels the run it supersedes | `true` |

## `ios-ci.yml`

`lint`, `build`, `unit-tests`, and `instrumented-tests` in parallel on macOS.
The instrumented tests are the UI tests, named to match the Android workflow,
and run only when `instrumented-test-command` or `instrumented-test-only-testing` is nonempty.

Supply `simulator-device` with an exact name from `xcrun simctl list devicetypes`, such as `iPhone 16`.
Each job uses the newest compatible installed iOS runtime; there is no fallback device.
Custom commands can use `IOS_CI_SIMULATOR_UDID`.
Default builds and tests use that simulator with signing off.
Keep `.ios-ci-tools` reserved for the workflow's helpers.

| Input | What it does | Default |
| --- | --- | --- |
| `workspace` | Workspace the default commands act on | required |
| `scheme` | Scheme they build and test | required |
| `runs-on` | Runner every job takes | Newest macOS runner |
| `xcode-path` | Xcode every job selects; empty keeps the runner's choice | `/Applications/Xcode.app` |
| `install-command` | Dependency install every job runs; empty skips it | `pod install --repo-update` |
| `simulator-device` | Exact device type each job simulates; no automatic device selection | required |
| `simulator-name` | Name that simulator gets | `iOS CI iPhone` |
| `lint-command` | What `lint` runs; empty skips it | `./scripts/lint.sh` |
| `build-command` | What `build` runs | `xcodebuild build` |
| `unit-test-command` | What `unit-tests` runs | `xcodebuild test` |
| `unit-test-only-testing` | `-only-testing` target for that default | The whole scheme |
| `instrumented-test-command` | What `instrumented-tests` runs | `xcodebuild test` |
| `instrumented-test-only-testing` | `-only-testing` target for that default | The whole scheme |
| `instrumented-test-skip-testing` | Newline-separated `-skip-testing` identifiers for the default command | No exclusions |
| `instrumented-test-artifact-name` | Results artifact uploaded even after test failure | `instrumented-test-results` |
| `instrumented-test-screenshots` | Export PNG screenshots from enabled instrumented tests, named after their attachments | `false` |
| `instrumented-test-screenshots-command` | Postprocessing after screenshot export, run instead of default naming on the raw export | Default naming |
| `instrumented-test-screenshots-artifact-name` | Name for the PNG screenshot upload | `instrumented-test-screenshots` |
| `signing-enabled` | Add a signed ad-hoc IPA archive, export, and upload to `build` | `false` |
| `signing-prepare-command` | Configure app-target signing using the exported signing values | No configuration hook |
| `signing-artifact-name` | Name for the signed IPA upload | `ios-ad-hoc-ipa` |
| `concurrency-group` | Group this call joins; name one where two of your workflows call this on the same ref, or they cancel each other | This workflow and the caller's ref |
| `concurrency-cancel-in-progress` | Whether joining cancels the run it supersedes | `true` |

### Results and screenshots

Instrumented test results are uploaded even on failure; missing results produce a warning.
Custom test commands must handle their own test selection
and pass `-resultBundlePath "$IOS_CI_RESULT_BUNDLE_PATH"` to collect results.

Set `instrumented-test-screenshots: true` to export and upload PNG attachments.
This does not enable the instrumented job by itself:
set `instrumented-test-command` or `instrumented-test-only-testing` too.
Missing results, export errors, or missing PNGs fail screenshot collection.
Use unique artifact names for multiple calls in one run.

Exported PNGs are renamed in place from the suggested names in `xcresulttool`'s `export.log`,
so `File: <UUID>.png, suggested name: "login-screen_1_<UUID>.png"` becomes `login-screen.png`.
The generated `_<number>_<UUID>` or `_<UUID>` suffix is dropped,
and names are lowercased, with each run of characters other than letters, marks, and digits becoming one hyphen:
`Settings: Dark Mode` becomes `settings-dark-mode.png`; slugs such as `login-screen` stay as they are.
Names are limited to 120 bytes before the suffix and extension; an empty name becomes `attachment.png`.
Give attachments distinct names, for example with `XCTAttachment.name`.

Repeated names are numbered in export log order: `login-screen.png`, `login-screen-2.png`, and so on.
Numbering also skips every name already in that directory,
comparing case-insensitively as macOS does, so nothing is ever overwritten.
Nested exported paths are renamed within their own directory.
Other attachments, `manifest.json`, and `export.log` keep their original names and contents,
so they still refer to the generated filenames;
the naming step's log lists each original and new PNG name.

Naming fails without renaming anything if `export.log` is missing or unreadable,
a line containing `suggested name:` cannot be parsed, a listed PNG is missing or listed twice,
a PNG is not listed, a listed PNG path leaves the export directory,
or the export directory contains a symlinked PNG or directory or a PNG that is not a regular file.
An export without PNGs is left to the upload to report.

Set `instrumented-test-screenshots-command` to replace the default naming.
It runs in the same place and sees the raw export in `IOS_CI_SCREENSHOTS_PATH`,
with generated filenames and `export.log`.
Only `**/*.png` files in that directory are uploaded as screenshots.

### Optional ad-hoc signing

Set `signing-enabled: true` and pass these workflow secrets explicitly or through `secrets: inherit`:

- `IOS_DISTRIBUTION_CERTIFICATE_BASE64`: single-line base64 of a `.p12` including its private key.
- `IOS_DISTRIBUTION_CERTIFICATE_PASSWORD`: its password; omit for a passwordless certificate.
- `IOS_ADHOC_PROVISIONING_PROFILE_BASE64`: single-line base64 of the ad-hoc provisioning profile.

Signing runs only on pushes and same-repository pull requests, excluding Dependabot;
other runs stay unsigned and need no secrets.
Only enable it when those authors are trusted with signing credentials.
Missing or invalid signing material fails eligible builds.

One explicit app bundle identifier and one unexpired ad-hoc profile are supported;
apps needing multiple profiles require a separate signing workflow.
Configure manual signing on the app target, not dependency targets.
The optional `signing-prepare-command` runs before archive with:

- `IOS_CI_CODE_SIGN_IDENTITY` and `IOS_CI_CODE_SIGN_IDENTITY_SHA1`
- `IOS_CI_DEVELOPMENT_TEAM_ID` and `IOS_CI_BUNDLE_IDENTIFIER`
- `IOS_CI_PROVISIONING_PROFILE_NAME` and `IOS_CI_PROVISIONING_PROFILE_UUID`
- `IOS_CI_SIGNING_KEYCHAIN`, `IOS_CI_ARCHIVE_PATH`, and `IOS_CI_IPA_PATH`

Signing assets are cleaned up on success or failure.
Only the IPA is uploaded, not the private-key PKCS#12 file or temporary keychain.
Its embedded profile exposes provisioned-device identifiers and public certificate data to artifact readers.

### Example caller

An unsigned caller with UI tests; signing and screenshots are opt-in.

```yaml
name: CI
on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  ios:
    # Replace <full-commit-sha> with the commit of a released workflow version.
    uses: valomedia/github-workflows/.github/workflows/ios-ci.yml@<full-commit-sha>
    with:
      workspace: MyApp.xcworkspace
      scheme: MyApp
      simulator-device: iPhone 16
      unit-test-only-testing: MyAppTests
      instrumented-test-only-testing: MyAppUITests
```
