/*
 * Copyright (c) 2026.
 * valo.media GmbH
 * All rights reserved.
 */

/**
 * Select an immutable caller commit, then mirror its build to a verified SFTP host.
 * Run the select and deploy commands in the caller checkout with the workflow's Node.js runtime.
 * No release tooling, dependencies, tags, or GitHub releases are created here.
 */
import { execFileSync } from 'node:child_process';
import { appendFileSync, lstatSync, mkdtempSync, readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

/** Run a read-only GitHub API query using the workflow's scoped GH_TOKEN. */
function api<T>(path: string, fields: string[] = []): T {
  return JSON.parse(execFileSync('gh', ['api', '--method', 'GET', path, ...fields], { encoding: 'utf8' }));
}

/** Require a nonempty environment setting without printing its potentially secret value. */
function required(name: string): string {
  const value = process.env[name];
  if (!value?.trim()) throw new Error(`${name} must not be empty.`);
  return value;
}

/** Resolve a revision to its immutable commit in the caller's checkout. */
function commit(ref: string): string {
  return execFileSync('git', ['rev-parse', '--verify', `${ref}^{commit}`], { encoding: 'utf8' }).trim();
}

/**
 * Require the latest CI run for this exact SHA and default branch to have succeeded.
 * Do not filter by success: a newer pending or failed run must supersede an older success.
 * PR runs, runs from other repositories, and API failures cannot authorize deployment.
 */
export function verifyCI(repository: string, branch: string, sha: string, workflow: string): void {
  const result = api<{ workflow_runs?: {
    head_sha: string; head_branch: string; head_repository?: { full_name: string };
    event: string; status: string; conclusion: string | null;
  }[] }>(`repos/${repository}/actions/workflows/${encodeURIComponent(workflow)}/runs`, [
    '-f', `branch=${branch}`, '-f', `head_sha=${sha}`, '-f', 'per_page=1',
  ]);
  const run = result.workflow_runs?.[0];
  if (!run || run.head_sha !== sha || run.head_branch !== branch ||
      run.head_repository?.full_name !== repository || typeof run.event !== 'string' ||
      run.event.startsWith('pull_request') || run.status !== 'completed' || run.conclusion !== 'success') {
    throw new Error(`The latest ${workflow} run for ${sha} on ${branch} must have completed successfully in this repository.`);
  }
}

/**
 * Select the checked-out default-branch HEAD or its nearest reachable Git tag.
 * Fail without a tag in release mode; never fall back to HEAD.
 * Verify HEAD's CI before installing caller dependencies and detach at the selected SHA.
 * Return the helper runtime path so deploy can use it after build Node.js changes.
 */
export function select(): void {
  const branch = required('DEFAULT_BRANCH');
  if (!['schedule', 'workflow_dispatch'].includes(required('GITHUB_EVENT_NAME')) ||
      required('GITHUB_REF') !== `refs/heads/${branch}`) {
    throw new Error('Call this workflow from schedule or workflow_dispatch on the default branch.');
  }
  const mode = required('DEPLOY_HEAD');
  if (!['true', 'false'].includes(mode)) throw new Error('DEPLOY_HEAD must be true or false.');
  const head = commit('HEAD');
  const tag = mode === 'true' ? '' : execFileSync('git', ['describe', '--tags', '--abbrev=0', head], { encoding: 'utf8' }).trim();
  const sha = tag ? commit(`refs/tags/${tag}`) : head;
  if (mode === 'true') verifyCI(required('GITHUB_REPOSITORY'), branch, sha, required('CI_WORKFLOW'));
  execFileSync('git', ['checkout', '--detach', sha], { stdio: 'inherit' });
  appendFileSync(required('GITHUB_OUTPUT'), `sha=${sha}\ntag=${tag}\nnode=${process.execPath}\n`);
  console.log(`Selected ${tag || branch} at ${sha}.`);
}

/**
 * Revalidate the checkout and remote ref immediately before credentials are used.
 * HEAD deployments also recheck CI and fail if the default branch advanced during the build.
 * A tagged deployment stays pinned even if newer releases appear during the build.
 */
export function verifySource(): void {
  const sha = required('DEPLOY_SHA');
  if (!/^[0-9a-f]{40}$/.test(sha) || commit('HEAD') !== sha) {
    throw new Error('The selected deployment commit changed during the build.');
  }
  const repository = required('GITHUB_REPOSITORY');
  const branch = required('DEFAULT_BRANCH');
  const tag = process.env.DEPLOY_TAG || '';
  const head = required('DEPLOY_HEAD') === 'true';
  if (head === Boolean(tag)) throw new Error('Deployment mode and selected tag disagree.');
  const ref = head ? `heads/${branch}` : `tags/${tag}`;
  // Commit responses include patches; filter in gh before Node captures its bounded stdout.
  const remote = api<{ sha: string }>(`repos/${repository}/commits/${encodeURIComponent(`refs/${ref}`)}`, [
    '--jq', '{sha: .sha}',
  ]);
  if (remote.sha !== sha) throw new Error('The deployment ref changed during the build; start a new deployment.');
  if (head) verifyCI(repository, branch, sha, required('CI_WORKFLOW'));
}

/** Reject control characters before a value enters lftp's command language. */
function singleLine(value: string): string {
  if (/[\x00-\x1f\x7f]/.test(value)) throw new Error('SFTP settings and paths must not contain control characters.');
  return value;
}

/** Quote one lftp argument, independently of the shell that starts lftp. */
export function lftpQuote(value: string): string {
  // Dollar signs and backticks are literal in lftp, unlike in shell double quotes.
  return `"${singleLine(value).replace(/[\\"]/g, '\\$&')}"`;
}

/** Quote one argument for the SSH command executed by lftp. */
function shellQuote(value: string): string {
  return `'${singleLine(value).replace(/'/g, `'\\''`)}'`;
}

/**
 * Require a nonempty build directory strictly inside the caller's workspace.
 * Reject Git metadata, workflow tools, symlinks, and special files before a destructive mirror.
 * Exclude .ht-prefixed path components at every depth, matching the mirror.
 */
export function deploymentDirectory(workspace: string, directory: string): string {
  singleLine(directory);
  const root = realpathSync(workspace);
  const requested = resolve(root, directory);
  const local = realpathSync(requested);
  if (requested !== local) throw new Error('dist-path must not traverse symlinks.');
  const inside = relative(root, local);
  if (!inside || inside === '..' || inside.startsWith(`..${sep}`) || isAbsolute(inside) ||
      inside.split(sep).some(part => ['.git', '.sftp-deploy-tools'].includes(part)) || !lstatSync(local).isDirectory()) {
    throw new Error('dist-path must be a build directory inside the repository, outside Git metadata and workflow tools.');
  }
  let files = 0;
  function visit(path: string, excluded = false): void {
    for (const name of readdirSync(path)) {
      if (name === '.git' || name === '.sftp-deploy-tools') throw new Error('Build output must not contain Git metadata or workflow tools.');
      const child = join(path, name);
      singleLine(child);
      const info = lstatSync(child);
      const skip = excluded || name.startsWith('.ht');
      if (info.isDirectory()) visit(child, skip);
      else if (info.isFile()) { if (!skip) files++; }
      else throw new Error('Build output must not contain symlinks or special files.');
    }
  }
  visit(local);
  if (!files) throw new Error('Build output contains no deployable files; refusing to empty the remote directory.');
  return local;
}

/**
 * Plan nonrecursive cleanup from lftp's URL-encoded find output, rooted at its first line.
 * Preserve protected entries and their ancestors, then remove obsolete entries deepest-first.
 * Reject type conflicts before upload rather than replacing potentially protected directories.
 */
export function cleanupCommands(local: string, listing: string): string[] {
  const lines = listing.split('\n');
  if (lines.pop() !== '') throw new Error('Incomplete remote directory listing.');
  const root = lines.shift();
  if (!root || !/^(sftp|file):/.test(root) || !root.endsWith('/')) {
    throw new Error('Remote directory listing must start with its root URL.');
  }
  const entries = lines.map(line => {
    if (!line.startsWith(root)) throw new Error('Remote listing escaped the deployment directory.');
    const directory = line.endsWith('/');
    const encoded = line.slice(root.length, directory ? -1 : undefined);
    const parts = encoded.split('/').map(part => singleLine(decodeURIComponent(part)));
    if (parts.some(part => !part || part === '.' || part === '..' || part.includes('/'))) {
      throw new Error('Remote listing contains an unsafe path.');
    }
    return { path: parts.join('/'), parts, directory };
  });
  const preserved = new Set<string>();
  for (const entry of entries) {
    if (entry.parts.some(part => part.startsWith('.ht'))) {
      for (let depth = 1; depth <= entry.parts.length; depth++) {
        preserved.add(entry.parts.slice(0, depth).join('/'));
      }
    }
  }
  const obsolete = entries.filter(entry => {
    // Check even preserved ancestors for file/directory conflicts before the mirror starts.
    if (entry.parts.some(part => part.startsWith('.ht'))) return false;
    const source = lstatSync(join(local, entry.path), { throwIfNoEntry: false });
    if (source) {
      if (source.isDirectory() !== entry.directory) {
        throw new Error('Build and remote entry types differ; resolve the conflict before deploying.');
      }
      return false;
    }
    return !preserved.has(entry.path);
  });
  return obsolete.sort((a, b) => b.parts.length - a.parts.length)
    .map(entry => `${entry.directory ? 'rmdir' : 'rm'} -- ${lftpQuote(`./${entry.path}`)}`);
}

/**
 * Mirror the selected build with strict host verification and bounded network retries.
 * Delete obsolete remote files, preserving .ht-prefixed entries; the mirror is not atomic.
 * Keep passwords out of command text and remove temporary keys on completion or exceptions.
 * Forced process termination may bypass cleanup.
 */
export function deploy(): void {
  verifySource();
  const local = deploymentDirectory(required('GITHUB_WORKSPACE'), required('LOCAL_PATH'));
  const host = singleLine(required('SFTP_HOST'));
  if (!/^(?:[a-zA-Z0-9][a-zA-Z0-9.-]*|\[[a-fA-F0-9:]+\])$/.test(host)) throw new Error('SFTP_HOST must be a hostname, IPv4 address, or bracketed IPv6 address.');
  const port = required('SFTP_PORT');
  if (!/^\d+$/.test(port) || Number(port) < 1 || Number(port) > 65535) throw new Error('SFTP_PORT must be between 1 and 65535.');
  const username = singleLine(required('SFTP_USERNAME'));
  if (!/^[a-zA-Z0-9_][a-zA-Z0-9_.@-]*$/.test(username)) throw new Error('SFTP_USERNAME contains unsupported characters.');
  const remote = singleLine(required('REMOTE_PATH')).replace(/\/+$/, '');
  // lftp accepts URLs as mirror targets, which would bypass the pinned SFTP connection.
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(remote)) throw new Error('REMOTE_PATH must be a filesystem path, not a URL.');
  if (!remote || remote.split('/').some(part => ['.', '..', '~'].includes(part)) || /^[-~]/.test(remote)) {
    throw new Error('REMOTE_PATH must name a dedicated directory, not a root, dot, traversal, or tilde path.');
  }
  const password = process.env.SFTP_PASSWORD || '';
  const key = process.env.SFTP_PRIVATE_KEY || '';
  if (!password && !key) throw new Error('Provide SFTP_PASSWORD or SFTP_PRIVATE_KEY.');
  const knownHosts = required('SFTP_KNOWN_HOSTS');
  const temporary = mkdtempSync(join(required('RUNNER_TEMP'), 'sftp-deploy-'));
  try {
    const hostsPath = join(temporary, 'known_hosts');
    writeFileSync(hostsPath, `${knownHosts.trim()}\n`, { mode: 0o600 });
    const ssh = ['ssh', '-F', '/dev/null', '-a', '-x', '-o', 'StrictHostKeyChecking=yes',
      '-o', `UserKnownHostsFile=${hostsPath}`, '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=30'];
    if (key) {
      const identity = join(temporary, 'identity');
      writeFileSync(identity, `${key.trim()}\n`, { mode: 0o600 });
      ssh.push('-i', identity, '-o', 'IdentitiesOnly=yes');
    }
    const connection = [
      'set cmd:fail-exit yes',
      'set cache:enable no',
      'set net:max-retries 2',
      'set net:timeout 30',
      'set sftp:auto-confirm no',
      `set sftp:connect-program ${lftpQuote(ssh.map(shellQuote).join(' '))}`,
      `open --env-password --user ${lftpQuote(username)} --port ${port} ${lftpQuote(`sftp://${host}`)}`,
    ];
    const env = { ...process.env, LFTP_PASSWORD: password };
    // lftp's mkdir -p can fail for an existing directory.
    // Validate that case in a command group so a relative path is still resolved from the login directory.
    const listing = execFileSync('lftp', ['--norc'], {
      input: [...connection, `mkdir -p -- ${lftpQuote(remote)} || (cd ${lftpQuote(remote)})`, `cd ${lftpQuote(remote)}`,
        'slot deploy', 'find slot:deploy', 'bye', ''].join('\n'),
      // URL-form output repeats the full destination for every entry; allow large sites, but stay bounded.
      maxBuffer: 64 * 1024 * 1024,
      encoding: 'utf8', stdio: ['pipe', 'pipe', 'inherit'], env,
    });
    const cleanup = cleanupCommands(local, listing);
    // mirror --delete recursively removes obsolete directories without honoring descendant exclusions.
    // Upload without deletion, then remove only individually eligible entries and empty directories.
    // File size and timestamps do not establish content equality.
    // Transfer every deployable file before cleanup can remove assets referenced by the previous build.
    const commands = [...connection,
      `mirror --reverse --transfer-all --verbose --exclude '(^|/)\\.ht' -- ${lftpQuote(`${local}/`)} ${lftpQuote(`${remote}/`)}`,
      `cd ${lftpQuote(remote)}`, ...cleanup, 'bye', ''];
    execFileSync('lftp', ['--norc'], {
      input: commands.join('\n'), stdio: ['pipe', 'inherit', 'inherit'], env,
    });
  } finally {
    rmSync(temporary, { recursive: true, force: true });
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  if (process.argv[2] === 'select') select();
  else if (process.argv[2] === 'deploy') deploy();
  else throw new Error('Expected select or deploy.');
}
