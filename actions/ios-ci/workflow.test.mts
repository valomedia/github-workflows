/*
 * Copyright (c) 2026.
 * valo.media GmbH
 * All rights reserved.
 */

/**
 * Exercise reusable iOS workflow contracts and embedded Bash on Linux.
 * Apple commands are replaced with local stubs; no simulator or signing is used.
 */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test, type TestContext } from 'node:test';
import { runInNewContext } from 'node:vm';

const require = createRequire(import.meta.url);
const { load } = require('js-yaml');
const workflow = load(readFileSync(new URL('../../.github/workflows/ios-ci.yml', import.meta.url), 'utf8'));

interface Step {
  name: string;
  id?: string;
  if?: string;
  run?: string;
  uses?: string;
  env?: Record<string, string>;
  with?: Record<string, unknown>;
}

/** Return a required step by its visible name, failing clearly if it was removed. */
function step(job: string, name: string): Step {
  const found = workflow.jobs[job].steps.find((value: Step) => value.name === name);
  assert.ok(found, `${job}: missing ${name}`);
  return found;
}

/** Evaluate the limited boolean expressions used by signing and artifact gates. */
function condition(value: string, bindings: Record<string, unknown>): boolean {
  const expression = value.replace(/^\$\{\{\s*|\s*\}\}$/g, '')
    .replace(/inputs\.([a-z-]+)/g, 'inputs["$1"]');
  return Boolean(runInNewContext(expression, { always: () => true, ...bindings }));
}

/** Run embedded Bash with mock native tools and paths containing spaces. */
function fixture(t: TestContext) {
  const root = mkdtempSync(join(tmpdir(), 'ios workflow '));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const bin = join(root, 'bin');
  mkdirSync(bin);
  const argumentsPath = join(root, 'arguments');
  const resultBundle = join(root, 'Instrumented Tests.xcresult');
  const screenshots = join(root, 'Screenshots');
  const githubEnv = join(root, 'github-env');
  for (const [name, script] of Object.entries({
    xcodebuild: 'printf "%s\\0" "$@" > "$ARGUMENTS_PATH"\nexit "${MOCK_STATUS:-0}"',
    xcrun: 'printf "%s\\0" "$@" > "$ARGUMENTS_PATH"\nprintf "attachment export log\\n"\nexit "${MOCK_STATUS:-0}"',
    sudo: 'printf "%s\\0" "$@" > "$ARGUMENTS_PATH"',
  })) {
    const path = join(bin, name);
    writeFileSync(path, `#!/usr/bin/env bash\nset -euo pipefail\n${script}\n`);
    chmodSync(path, 0o755);
  }
  const env = {
    ...process.env,
    PATH: `${bin}:${process.env.PATH}`,
    ARGUMENTS_PATH: argumentsPath,
    GITHUB_ENV: githubEnv,
    IOS_CI_WORKSPACE: 'App $(touch injected).xcworkspace',
    IOS_CI_SCHEME: 'App CI',
    IOS_CI_SIMULATOR_UDID: 'requested-udid',
    IOS_CI_RESULT_BUNDLE_PATH: resultBundle,
    IOS_CI_SCREENSHOTS_PATH: screenshots,
    IOS_CI_ONLY_TESTING: '',
    IOS_CI_SKIP_TESTING: '',
  };
  function run(value: Step, overrides: Record<string, string> = {}) {
    assert.ok(value.run);
    return spawnSync('bash', ['--noprofile', '--norc', '-e', '-o', 'pipefail', '-c', value.run], {
      cwd: root, env: { ...env, ...overrides }, encoding: 'utf8',
    });
  }
  function args(): string[] {
    return readFileSync(argumentsPath, 'utf8').split('\0').slice(0, -1);
  }
  return { root, env, resultBundle, screenshots, githubEnv, run, args };
}

test('simulator device is required with no default and all jobs use the pinned helper', () => {
  const input = workflow.on.workflow_call.inputs['simulator-device'];
  assert.equal(input.required, true);
  assert.equal(input.type, 'string');
  assert.equal('default' in input, false);
  assert.deepEqual(workflow.permissions, { contents: 'read' });
  assert.equal(workflow.defaults.run.shell, 'bash');
  for (const job of Object.keys(workflow.jobs)) {
    assert.equal(step(job, 'Create iOS simulator').run, 'python3 "$IOS_CI_TOOLS/simulator.py"');
    assert.deepEqual(step(job, 'Check out workflow tools').with, {
      repository: '${{ job.workflow_repository }}', ref: '${{ job.workflow_sha }}',
      path: '.ios-ci-tools', 'persist-credentials': false,
    });
    assert.equal(step(job, 'Check out repository').with?.['persist-credentials'], false);
  }
});

test('unsigned defaults and existing command overrides remain available', () => {
  const inputs = workflow.on.workflow_call.inputs;
  assert.equal(inputs['signing-enabled'].default, false);
  assert.equal(inputs['instrumented-test-screenshots'].default, false);
  for (const [job, custom, defaultStep, input] of [
    ['build', 'Build app', 'Build app with xcodebuild', 'build-command'],
    ['unit-tests', 'Unit tests', 'Unit tests with xcodebuild', 'unit-test-command'],
    ['instrumented-tests', 'Instrumented tests', 'Instrumented tests with xcodebuild', 'instrumented-test-command'],
  ]) {
    assert.equal(step(job, custom).run, `\${{ inputs.${input} }}`);
    for (const command of ['', './custom.sh']) {
      assert.equal(condition(step(job, custom).if!, { inputs: { [input]: command } }), command !== '');
      assert.equal(condition(step(job, defaultStep).if!, { inputs: { [input]: command } }), command === '');
    }
  }
});

test('default xcodebuild commands preserve argument boundaries and test selections', (t) => {
  const f = fixture(t);
  const base = ['-workspace', f.env.IOS_CI_WORKSPACE, '-scheme', 'App CI',
    '-destination', 'platform=iOS Simulator,id=requested-udid'];
  assert.equal(f.run(step('build', 'Build app with xcodebuild')).status, 0);
  assert.deepEqual(f.args(), ['build', ...base, 'CODE_SIGNING_ALLOWED=NO']);
  assert.equal(f.run(step('unit-tests', 'Unit tests with xcodebuild'), { IOS_CI_ONLY_TESTING: 'App Tests' }).status, 0);
  assert.deepEqual(f.args(), ['test', ...base, '-only-testing:App Tests', 'CODE_SIGNING_ALLOWED=NO']);
  assert.equal(f.run(step('instrumented-tests', 'Instrumented tests with xcodebuild'), {
    IOS_CI_ONLY_TESTING: 'UITests', IOS_CI_SKIP_TESTING: 'UITests/Launch\r\n\nUITests/Tests/performance\n',
  }).status, 0);
  assert.deepEqual(f.args(), ['test', ...base, '-resultBundlePath', f.resultBundle,
    '-only-testing:UITests', '-skip-testing:UITests/Launch', '-skip-testing:UITests/Tests/performance',
    'CODE_SIGNING_ALLOWED=NO']);
  assert.equal(existsSync(join(f.root, 'injected')), false);
  assert.equal(f.run(step('unit-tests', 'Unit tests with xcodebuild')).status, 0);
  assert.deepEqual(f.args(), ['test', ...base, 'CODE_SIGNING_ALLOWED=NO']);
});

test('Xcode selection quotes the supplied path and native build/test failure propagates', (t) => {
  const f = fixture(t);
  assert.equal(f.run(step('lint', 'Select Xcode'), { IOS_CI_XCODE_PATH: '/Applications/Xcode CI.app' }).status, 0);
  assert.deepEqual(f.args(), ['xcode-select', '-s', '/Applications/Xcode CI.app']);
  for (const [job, name] of [
    ['build', 'Build app with xcodebuild'], ['unit-tests', 'Unit tests with xcodebuild'],
    ['instrumented-tests', 'Instrumented tests with xcodebuild'],
  ]) {
    assert.equal(f.run(step(job, name), { MOCK_STATUS: '65' }).status, 65);
  }
});

test('instrumented result paths are published to custom commands', (t) => {
  const f = fixture(t);
  assert.equal(f.run(step('instrumented-tests', 'Prepare instrumented test results')).status, 0);
  assert.equal(readFileSync(f.githubEnv, 'utf8'),
    `IOS_CI_RESULT_BUNDLE_PATH=${f.resultBundle}\nIOS_CI_SCREENSHOTS_PATH=${f.screenshots}\n`);
});

test('screenshot export fails for missing bundles and preserves export errors and logs', (t) => {
  const f = fixture(t);
  const exportStep = step('instrumented-tests', 'Export instrumented test screenshots');
  const missing = f.run(exportStep);
  assert.equal(missing.status, 1);
  assert.match(missing.stdout, /No instrumented test result bundle/);
  mkdirSync(f.resultBundle);
  assert.equal(f.run(exportStep).status, 0);
  assert.deepEqual(f.args(), ['xcresulttool', 'export', 'attachments', '--path', f.resultBundle,
    '--output-path', f.screenshots]);
  assert.match(readFileSync(join(f.screenshots, 'export.log'), 'utf8'), /attachment export log/);
  assert.equal(f.run(exportStep, { MOCK_STATUS: '17' }).status, 17);
});

test('test failure never suppresses result upload or enabled screenshots', () => {
  const job = 'instrumented-tests';
  const inputs = { 'instrumented-test-screenshots': true, 'instrumented-test-screenshots-command': './rename.sh' };
  for (const name of ['Export instrumented test screenshots', 'Upload instrumented test screenshots', 'Upload instrumented test results']) {
    assert.match(step(job, name).if!, /always\(\)/);
    assert.equal(condition(step(job, name).if!, { inputs }), true);
  }
  const post = step(job, 'Postprocess instrumented test screenshots');
  for (const outcome of ['success', 'failure', 'skipped']) {
    assert.equal(condition(post.if!, { inputs, steps: { screenshots: { outcome } } }), outcome === 'success');
  }
  assert.equal(step(job, 'Upload instrumented test screenshots').with?.['if-no-files-found'], 'error');
  assert.equal(step(job, 'Upload instrumented test results').with?.['if-no-files-found'], 'warn');
  assert.equal(condition(step(job, 'Export instrumented test screenshots').if!, {
    inputs: { 'instrumented-test-screenshots': false },
  }), false);
});

test('signing requires opt-in, a permitted event, and a non-Dependabot actor', () => {
  const gate = step('build', 'Set up ad-hoc signing').if!;
  for (const enabled of [true, false]) {
    for (const actor of ['author', 'dependabot[bot]']) {
      for (const event of ['push', 'pull_request', 'workflow_dispatch', 'pull_request_target']) {
        for (const head of ['owner/app', 'fork/app']) {
          const allowed = enabled && actor !== 'dependabot[bot]' &&
            (event === 'push' || (event === 'pull_request' && head === 'owner/app'));
          assert.equal(condition(gate, {
            inputs: { 'signing-enabled': enabled },
            github: { actor, event_name: event, repository: 'owner/app',
              event: { pull_request: { head: { repo: { full_name: head } } } } },
          }), allowed);
        }
      }
    }
  }
});

test('signing secrets are optional and scoped to setup; cleanup covers partial failures', () => {
  for (const secret of Object.values(workflow.on.workflow_call.secrets) as { required: boolean }[]) {
    assert.equal(secret.required, false);
  }
  for (const job of Object.keys(workflow.jobs)) {
    for (const value of workflow.jobs[job].steps as Step[]) {
      if (JSON.stringify(value).includes('secrets.')) assert.equal(value.id, 'signing');
    }
  }
  const cleanup = step('build', 'Clean up signing assets');
  assert.match(cleanup.if!, /always\(\)/);
  for (const outcome of ['success', 'failure', 'cancelled', 'skipped', '']) {
    assert.equal(condition(cleanup.if!, { steps: { signing: { outcome } } }), !['skipped', ''].includes(outcome));
  }
  for (const name of ['Configure app signing', 'Archive app', 'Export ad-hoc IPA', 'Upload ad-hoc IPA']) {
    assert.match(step('build', name).if!, /steps.signing.outcome == 'success'/);
    assert.doesNotMatch(step('build', name).if!, /always\(\)/);
  }
  assert.equal(step('build', 'Upload ad-hoc IPA').with?.['if-no-files-found'], 'error');
});
