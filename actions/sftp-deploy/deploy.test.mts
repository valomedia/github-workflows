/*
 * Copyright (c) 2026.
 * valo.media GmbH
 * All rights reserved.
 */

/**
 * Exercise deployment offline with real Git, lftp mirrors, and stubbed GitHub responses.
 * Requires lftp on PATH and OpenSSH's sftp-server (SFTP_SERVER_BINARY overrides its Debian path).
 * SFTP tests use a local subprocess transport, without a listening SSH daemon or credentials.
 */
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, symlinkSync, utimesSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test, type TestContext } from 'node:test';
import { fileURLToPath } from 'node:url';
import { cleanupCommands, deploymentDirectory, lftpQuote } from './deploy.mts';

const require = createRequire(import.meta.url);
const { load } = require('js-yaml');
const workflow = load(readFileSync(new URL('../../.github/workflows/sftp-deploy.yml', import.meta.url), 'utf8'));
const helper = fileURLToPath(new URL('./deploy.mts', import.meta.url));

/** Create an isolated caller repository, mock GitHub responses, and an inspecting lftp stub. */
function fixture(t: TestContext) {
  const root = mkdtempSync(join(tmpdir(), 'sftp deploy '));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const workspace = join(root, 'caller');
  const bin = join(root, 'bin');
  const temporary = join(root, 'temporary');
  for (const path of [workspace, bin, temporary]) mkdirSync(path);
  const git = (...args: string[]) => execFileSync('git', args, { cwd: workspace, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
  git('init', '-b', 'production');
  git('config', 'user.email', 'test@example.invalid');
  git('config', 'user.name', 'Test');
  git('commit', '--allow-empty', '-m', 'initial');
  const sha = git('rev-parse', 'HEAD');
  const output = join(root, 'output');
  const calls = join(root, 'calls');
  const response = join(root, 'response.json');
  const sftp = join(root, 'sftp.json');
  const success = {
    head_sha: sha, head_branch: 'production', head_repository: { full_name: 'example/site' },
    event: 'push', status: 'completed', conclusion: 'success',
  };
  writeFileSync(response, JSON.stringify({ workflow_runs: [success] }));
  writeFileSync(join(bin, 'gh'), `#!${process.execPath}
const fs = require('node:fs');
const args = process.argv.slice(2);
fs.appendFileSync(process.env.MOCK_CALLS, JSON.stringify(args) + '\\n');
if (process.env.MOCK_API_FAILURE === 'true') process.exit(1);
const endpoint = args.find(arg => arg.includes('/commits/'));
if (endpoint) {
  const refs = JSON.parse(process.env.MOCK_REMOTE_REFS || '{}');
  const commit = process.env.MOCK_COMMIT_RESPONSE ? JSON.parse(fs.readFileSync(process.env.MOCK_COMMIT_RESPONSE, 'utf8')) :
    {sha: refs[endpoint] || process.env.MOCK_REMOTE_SHA};
  const query = args.indexOf('--jq');
  if (query >= 0 && args[query + 1] !== '{sha: .sha}') throw new Error('Unexpected commit query');
  process.stdout.write(JSON.stringify(query < 0 ? commit : {sha: commit.sha}));
}
else process.stdout.write(fs.readFileSync(process.env.MOCK_RESPONSE));
`);
  writeFileSync(join(bin, 'lftp'), `#!${process.execPath}
const fs = require('node:fs');
const path = require('node:path');
const files = fs.readdirSync(process.env.RUNNER_TEMP).flatMap(dir =>
  fs.readdirSync(path.join(process.env.RUNNER_TEMP, dir)).map(name => ({
    name, mode: fs.statSync(path.join(process.env.RUNNER_TEMP, dir, name)).mode & 0o777,
    content: fs.readFileSync(path.join(process.env.RUNNER_TEMP, dir, name), 'utf8'),
  })));
const commands = fs.readFileSync(0, 'utf8');
const previous = fs.existsSync(process.env.MOCK_SFTP) ? JSON.parse(fs.readFileSync(process.env.MOCK_SFTP)).commands : '';
fs.writeFileSync(process.env.MOCK_SFTP, JSON.stringify({
  commands: previous + commands, password: process.env.LFTP_PASSWORD, files,
}));
if (process.env.MOCK_REAL_LFTP) {
  const input = process.env.MOCK_SFTP_CONNECT ?
    commands.replace(/^set sftp:connect-program .*$/m, () =>
      'set sftp:connect-program ' + JSON.stringify(process.env.MOCK_SFTP_CONNECT)) :
    commands.replace(/^open --env-password .*$/m, () =>
      'open ' + JSON.stringify(process.env.MOCK_FILE_ROOT ? 'file://' + process.env.MOCK_FILE_ROOT + '/' : 'file:///'));
  const result = require('node:child_process').spawnSync(process.env.MOCK_REAL_LFTP, ['--norc'], {
    input, encoding: 'utf8', timeout: 10_000, maxBuffer: 64 * 1024 * 1024,
  });
  process.stderr.write(result.stderr || '');
  process.stdout.write(result.stdout || '', () => process.exit(result.status ?? 1));
} else if (commands.includes('find slot:deploy')) {
  const listing = process.env.MOCK_LISTING_FILE ? fs.readFileSync(process.env.MOCK_LISTING_FILE, 'utf8') :
    process.env.MOCK_LISTING ?? 'sftp://example.invalid/site/\\n';
  process.stdout.write(listing, () => process.exit(Number(process.env.MOCK_LIST_STATUS || 0)));
} else {
  process.exit(Number(process.env.MOCK_LFTP_STATUS || 0));
}
`);
  for (const name of ['gh', 'lftp']) chmodSync(join(bin, name), 0o755);
  mkdirSync(join(workspace, 'dist'));
  writeFileSync(join(workspace, 'dist', 'index.html'), 'built site');
  const env = {
    ...process.env, PATH: `${bin}:${process.env.PATH}`, GITHUB_WORKSPACE: workspace,
    GITHUB_REPOSITORY: 'example/site', GITHUB_REF: 'refs/heads/production', GITHUB_EVENT_NAME: 'workflow_dispatch',
    DEFAULT_BRANCH: 'production', DEPLOY_HEAD: 'true', CI_WORKFLOW: 'ci.yml', GITHUB_OUTPUT: output,
    DEPLOY_SHA: sha, DEPLOY_TAG: '', RUNNER_TEMP: temporary, LOCAL_PATH: 'dist',
    SFTP_HOST: 'sftp.example.invalid', SFTP_PORT: '22', SFTP_USERNAME: 'site',
    SFTP_PASSWORD: 'password,"\\$`\nnot-a-command', SFTP_PRIVATE_KEY: '',
    SFTP_KNOWN_HOSTS: 'sftp.example.invalid ssh-ed25519 mock-host-key', REMOTE_PATH: '/srv/site',
    MOCK_CALLS: calls, MOCK_RESPONSE: response, MOCK_SFTP: sftp, MOCK_REMOTE_SHA: sha,
  };
  function run(command: string, overrides: Record<string, string> = {}) {
    return spawnSync(process.execPath, [helper, command], { cwd: workspace, encoding: 'utf8', env: { ...env, ...overrides } });
  }
  function setCI(runs: unknown[]) { writeFileSync(response, JSON.stringify({ workflow_runs: runs })); }
  return { root, workspace, temporary, git, sha, output, calls, response, sftp, success, env, run, setCI };
}

/** Assert a child failed for the intended guard rather than an unrelated runtime error. */
function fails(result: ReturnType<typeof spawnSync>, message: RegExp): void {
  assert.notEqual(result.status, 0);
  assert.match(String(result.stderr), message);
}

test('HEAD selects the current checkout, not the event SHA, on a non-main default branch', t => {
  const f = fixture(t);
  const result = f.run('select', { GITHUB_SHA: '0'.repeat(40), CI_WORKFLOW: 'CI checks.yml' });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(readFileSync(f.output, 'utf8'), `sha=${f.sha}\ntag=\nnode=${process.execPath}\n`);
  assert.equal(f.git('rev-parse', 'HEAD'), f.sha);
  const args = JSON.parse(readFileSync(f.calls, 'utf8'));
  assert.ok(args.includes('repos/example/site/actions/workflows/CI%20checks.yml/runs'));
  assert.ok(args.includes(`head_sha=${f.sha}`));
  assert.ok(args.includes('branch=production'));
  assert.ok(args.includes('per_page=1'));
  assert.ok(!args.some((arg: string) => arg.startsWith('status=')));
});

test('release mode selects reachable annotated/lightweight tags and ignores unreachable newer tags', t => {
  const f = fixture(t);
  f.git('tag', '-a', 'v2025.01.01.0', '-m', 'old calendar release');
  f.git('commit', '--allow-empty', '-m', 'feature');
  const release = f.git('rev-parse', 'HEAD');
  f.git('tag', 'v1.0.0');
  f.git('checkout', '-b', 'other');
  f.git('commit', '--allow-empty', '-m', 'unrelated');
  f.git('tag', '-a', 'v99.0.0', '-m', 'not on default branch');
  f.git('checkout', 'production');
  f.git('commit', '--allow-empty', '-m', 'unreleased change');
  const result = f.run('select', { DEPLOY_HEAD: 'false', MOCK_API_FAILURE: 'true' });
  assert.equal(result.status, 0, result.stderr);
  assert.match(readFileSync(f.output, 'utf8'), new RegExp(`^sha=${release}\\ntag=v1.0.0\\n`));
  assert.equal(f.git('rev-parse', 'HEAD'), release);
  assert.equal(existsSync(f.calls), false, 'tagged mode must not query CI');
  f.git('checkout', 'production');
  f.git('tag', '-d', 'v1.0.0');
  assert.equal(f.run('select', { DEPLOY_HEAD: 'false' }).status, 0);
  assert.match(readFileSync(f.output, 'utf8'), /tag=v2025\.01\.01\.0/);
});

test('release mode fails without a reachable tag instead of deploying HEAD', t => {
  const f = fixture(t);
  fails(f.run('select', { DEPLOY_HEAD: 'false' }), /No names found/);
  assert.equal(existsSync(f.output), false);
});

test('selection rejects unsupported events, non-default refs, invalid flags, and unavailable CI', t => {
  const f = fixture(t);
  for (const event of ['pull_request', 'pull_request_target', 'push', 'release']) {
    fails(f.run('select', { GITHUB_EVENT_NAME: event }), /schedule or workflow_dispatch/);
  }
  fails(f.run('select', { GITHUB_REF: 'refs/heads/feature' }), /default branch/);
  fails(f.run('select', { DEPLOY_HEAD: 'yes' }), /true or false/);
  fails(f.run('select', { MOCK_API_FAILURE: 'true' }), /Command failed: gh/);
  assert.equal(existsSync(f.output), false);
});

test('HEAD CI fails closed on missing, pending, failed, cancelled, wrong-SHA, wrong-branch, and PR runs', t => {
  const f = fixture(t);
  const invalid = [
    undefined, { status: 'in_progress', conclusion: null }, { conclusion: 'failure' }, { conclusion: 'cancelled' },
    { conclusion: 'skipped' }, { head_sha: 'a'.repeat(40) }, { head_branch: 'feature' },
    { head_repository: { full_name: 'fork/site' } }, { head_repository: null },
    { event: 'pull_request' }, { event: 'pull_request_target' }, { event: null },
  ];
  for (const override of invalid) {
    f.setCI(override ? [{ ...f.success, ...override }, f.success] : []);
    fails(f.run('select'), /must have completed successfully/);
  }
  assert.equal(existsSync(f.output), false);
});

test('deployment rechecks HEAD freshness, checkout identity, latest CI, and API availability', t => {
  const f = fixture(t);
  fails(f.run('deploy', { MOCK_REMOTE_SHA: 'a'.repeat(40) }), /ref changed/);
  fails(f.run('deploy', { DEPLOY_SHA: 'b'.repeat(40) }), /commit changed/);
  f.setCI([{ ...f.success, status: 'in_progress', conclusion: null }]);
  fails(f.run('deploy'), /must have completed successfully/);
  fails(f.run('deploy', { MOCK_API_FAILURE: 'true' }), /Command failed: gh/);
  assert.equal(existsSync(f.sftp), false);
});

test('tagged deployment revalidates the tag without requiring CI or creating a release', t => {
  const f = fixture(t);
  f.git('tag', 'v1.0.0');
  f.setCI([]);
  const result = f.run('deploy', { DEPLOY_HEAD: 'false', DEPLOY_TAG: 'v1.0.0' });
  assert.equal(result.status, 0, result.stderr);
  const calls = readFileSync(f.calls, 'utf8').trim().split('\n').map(line => JSON.parse(line));
  assert.equal(calls.length, 1);
  assert.ok(calls[0].includes('repos/example/site/commits/refs%2Ftags%2Fv1.0.0'));
  fails(f.run('deploy', { DEPLOY_HEAD: 'false', DEPLOY_TAG: 'v1.0.0', MOCK_REMOTE_SHA: 'c'.repeat(40) }), /ref changed/);
  fails(f.run('deploy', { DEPLOY_HEAD: 'false', DEPLOY_TAG: '' }), /mode and selected tag disagree/);
});

for (const head of [true, false]) {
  test(`${head ? 'HEAD' : 'tagged'} revalidation filters oversized commit responses before capturing stdout`, t => {
    const f = fixture(t);
    const path = join(f.root, 'commit.json');
    const commit = { sha: f.sha, files: [{ filename: 'large.txt', patch: 'x'.repeat(1_200_000) }] };
    const response = JSON.stringify(commit);
    assert.ok(Buffer.byteLength(response) > 1024 * 1024);
    writeFileSync(path, response);
    const overrides = { DEPLOY_HEAD: String(head), DEPLOY_TAG: head ? '' : 'v1.0.0', MOCK_COMMIT_RESPONSE: path };
    const result = f.run('deploy', overrides);
    assert.equal(result.status, 0, result.stderr);
    assert.equal(existsSync(f.sftp), true);
    const args = JSON.parse(readFileSync(f.calls, 'utf8').split('\n')[0]);
    assert.ok(args.includes('--jq'));
    assert.equal(args[args.indexOf('--jq') + 1], '{sha: .sha}');

    rmSync(f.sftp);
    writeFileSync(path, JSON.stringify({ ...commit, sha: 'c'.repeat(40) }));
    fails(f.run('deploy', overrides), /ref changed/);
    assert.equal(existsSync(f.sftp), false, 'a moved ref must still fail before connecting');
  });
}

test('a newer tag during the build does not change the pinned tagged deployment', t => {
  const f = fixture(t);
  f.git('tag', 'v1.0.0');
  const selected = f.run('select', { DEPLOY_HEAD: 'false' });
  assert.equal(selected.status, 0, selected.stderr);
  const outputs = Object.fromEntries(readFileSync(f.output, 'utf8').trim().split('\n').map(line => line.split('=')));
  f.git('checkout', 'production');
  f.git('commit', '--allow-empty', '-m', 'new release');
  f.git('tag', 'v1.1.0');
  const newer = f.git('rev-parse', 'HEAD');
  f.git('checkout', '--detach', outputs.sha);
  const result = f.run('deploy', { DEPLOY_HEAD: 'false', DEPLOY_SHA: outputs.sha, DEPLOY_TAG: outputs.tag,
    MOCK_REMOTE_SHA: newer,
    MOCK_REMOTE_REFS: JSON.stringify({ 'repos/example/site/commits/refs%2Ftags%2Fv1.0.0': f.sha }),
  });
  assert.equal(result.status, 0, result.stderr);
  const calls = readFileSync(f.calls, 'utf8').trim().split('\n').map(line => JSON.parse(line));
  assert.equal(calls.length, 1);
  assert.ok(calls[0].includes('repos/example/site/commits/refs%2Ftags%2Fv1.0.0'));
});

test('build directory validation rejects root, escapes, metadata, tools, empty output, and symlinks', t => {
  const f = fixture(t);
  mkdirSync(join(f.workspace, '.sftp-deploy-tools'));
  mkdirSync(join(f.workspace, 'empty'));
  mkdirSync(join(f.workspace, 'only-excluded'));
  writeFileSync(join(f.workspace, 'only-excluded', '.htaccess'), 'preserved');
  mkdirSync(join(f.workspace, 'only-excluded', 'subdir', '.htconfig'), { recursive: true });
  writeFileSync(join(f.workspace, 'only-excluded', 'subdir', '.htaccess'), 'preserved nested file');
  writeFileSync(join(f.workspace, 'only-excluded', 'subdir', '.htconfig', 'settings'), 'preserved nested directory');
  symlinkSync(f.root, join(f.workspace, 'outside'));
  symlinkSync(join(f.workspace, 'dist'), join(f.workspace, 'linked-dist'));
  for (const path of ['.', '..', '.git', '.sftp-deploy-tools', 'missing', 'empty', 'only-excluded', 'outside', 'linked-dist']) {
    assert.throws(() => deploymentDirectory(f.workspace, path), undefined, path);
  }
  symlinkSync(join(f.workspace, '.git', 'config'), join(f.workspace, 'dist', 'leak'));
  assert.throws(() => deploymentDirectory(f.workspace, 'dist'), /symlinks/);
  rmSync(join(f.workspace, 'dist', 'leak'));
  mkdirSync(join(f.workspace, 'dist', '.git'));
  assert.throws(() => deploymentDirectory(f.workspace, 'dist'), /Git metadata/);
  rmSync(join(f.workspace, 'dist', '.git'), { recursive: true });
  assert.equal(deploymentDirectory(f.workspace, 'dist'), join(f.workspace, 'dist'));
});

test('unsafe SFTP settings fail before connecting', t => {
  const f = fixture(t);
  for (const overrides of [
    { SFTP_HOST: '' }, { SFTP_HOST: 'host;command' }, { SFTP_PORT: '0' }, { SFTP_PORT: '65536' },
    { SFTP_PORT: '22;command' }, { SFTP_USERNAME: '-option' }, { SFTP_USERNAME: 'user\ncommand' },
    { REMOTE_PATH: '/' }, { REMOTE_PATH: '.' }, { REMOTE_PATH: '/srv/../' }, { REMOTE_PATH: '~' },
    { REMOTE_PATH: '~user' }, { REMOTE_PATH: 'ftp://other-host/site' }, { REMOTE_PATH: 'sftp://other-host/site' },
    { REMOTE_PATH: 'file:///tmp/site' }, { REMOTE_PATH: 'ftp:site' }, { REMOTE_PATH: 'site\ncommand' }, { SFTP_PASSWORD: '', SFTP_PRIVATE_KEY: '' }, { SFTP_KNOWN_HOSTS: '' },
  ]) {
    assert.notEqual(f.run('deploy', overrides).status, 0, JSON.stringify(overrides));
  }
  assert.equal(existsSync(f.sftp), false);
  assert.deepEqual(readdirSync(f.temporary), []);
});

test('password/key deployments pin host keys, keep credentials out of commands, and clean up after success or failure', t => {
  const f = fixture(t);
  for (const [status, key, password] of [['0', '', f.env.SFTP_PASSWORD], ['7', 'dummy-private-key', '']]) {
    const result = f.run('deploy', { MOCK_LFTP_STATUS: status, SFTP_PRIVATE_KEY: key, SFTP_PASSWORD: password,
      REMOTE_PATH: '/srv/site with "quotes"; !touch injected $HOME `touch injected` \\ end' });
    assert.equal(result.status, status === '0' ? 0 : 1, result.stderr);
    const record = JSON.parse(readFileSync(f.sftp, 'utf8'));
    assert.equal(record.password, password);
    assert.match(record.commands, /StrictHostKeyChecking=yes/);
    assert.match(record.commands, /UserKnownHostsFile=/);
    assert.match(record.commands, /GlobalKnownHostsFile=\/dev\/null/);
    assert.match(record.commands, /set sftp:auto-confirm no/);
    assert.match(record.commands, /--env-password/);
    assert.ok(record.commands.includes("mirror --reverse --transfer-all --verbose --exclude '(^|/)\\.ht'"));
    assert.ok(!record.commands.includes('--delete'));
    assert.match(record.commands, /find slot:deploy/);
    assert.ok(record.commands.includes('\\"quotes\\"; !touch injected $HOME `touch injected` \\\\ end'));
    if (password) assert.ok(!record.commands.includes(password));
    if (key) {
      assert.ok(!record.commands.includes(key));
      assert.match(record.commands, /IdentitiesOnly=yes/);
      assert.equal(record.files.find((file: { name: string }) => file.name === 'identity').content, `${key}\n`);
    }
    assert.ok(record.files.every((file: { mode: number }) => file.mode === 0o600));
    assert.deepEqual(readdirSync(f.temporary), []);
    assert.equal(existsSync(join(f.workspace, 'injected')), false);
  }
});

for (const head of [true, false]) {
  for (const remoteNewer of [true, false]) {
    test(`real SFTP replaces ${remoteNewer ? 'newer' : 'same-timestamp'}, same-sized remote artifacts with the selected ${head ? 'HEAD' : 'tagged'} build`, t => {
      const f = fixture(t);
      const remote = join(f.root, 'destination');
      mkdirSync(remote);
      const source = join(f.workspace, 'dist', 'index.html');
      const target = join(remote, 'index.html');
      const html = '<script src="new.js"></script>\n';
      const previous = '<script src="old.js"></script>\n';
      assert.equal(Buffer.byteLength(html), Buffer.byteLength(previous));
      writeFileSync(source, html);
      writeFileSync(target, previous);
      const timestamp = new Date('2024-01-01');
      const remoteTimestamp = remoteNewer ? new Date('2024-01-02') : timestamp;
      utimesSync(source, timestamp, timestamp);
      utimesSync(target, remoteTimestamp, remoteTimestamp);
      writeFileSync(join(f.workspace, 'dist', 'new.js'), 'new asset');
      writeFileSync(join(remote, 'old.js'), 'obsolete asset');
      if (!head) {
        f.git('tag', 'v1.0.0');
        f.setCI([]);
      }

      // Speak the real SFTP protocol over pipes, ignoring lftp's SSH arguments.
      // This preserves SFTP mirror semantics without an SSH daemon or authentication fixture.
      const connect = join(f.root, 'bin', 'sftp-connect');
      writeFileSync(connect, '#!/bin/sh\nexec "$SFTP_SERVER_BINARY"\n', { mode: 0o755 });
      const result = f.run('deploy', { DEPLOY_HEAD: String(head), DEPLOY_TAG: head ? '' : 'v1.0.0', REMOTE_PATH: remote,
        MOCK_REAL_LFTP: execFileSync('which', ['lftp'], { encoding: 'utf8' }).trim(),
        MOCK_SFTP_CONNECT: `'${connect}'`,
        SFTP_SERVER_BINARY: process.env.SFTP_SERVER_BINARY || '/usr/lib/openssh/sftp-server',
      });
      assert.equal(result.status, 0, result.stderr);
      assert.equal(readFileSync(join(remote, 'new.js'), 'utf8'), 'new asset');
      assert.equal(existsSync(join(remote, 'old.js')), false);
      assert.equal(readFileSync(target, 'utf8'), html, 'HTML must reference the uploaded asset, not the deleted one');
      assert.deepEqual(readdirSync(f.temporary), []);
    });
  }
}

test('real file-backed upload failure prevents cleanup and removes temporary credentials', {
  skip: process.getuid?.() === 0 ? 'Requires an unprivileged user to enforce unreadable source permissions.' : false,
}, t => {
  const f = fixture(t);
  const remote = join(f.root, 'destination');
  mkdirSync(join(remote, 'obsolete-dir'), { recursive: true });
  writeFileSync(join(remote, 'obsolete.html'), 'keep obsolete file');
  writeFileSync(join(remote, 'obsolete-dir', 'old.html'), 'keep obsolete directory contents');
  chmodSync(join(f.workspace, 'dist', 'index.html'), 0o000);
  const result = f.run('deploy', { REMOTE_PATH: remote, SFTP_PRIVATE_KEY: 'dummy-private-key',
    MOCK_REAL_LFTP: execFileSync('which', ['lftp'], { encoding: 'utf8' }).trim(),
  });
  fails(result, /Permission denied/);
  const commands = JSON.parse(readFileSync(f.sftp, 'utf8')).commands;
  assert.ok(commands.includes('mirror '), 'the real upload must have been attempted');
  assert.ok(commands.includes('rm -- "./obsolete.html"'), 'cleanup must have been planned');
  assert.equal(readFileSync(join(remote, 'obsolete.html'), 'utf8'), 'keep obsolete file');
  assert.equal(readFileSync(join(remote, 'obsolete-dir', 'old.html'), 'utf8'), 'keep obsolete directory contents');
  assert.deepEqual(readdirSync(f.temporary), []);
});

test('real lftp preserves .ht entries at every depth while mirroring ordinary files', t => {
  const f = fixture(t);
  const local = join(f.workspace, 'dist');
  const remote = join(f.root, 'destination with "quotes" %');
  for (const directory of ['', 'subdir', 'subdir/deep']) {
    const source = join(local, directory);
    const target = join(remote, directory);
    mkdirSync(source, { recursive: true });
    mkdirSync(target, { recursive: true });
    writeFileSync(join(source, 'page.html'), 'new page');
    writeFileSync(join(source, '.hidden'), 'published hidden file');
    writeFileSync(join(source, '.htpasswd'), 'must not overwrite server credentials');
    writeFileSync(join(source, '.htnew'), 'must not upload');
    writeFileSync(join(target, '.htaccess'), 'server configuration');
    writeFileSync(join(target, '.htpasswd'), 'server credentials');
    writeFileSync(join(target, 'obsolete.html'), 'stale page');
    mkdirSync(join(source, '.htconfig'));
    mkdirSync(join(target, '.htconfig'));
    writeFileSync(join(source, '.htconfig', 'local-only'), 'must not upload');
    writeFileSync(join(target, '.htconfig', 'remote-only'), 'preserved directory');
  }
  for (const directory of ['obsolete-dir', 'obsolete-dir/deep']) {
    mkdirSync(join(remote, directory, '.htconfig'), { recursive: true });
    writeFileSync(join(remote, directory, '.htaccess'), 'protected obsolete configuration');
    writeFileSync(join(remote, directory, '.htpasswd'), 'protected obsolete credentials');
    writeFileSync(join(remote, directory, '.htconfig', 'settings'), 'protected obsolete directory');
    writeFileSync(join(remote, directory, 'stale.html'), 'delete');
  }
  mkdirSync(join(remote, 'unprotected', 'empty'), { recursive: true });
  writeFileSync(join(remote, 'unprotected', 'stale.html'), 'delete');
  mkdirSync(join(remote, 'retired', 'ancestor', 'deep'), { recursive: true });
  writeFileSync(join(remote, 'retired', 'ancestor', 'deep', '.htpasswd'), 'preserve all ancestors');
  for (const name of ['-option', 'sftp:other', 'odd "quotes"; $ % \\ name']) {
    writeFileSync(join(remote, name), 'delete without interpreting the name');
  }
  const outside = join(f.root, 'outside');
  mkdirSync(outside);
  writeFileSync(join(outside, '.htaccess'), 'outside configuration');
  symlinkSync(outside, join(remote, 'obsolete-link'));
  // Exercise the complete listing, upload, and cleanup path; only the transport is file-backed.
  const result = f.run('deploy', { REMOTE_PATH: remote,
    MOCK_REAL_LFTP: execFileSync('which', ['lftp'], { encoding: 'utf8' }).trim(),
  });
  assert.equal(result.status, 0, result.stderr);
  for (const directory of ['', 'subdir', 'subdir/deep']) {
    const target = join(remote, directory);
    assert.equal(readFileSync(join(target, 'page.html'), 'utf8'), 'new page');
    assert.equal(readFileSync(join(target, '.hidden'), 'utf8'), 'published hidden file');
    assert.equal(readFileSync(join(target, '.htaccess'), 'utf8'), 'server configuration');
    assert.equal(readFileSync(join(target, '.htpasswd'), 'utf8'), 'server credentials');
    assert.equal(readFileSync(join(target, '.htconfig', 'remote-only'), 'utf8'), 'preserved directory');
    assert.equal(existsSync(join(target, '.htconfig', 'local-only')), false);
    assert.equal(existsSync(join(target, '.htnew')), false);
    assert.equal(existsSync(join(target, 'obsolete.html')), false);
  }
  for (const directory of ['obsolete-dir', 'obsolete-dir/deep']) {
    assert.equal(readFileSync(join(remote, directory, '.htaccess'), 'utf8'), 'protected obsolete configuration');
    assert.equal(readFileSync(join(remote, directory, '.htpasswd'), 'utf8'), 'protected obsolete credentials');
    assert.equal(readFileSync(join(remote, directory, '.htconfig', 'settings'), 'utf8'), 'protected obsolete directory');
    assert.equal(existsSync(join(remote, directory, 'stale.html')), false);
  }
  assert.equal(existsSync(join(remote, 'unprotected')), false);
  assert.equal(readFileSync(join(remote, 'retired', 'ancestor', 'deep', '.htpasswd'), 'utf8'), 'preserve all ancestors');
  for (const name of ['-option', 'sftp:other', 'odd "quotes"; $ % \\ name', 'obsolete-link']) {
    assert.equal(existsSync(join(remote, name)), false);
  }
  assert.equal(readFileSync(join(outside, '.htaccess'), 'utf8'), 'outside configuration');
});

test('real lftp supports missing and existing absolute or relative destinations', t => {
  for (const relative of [false, true]) {
    const f = fixture(t);
    const remote = join(f.root, 'missing', 'destination');
    for (let attempt = 0; attempt < 2; attempt++) {
      const result = f.run('deploy', { REMOTE_PATH: relative ? 'missing/destination' : remote,
        MOCK_REAL_LFTP: execFileSync('which', ['lftp'], { encoding: 'utf8' }).trim(), MOCK_FILE_ROOT: f.root,
      });
      assert.equal(result.status, 0, result.stderr);
      assert.equal(readFileSync(join(remote, 'index.html'), 'utf8'), 'built site');
    }
  }
});

test('real lftp rejects file/directory conflicts before uploading or deleting protected descendants', t => {
  for (const directoryAtRemote of [true, false]) {
    const f = fixture(t);
    const remote = join(f.root, 'destination');
    mkdirSync(remote);
    if (directoryAtRemote) {
      mkdirSync(join(remote, 'index.html', 'deep'), { recursive: true });
      writeFileSync(join(remote, 'index.html', 'deep', '.htaccess'), 'protected');
    } else {
      mkdirSync(join(f.workspace, 'dist', 'conflict'));
      writeFileSync(join(remote, 'conflict'), 'original file');
    }
    const result = f.run('deploy', { REMOTE_PATH: remote,
      MOCK_REAL_LFTP: execFileSync('which', ['lftp'], { encoding: 'utf8' }).trim(),
    });
    fails(result, /entry types differ/);
    assert.ok(!JSON.parse(readFileSync(f.sftp, 'utf8')).commands.includes('mirror '));
    assert.equal(readFileSync(directoryAtRemote ? join(remote, 'index.html', 'deep', '.htaccess') : join(remote, 'conflict'), 'utf8'),
      directoryAtRemote ? 'protected' : 'original file');
    assert.deepEqual(readdirSync(f.temporary), []);
  }
});

test('cleanup rejects incomplete, escaping, malformed, and control-character listings', t => {
  const f = fixture(t);
  const root = 'sftp://example.invalid/site/';
  for (const listing of ['', root, `${root}\n${root}old`, 'unexpected\n',
    `${root}\nsftp://example.invalid/elsewhere/old\n`, `${root}\n${root}%2E%2E/old\n`,
    `${root}\n${root}bad%2Fname\n`, `${root}\n${root}bad%\n`, `${root}\n${root}bad%0Aname\n`,
  ]) {
    assert.throws(() => cleanupCommands(join(f.workspace, 'dist'), listing));
  }
});

test('remote manifests can exceed the default child-process output buffer', t => {
  const f = fixture(t);
  const root = 'sftp://example.invalid/site/';
  const listing = root + '\n' + Array.from({ length: 6_000 }, (_, index) =>
    `${root}.ht${index}-${'x'.repeat(160)}\n`).join('');
  assert.ok(Buffer.byteLength(listing) > 1024 * 1024);
  const path = join(f.root, 'listing');
  writeFileSync(path, listing);
  const result = f.run('deploy', { MOCK_LISTING_FILE: path });
  assert.equal(result.status, 0, result.stderr);
  const commands = JSON.parse(readFileSync(f.sftp, 'utf8')).commands;
  assert.ok(commands.includes('mirror '));
  assert.ok(!/^rm(?:dir)? /m.test(commands), 'protected entries must not be deleted');
});

test('listing failures prevent upload and cleanup even with partial output', t => {
  const f = fixture(t);
  fails(f.run('deploy', { MOCK_LIST_STATUS: '1', MOCK_LISTING: 'sftp://example.invalid/site/\n' }), /Command failed: lftp/);
  assert.ok(!JSON.parse(readFileSync(f.sftp, 'utf8')).commands.includes('mirror '));
  assert.deepEqual(readdirSync(f.temporary), []);
});

test('real lftp fails safely if an obsolete directory gains protected contents after listing', t => {
  const f = fixture(t);
  const remote = join(f.root, 'destination');
  mkdirSync(join(remote, 'obsolete'), { recursive: true });
  const commands = cleanupCommands(join(f.workspace, 'dist'), 'file:/destination/\nfile:/destination/obsolete/\n');
  assert.deepEqual(commands, ['rmdir -- "./obsolete"']);
  writeFileSync(join(remote, 'obsolete', '.htaccess'), 'new protected configuration');
  const result = spawnSync('lftp', ['--norc'], {
    input: ['set cmd:fail-exit yes', 'open file:///', `cd ${lftpQuote(remote)}`, ...commands, 'bye', ''].join('\n'),
    encoding: 'utf8', timeout: 10_000,
  });
  fails(result, /Directory not empty/);
  assert.equal(readFileSync(join(remote, 'obsolete', '.htaccess'), 'utf8'), 'new protected configuration');
});

test('ordinary absolute and relative remote paths stay within the configured SFTP connection', t => {
  const f = fixture(t);
  for (const remote of ['/srv/site', 'site', 'site/subdirectory']) {
    const result = f.run('deploy', { REMOTE_PATH: remote });
    assert.equal(result.status, 0, result.stderr);
    assert.ok(JSON.parse(readFileSync(f.sftp, 'utf8')).commands.includes(lftpQuote(`${remote}/`)));
  }
});

test('deployment uses the captured helper runtime even when build Node.js cannot run TypeScript', t => {
  const f = fixture(t);
  const node = join(f.root, 'bin', 'node');
  writeFileSync(node, '#!/bin/sh\necho wrong-node >&2\nexit 93\n', { mode: 0o755 });
  const step = workflow.jobs.deploy.steps.find((value: { name: string }) => value.name === 'Deploy to SFTP');
  const result = spawnSync('bash', ['-e', '-o', 'pipefail', '-c', step.run], {
    cwd: f.workspace, encoding: 'utf8', env: { ...f.env,
      DEPLOY_NODE: process.execPath, WORKFLOW_TOOLS: fileURLToPath(new URL('../../', import.meta.url)),
    },
  });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(existsSync(f.sftp), true);
});

test('lftp quoting rejects control characters and escapes its own metacharacters', () => {
  assert.equal(lftpQuote('a"b\\c$d`e'), '"a\\"b\\\\c$d`e"');
  for (const value of ['\n', '\r', '\0', '\t']) assert.throws(() => lftpQuote(value), /control characters/);
});

test('workflow uses read-only permissions, pinned tools, shared non-cancelling concurrency, and step-scoped secrets', () => {
  assert.deepEqual(workflow.permissions, { actions: 'read', contents: 'read' });
  assert.equal(workflow.on.workflow_call.inputs['deploy-head'].default, false);
  assert.deepEqual(Object.keys(workflow.on.workflow_call.secrets).sort(), ['SFTP_PASSWORD', 'SFTP_PRIVATE_KEY']);
  assert.ok(!Object.keys(workflow.on.workflow_call.inputs).some(name => name.startsWith('sftp-')));
  assert.equal(workflow.concurrency['cancel-in-progress'], false);
  assert.equal(workflow.concurrency.group, "${{ inputs.concurrency-group || 'sftp-deploy' }}");
  const job = workflow.jobs.deploy;
  assert.equal(job['runs-on'], 'ubuntu-26.04');
  assert.equal(job.defaults.run.shell, 'bash');
  const steps = job.steps;
  const step = (name: string) => steps.find((value: { name: string }) => value.name === name);
  assert.deepEqual(step('Check out workflow tools').with, {
    repository: '${{ job.workflow_repository }}', ref: '${{ job.workflow_sha }}',
    path: '.sftp-deploy-tools', 'persist-credentials': false,
  });
  assert.equal(step('Check out default branch').with.ref, '${{ github.event.repository.default_branch }}');
  assert.equal(step('Check out default branch').with['fetch-depth'], 0);
  assert.equal(step('Check out default branch').with['persist-credentials'], false);
  assert.equal(step('Install dependencies').run, 'npm ci --include=dev');
  assert.equal(step('Build').run, '${{ inputs.build-command }}');
  const deployEnv = step('Deploy to SFTP').env;
  assert.equal(deployEnv.DEPLOY_NODE, '${{ steps.source.outputs.node }}');
  for (const name of ['SFTP_HOST', 'SFTP_USERNAME', 'SFTP_KNOWN_HOSTS']) {
    assert.equal(deployEnv[name], `\${{ vars.${name} }}`);
  }
  assert.equal(deployEnv.SFTP_PORT, "${{ vars.SFTP_PORT || '22' }}");
  assert.equal(deployEnv.REMOTE_PATH, '${{ vars.SFTP_REMOTE_PATH }}');
  for (const name of ['SFTP_PASSWORD', 'SFTP_PRIVATE_KEY']) {
    assert.equal(deployEnv[name], `\${{ secrets.${name} }}`);
  }
  assert.match(step('Set up deployment Node.js').with['node-version'], /^\d+$/);
  assert.ok(steps.indexOf(step('Set up deployment Node.js')) < steps.indexOf(step('Select deployment commit and verify CI')));
  assert.ok(steps.indexOf(step('Select deployment commit and verify CI')) < steps.indexOf(step('Install dependencies')));
  assert.ok(steps.indexOf(step('Build')) < steps.indexOf(step('Deploy to SFTP')));
  for (const value of steps) {
    if (value.uses) assert.match(value.uses, /@[a-f0-9]{40}$/);
    if (value.name !== 'Deploy to SFTP') assert.ok(!JSON.stringify(value).includes('secrets.'));
  }
  assert.ok(!JSON.stringify(job.env).includes('secrets.'));
  assert.ok(!JSON.stringify(workflow).includes('contents: write'));
});

test('invocation guard accepts only schedule/dispatch on the default branch with a build command', () => {
  const script = workflow.jobs.deploy.steps[0].run;
  const env = { ...process.env, DEFAULT_BRANCH: 'production', GITHUB_REF: 'refs/heads/production',
    GITHUB_EVENT_NAME: 'schedule', BUILD_COMMAND: 'npm run build' };
  for (const event of ['schedule', 'workflow_dispatch']) {
    assert.equal(spawnSync('bash', ['-c', script], { env: { ...env, GITHUB_EVENT_NAME: event } }).status, 0);
  }
  for (const overrides of [{ GITHUB_EVENT_NAME: 'push' }, { GITHUB_REF: 'refs/heads/main' },
    { DEFAULT_BRANCH: '' }, { BUILD_COMMAND: '' }, { BUILD_COMMAND: ' \n\t' }]) {
    assert.notEqual(spawnSync('bash', ['-c', script], { env: { ...env, ...overrides } }).status, 0);
  }
});
