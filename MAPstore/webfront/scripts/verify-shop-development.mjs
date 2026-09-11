import { spawnSync } from 'node:child_process';
import { writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = fileURLToPath(new URL('..', import.meta.url));
const args = process.argv.slice(2);
let scope = 'all';
let output;
for (let i = 0; i < args.length; i += 1) {
  if (args[i] === '--scope' && args[i + 1]) scope = args[++i];
  else if (args[i] === '--output' && args[i + 1]) output = args[++i];
  else throw new Error(`Unknown or incomplete argument: ${args[i]}`);
}
if (!['all', 'unit', 'typecheck', 'build'].includes(scope)) throw new Error('scope must be all, unit, typecheck or build');
const [major, minor] = process.versions.node.split('.').map(Number);
if (major < 22 || (major === 22 && minor < 6)) throw new Error('This TypeScript regression runner requires Node 22.6 or newer.');

const nodeTest = (id, app, file, useTestRunner = true) => ({
  id, group: 'unit', cwd: path.join(root, 'apps', app), command: process.execPath,
  args: ['--experimental-strip-types', ...(useTestRunner ? ['--test'] : []), file],
});
const npm = (id, group, app, script) => ({ id, group, cwd: path.join(root, 'apps', app), command: process.platform === 'win32' ? 'npm.cmd' : 'npm', args: ['run', script] });
const checks = [
  nodeTest('buyer-policy', 'shopfront', 'src/lib/shop-policy.test.mjs'),
  nodeTest('merchant-journal', 'shopfront', 'src/lib/shop-journal.test.mjs'),
  nodeTest('module-presentation', 'shopfront', 'src/storefront/module-presentation.test.mjs'),
  nodeTest('artwork-files', 'erp', 'src/storefront/artwork-library.test.mjs'),
  nodeTest('analytics-minimization', 'shopfront', 'src/lib/analytics-minimization.test.mjs'),
  nodeTest('quotation-identity', 'shopfront', 'src/lib/shipping-quote.contract.mjs', false),
  nodeTest('quotation-dom-lifecycle', 'shopfront', 'src/api/shipping-quote.lifecycle.contract.mjs', false),
  nodeTest('collection-source-contract', 'shopfront', 'src/storefront/collection-binding.contract.mjs', false),
  nodeTest('editor-history', 'erp', 'src/storefront/editor-history.test.cjs'),
  npm('editor-fields', 'unit', 'erp', 'verify:storefront-editor'),
  nodeTest('merchant-funnel-ui-contract', 'erp', 'src/pages/merchant-funnel.contract.mjs', false),
  npm('erp-typecheck', 'typecheck', 'erp', 'typecheck'),
  npm('shopfront-typecheck', 'typecheck', 'shopfront', 'typecheck'),
  npm('erp-build', 'build', 'erp', 'build'),
  npm('shopfront-build', 'build', 'shopfront', 'build'),
].filter(check => scope === 'all' || check.group === scope);

const report = {
  schema_version: 1, scope, started_at: new Date().toISOString(), node: process.version,
  evidence_kind: 'local_frontend_regression_only',
  exclusions: ['real-service browser journeys', 'backend regressions', 'production rollout', 'live payment or refund'],
  checks: [], status: 'running',
};
for (const check of checks) {
  console.log(`\n[${check.group}] ${check.id}`);
  const started = Date.now();
  const result = spawnSync(check.command, check.args, { cwd: check.cwd, stdio: 'inherit', env: process.env, timeout: 180_000 });
  const passed = result.status === 0 && !result.error && !result.signal;
  report.checks.push({ id: check.id, group: check.group, command: [check.command, ...check.args],
    exit_code: result.status, signal: result.signal || null, error: result.error?.message || null,
    elapsed_ms: Date.now() - started, status: passed ? 'passed' : 'failed' });
  if (!passed) break;
}
report.status = report.checks.length === checks.length && report.checks.every(check => check.status === 'passed') ? 'passed' : 'failed';
report.not_run = checks.slice(report.checks.length).map(check => check.id);
report.finished_at = new Date().toISOString();
if (output) writeFileSync(output, `${JSON.stringify(report, null, 2)}\n`, { flag: 'wx' });
console.log(`\nLocal frontend regression: ${report.status}; ${report.checks.filter(check => check.status === 'passed').length}/${checks.length} groups passed.`);
console.log('This result is not real-service browser or production acceptance.');
process.exitCode = report.status === 'passed' ? 0 : 1;
