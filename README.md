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
`scheduled-sftp-release.yml` remains available separately; this workflow does not deploy to SFTP.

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

Every caller must supply `simulator-device`, an exact device type name from
`xcrun simctl list devicetypes`, such as `iPhone 16`.
Empty, unknown, or unavailable choices fail rather than substituting another phone.
Every job creates that device on the newest available compatible iOS runtime
and exports its UDID as `IOS_CI_SIMULATOR_UDID`.
The default build and test commands drive `xcodebuild` against that simulator,
with code signing off.

Helpers are checked out from the reusable workflow's own repository and commit,
not from the caller's revision.
Keep the reserved `.ios-ci-tools` checkout path unused in consuming repositories.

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
| `instrumented-test-screenshots` | Export attachments and require PNG screenshots; requires `instrumented-test-command` or `instrumented-test-only-testing` | `false` |
| `instrumented-test-screenshots-command` | Optional postprocessing after screenshot export | No postprocessing |
| `instrumented-test-screenshots-artifact-name` | Name for the PNG screenshot upload | `instrumented-test-screenshots` |
| `signing-enabled` | Add a signed ad-hoc IPA archive, export, and upload to `build` | `false` |
| `signing-prepare-command` | Configure app-target signing using the exported signing values | No configuration hook |
| `signing-artifact-name` | Name for the signed IPA upload | `ios-ad-hoc-ipa` |
| `concurrency-group` | Group this call joins; name one where two of your workflows call this on the same ref, or they cancel each other | This workflow and the caller's ref |
| `concurrency-cancel-in-progress` | Whether joining cancels the run it supersedes | `true` |

### Instrumented test results

The default instrumented command writes an `.xcresult` bundle to `IOS_CI_RESULT_BUNDLE_PATH`.
Custom commands should also pass `-resultBundlePath "$IOS_CI_RESULT_BUNDLE_PATH"`
if results or screenshots are wanted;
they implement their own test selection and exclusions.
Results are uploaded even after a test or screenshot step fails.
Missing results warn without changing the test outcome.

Screenshot collection requires `instrumented-test-command` or `instrumented-test-only-testing`
to enable the instrumented job; `instrumented-test-screenshots: true` alone does not enable it.
With that job enabled and `instrumented-test-screenshots: true`,
the workflow exports attachments using `xcresulttool`,
preserves `export.log`, and uploads PNGs as a separate artifact.
A missing result bundle, failed export, or absence of PNGs fails screenshot collection.
The optional postprocessing command receives `IOS_CI_SCREENSHOTS_PATH`,
for example to run a caller's attachment-renaming script.
Screenshot naming conventions and test identifiers remain app-specific.
Use unique artifact names when multiple calls run in one workflow, such as a matrix.

### Optional ad-hoc signing

Set `signing-enabled: true` and pass these workflow secrets explicitly or through `secrets: inherit`:

- `IOS_DISTRIBUTION_CERTIFICATE_BASE64`: single-line base64 of a `.p12` including its private key.
- `IOS_DISTRIBUTION_CERTIFICATE_PASSWORD`: its password; omit for a passwordless certificate.
- `IOS_ADHOC_PROVISIONING_PROFILE_BASE64`: single-line base64 of the ad-hoc provisioning profile.

Signing runs only on pushes and same-repository pull requests, excluding Dependabot.
Fork pull requests and other events still run unsigned checks.
On eligible events, missing or invalid signing material fails the build rather than silently skipping it.
Only enable signing for repositories whose push and same-repository PR authors are trusted with signing credentials.
The default unsigned jobs need no secrets.

The workflow supports one explicit app bundle identifier and one unexpired ad-hoc profile.
Extensions or other targets needing additional profiles require a separate app-specific signing workflow.
It validates the profile, selects an imported identity included in that profile,
imports it into an isolated temporary keychain, and installs the profile without overwriting an existing one.
Cleanup runs after success or failure, including partial setup,
and restores the original keychain search list.
Build jobs allowing signing have a 60-minute timeout; unsigned builds retain 30 minutes.

Configure manual signing on the app target, not globally on dependency targets.
The optional `signing-prepare-command` runs after setup and before archive,
with these environment variables available:

- `IOS_CI_CODE_SIGN_IDENTITY` and `IOS_CI_CODE_SIGN_IDENTITY_SHA1`
- `IOS_CI_DEVELOPMENT_TEAM_ID` and `IOS_CI_BUNDLE_IDENTIFIER`
- `IOS_CI_PROVISIONING_PROFILE_NAME` and `IOS_CI_PROVISIONING_PROFILE_UUID`
- `IOS_CI_SIGNING_KEYCHAIN`, `IOS_CI_ARCHIVE_PATH`, and `IOS_CI_IPA_PATH`

Project-file mutation remains caller-owned because target layouts differ between apps.
Archive uses the configured workspace and scheme for `generic/platform=iOS`;
export options are generated from the selected profile and identity.
Only the IPA is uploaded; the private-key PKCS#12 file and temporary keychain are excluded.
The IPA contains `embedded.mobileprovision`, including provisioned-device identifiers
and public certificate data, which are accessible to anyone who can read the artifact.

### Example caller

This Pandatrack-style caller keeps triggers, app names, bootstrap commands,
test exclusions, and project-specific signing and screenshot naming in the app repository.
Omit the signing inputs and secrets for unsigned-only CI,
and the screenshot inputs if UI tests do not attach PNGs.

```yaml
name: CI
on:
  pull_request:
  push:
    branches: [main, master]

permissions:
  contents: read

jobs:
  ios:
    # Replace <full-commit-sha> with the commit of a released workflow version.
    uses: valomedia/github-workflows/.github/workflows/ios-ci.yml@<full-commit-sha>
    with:
      workspace: Chronos.xcworkspace
      scheme: Pandatrack
      simulator-device: iPhone 16
      install-command: ./scripts/bootstrap.sh
      unit-test-only-testing: ChronosTests
      instrumented-test-only-testing: ChronosUITests
      instrumented-test-skip-testing: |
        ChronosUITests/ChronosUITestsLaunchTests
        ChronosUITests/ChronosUITests/testLaunchPerformance
      instrumented-test-screenshots: true
      instrumented-test-screenshots-command: python3 .github/scripts/rename-xcresult-attachments.py "$IOS_CI_SCREENSHOTS_PATH"
      signing-enabled: true
      signing-prepare-command: |
        python3 .github/scripts/configure-ios-signing.py \
          Chronos.xcodeproj/project.pbxproj \
          --bundle-identifier "$IOS_CI_BUNDLE_IDENTIFIER" \
          --team-id "$IOS_CI_DEVELOPMENT_TEAM_ID" \
          --profile-name "$IOS_CI_PROVISIONING_PROFILE_NAME" \
          --signing-identity "$IOS_CI_CODE_SIGN_IDENTITY"
    secrets:
      IOS_DISTRIBUTION_CERTIFICATE_BASE64: ${{ secrets.IOS_DISTRIBUTION_CERTIFICATE_BASE64 }}
      IOS_DISTRIBUTION_CERTIFICATE_PASSWORD: ${{ secrets.IOS_DISTRIBUTION_CERTIFICATE_PASSWORD }}
      IOS_ADHOC_PROVISIONING_PROFILE_BASE64: ${{ secrets.IOS_ADHOC_PROVISIONING_PROFILE_BASE64 }}
```

Custom lint, build, and test scripts use `IOS_CI_SIMULATOR_UDID`
instead of any app-specific simulator environment variable.
No caller-side simulator creation or signing-identity selection script is needed.

## Repository development

The repository's `ci.yml` runs the release and iOS regression tests in its `unit-tests` job
on every pull request and push to `main`.
To run the same checks locally, use Node 24 with Python 3.10 or newer,
Git, Bash, `zip`, `unzip`, and `tar` available:

```sh
npm ci --include=dev --ignore-scripts
npm run test
```

The tests mock GitHub calls and Apple tools and use temporary local Git repositories;
no releases are published or real certificates imported.
The iOS tests cover simulator selection, signing validation and cleanup,
workflow command arguments, failure handling, and artifact configuration.
Native simulator execution, screenshot export, and IPA signing require a macOS runner with Xcode
and are not exercised by these offline tests.
