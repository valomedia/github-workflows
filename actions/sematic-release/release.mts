/*
 * Copyright (c) 2026.
 * valo.media GmbH
 * All rights reserved.
 */

/**
 * Publish GitHub-only releases using this workflow's locked tooling,
 * independently of the caller's semantic-release configuration.
 * Run with Node 26.13.0 or newer after the workflow has verified CI and built the release.
 * Archive uploads are optional.
 */
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import semanticRelease, { type AnalyzeCommitsContext, type LastRelease, type Options, type PluginSpec } from 'semantic-release';

const require = createRequire(import.meta.url);

/**
 * Build the fixed main-branch release configuration for an owner/repository pair.
 * An empty releaseFiles disables asset uploads.
 * Otherwise require build.zip and build.tar.gz there before any tag is created;
 * the GitHub plugin names them using the repository and computed release version.
 */
export function releaseOptions(repository: string, serverUrl: string, releaseFiles: string): Options {
  const repositoryName = repository.split('/')[1];
  const assets = releaseFiles === '' ? [] : ['zip', 'tar.gz'].map(function (extension) {
    const path = join(releaseFiles, `build.${extension}`);
    if (!statSync(path).isFile()) {
      throw new Error(`Release archive is not a file: ${path}`);
    }
    return { path, name: `${repositoryName}-\${nextRelease.version}.${extension}` };
  });

  return {
    branches: ['main'],
    repositoryUrl: `${serverUrl}/${repository}.git`,
    tagFormat: 'v${version}',
    plugins: [
      [require.resolve('@semantic-release/commit-analyzer'), {
        preset: 'conventionalcommits',
        releaseRules: [
          { breaking: true, release: 'major' },
          { type: 'chore', release: 'patch' },
        ],
      }],
      [require.resolve('@semantic-release/release-notes-generator'), { preset: 'conventionalcommits' }],
      [require.resolve('@semantic-release/github'), { assets }],
    ],
    // This workflow publishes releases only, without commenting on or labelling issues and PRs.
    success: false,
    fail: false,
  };
}

/**
 * Create a temporary working directory with an empty release configuration.
 * The caller must remove it after use and run semantic-release from inside it
 * to isolate both release settings and cosmiconfig meta-configuration.
 */
export function createReleaseDirectory(workspace: string): string {
  // A nearer config prevents the caller's release settings/plugins from enabling npm publication.
  // Keep this directory inside the checkout so Git still discovers the caller's repository.
  const directory = mkdtempSync(join(workspace, '.sematic-release-config-'));
  writeFileSync(join(directory, '.releaserc.json'), '{}\n');
  return directory;
}

/**
 * Require both the checkout and remote main to still match the CI-verified SHA.
 * Throw on either mismatch or a failed Git/GitHub lookup;
 * gh uses the workflow's authenticated environment.
 */
export function assertReleaseCommit(workspace: string, sha: string): void {
  const head = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: workspace, encoding: 'utf8' }).trim();
  if (head !== sha) {
    throw new Error('The checked-out commit changed after CI verification; refusing to release.');
  }
  const remote = execFileSync('gh', ['api', 'repos/{owner}/{repo}/git/ref/heads/main', '--jq', '.object.sha'], {
    cwd: workspace,
    encoding: 'utf8',
  }).trim();
  if (remote !== sha) {
    throw new Error('main advanced after this run started; run CD again for the new commit.');
  }
}

/**
 * Verify the selected baseline tag has a stable GitHub release.
 * Require both archive assets unless requireAssets is false.
 * An absent baseline is valid for a repository with no previous release.
 * An incomplete or inaccessible release throws with manual recovery guidance
 * instead of accepting a retry after tagging as a successful no-op.
 */
export function assertPublishedRelease(workspace: string, repository: string, lastRelease: Partial<LastRelease>, requireAssets = true): void {
  const { gitTag, version } = lastRelease;
  if (!gitTag) return;

  const repositoryName = repository.split('/')[1];
  const expectedAssets = requireAssets ? ['zip', 'tar.gz'].map(function (extension) {
    return `${repositoryName}-${version}.${extension}`;
  }) : [];
  try {
    const published: {
      tag_name: string;
      draft: boolean;
      prerelease: boolean;
      published_at: string | null;
      assets: { name: string; state: string; size: number }[];
    } = JSON.parse(execFileSync('gh', ['api', `repos/${repository}/releases/tags/${encodeURIComponent(gitTag)}`], {
      cwd: workspace,
      encoding: 'utf8',
    }));
    if (published.tag_name !== gitTag || published.draft !== false || published.prerelease !== false || !published.published_at) {
      throw new Error('The release is not published as a stable release.');
    }
    for (const name of expectedAssets) {
      if (!published.assets.some(function (asset) { return asset.name === name && asset.state === 'uploaded' && asset.size > 0; })) {
        throw new Error(`The release is missing a completed asset: ${name}`);
      }
    }
  } catch (cause) {
    throw new Error(
      `Cannot verify a complete GitHub release for ${gitTag}. ` +
      'Inspect the original release run and the GitHub release/draft. ' +
      `Restore the release notes${requireAssets ? ` and assets (${expectedAssets.join(', ')})` : ''} from the tagged commit, ` +
      'not the current main build, and finish publication manually before retrying. Preserve the existing tag. ' +
      'If the API lookup failed, resolve that error first.',
      { cause },
    );
  }
}

/**
 * Release the commit identified by GITHUB_WORKSPACE, GITHUB_SHA,
 * GITHUB_REPOSITORY, and GITHUB_SERVER_URL using the archives in RELEASE_FILES.
 * An explicitly empty RELEASE_FILES disables uploads and baseline asset checks;
 * an unset variable is an error.
 * GitHub tooling also requires the workflow's authentication environment.
 * Revalidate the commit and previous publication before accepting a no-op,
 * and always restore cwd and remove the isolated configuration on exit.
 * The injectable semantic-release runner supports offline regression tests.
 */
export async function release(runSemanticRelease: typeof semanticRelease = semanticRelease): Promise<void> {
  const { GITHUB_WORKSPACE, GITHUB_SHA, GITHUB_REPOSITORY, GITHUB_SERVER_URL, RELEASE_FILES } = process.env;
  if (!GITHUB_WORKSPACE || !GITHUB_SHA || !GITHUB_REPOSITORY || !GITHUB_SERVER_URL || RELEASE_FILES === undefined) {
    throw new Error('Missing GitHub Actions release environment.');
  }

  assertReleaseCommit(GITHUB_WORKSPACE, GITHUB_SHA);
  const options = releaseOptions(GITHUB_REPOSITORY, GITHUB_SERVER_URL, RELEASE_FILES);
  let lastRelease: Partial<LastRelease> | undefined;
  const observer = {
    analyzeCommits(_config: unknown, context: AnalyzeCommitsContext) {
      // Use semantic-release's selected baseline, including on documentation-only descendants.
      lastRelease = context.lastRelease;
    },
  };
  // semantic-release supports inline plugins, but its PluginSpec type only lists module paths.
  options.plugins = [...options.plugins!, observer as unknown as PluginSpec];

  const directory = createReleaseDirectory(GITHUB_WORKSPACE);
  const originalDirectory = process.cwd();
  try {
    // cosmiconfig discovers meta-configuration from process.cwd(), not its search(cwd) argument.
    process.chdir(directory);
    const result = await runSemanticRelease(options, { cwd: directory });
    if (!result) {
      // semantic-release also returns false for an outdated checkout, not only a no-change release.
      assertReleaseCommit(GITHUB_WORKSPACE, GITHUB_SHA);
      if (!lastRelease) {
        throw new Error('semantic-release stopped before analyzing commits; no release was verified.');
      }
      assertPublishedRelease(GITHUB_WORKSPACE, GITHUB_REPOSITORY, lastRelease, RELEASE_FILES !== '');
      console.log('No release-worthy commits; no GitHub release created.');
    }
  } finally {
    process.chdir(originalDirectory);
    rmSync(directory, { recursive: true, force: true });
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await release();
}
