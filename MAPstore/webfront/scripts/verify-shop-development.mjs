import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = fileURLToPath(new URL('..', import.meta.url));
const args = process.argv.slice(2);
let scope = 'all';
let output;
let buildDir;
let keepGoing = false;
for (let i = 0; i < args.length; i += 1) {
  if (args[i] === '--scope' && args[i + 1]) scope = args[++i];
  else if (args[i] === '--output' && args[i + 1]) output = args[++i];
  else if (args[i] === '--build-dir' && args[i + 1]) buildDir = path.resolve(args[++i]);
  else if (args[i] === '--keep-going') keepGoing = true;
  else throw new Error(`Unknown or incomplete argument: ${args[i]}`);
}
if (!['all', 'unit', 'typecheck', 'build'].includes(scope)) throw new Error('scope must be all, unit, typecheck or build');
const [major, minor] = process.versions.node.split('.').map(Number);
if (major < 22 || (major === 22 && minor < 12)) throw new Error('This TypeScript regression runner requires Node 22.12 or newer.');

const nodeTest = (id, app, file, useTestRunner = true) => ({
  id, group: 'unit', cwd: path.join(root, 'apps', app), command: process.execPath,
  args: ['--experimental-strip-types', ...(useTestRunner ? ['--test'] : []), file],
});
const npm = (id, group, app, script) => ({ id, group, cwd: path.join(root, 'apps', app), command: process.platform === 'win32' ? 'npm.cmd' : 'npm', args: ['run', script] });
const checks = [
  nodeTest('single-store-content', 'shopfront', 'src/components/content.behavior.test.mjs'),
  nodeTest('home-component-behavior', 'shopfront', 'src/components/home.component.behavior.test.mjs'),
  nodeTest('local-recommendations', 'shopfront', 'src/lib/recommendations.test.mjs'),
  nodeTest('buyer-accessibility', 'shopfront', 'src/components/accessibility.behavior.test.mjs'),
  nodeTest('storefront-seo', 'shopfront', 'src/seo/seo.behavior.test.mjs'),
  nodeTest('marketplace-navigation', 'shopfront', 'src/components/marketplace-navigation.behavior.test.mjs'),
  nodeTest('catalog-controls-behavior', 'shopfront', 'src/components/catalog-controls.behavior.test.mjs'),
  nodeTest('product-card-behavior', 'shopfront', 'src/components/product-card.behavior.test.mjs'),
  nodeTest('sparse-discovery-behavior', 'shopfront', 'src/components/sparse-discovery.behavior.test.mjs'),
  nodeTest('discovery-contract', 'shopfront', 'src/lib/discovery.contract.mjs', false),
  nodeTest('storefront-presets', 'erp', 'src/storefront/storefront-presets.test.cjs'),
  nodeTest('storefront-module-matrix', 'erp', 'src/storefront/storefront-module-matrix.test.cjs'),
  nodeTest('storefront-sort-behavior', 'erp', 'src/storefront/storefront-sort.behavior.test.cjs'),
  nodeTest('erp-unknown-module-behavior', 'erp', 'src/storefront/storefront-unknown-module.behavior.test.cjs'),
  nodeTest('shopfront-unknown-module-behavior', 'shopfront', 'src/storefront/storefront-unknown-module.behavior.test.cjs'),
  nodeTest('single-store-home', 'shopfront', 'src/storefront/store-home.test.mjs'),
  nodeTest('catalog-brand-filter-contract', 'shopfront', 'src/lib/catalog-brand-filter.contract.mjs'),
  nodeTest('catalog-attribute-filter-contract', 'shopfront', 'src/lib/catalog-attribute-filter.contract.mjs'),
  nodeTest('catalog-controls-accessibility-contract', 'shopfront', 'src/components/catalog-controls.accessibility.contract.mjs', false),
  nodeTest('ui-image-behavior', 'shopfront', 'src/components/ui-image.behavior.test.mjs'),
  nodeTest('product-image-fallback-contract', 'shopfront', 'src/components/product-image-fallback.contract.mjs', false),
  nodeTest('ui-product-card-layout', 'shopfront', 'src/components/ui-product-card-layout.behavior.test.cjs'),
  nodeTest('ui-accessibility-behavior', 'shopfront', 'src/components/ui-accessibility.behavior.test.cjs'),
  nodeTest('cart-drawer-behavior', 'shopfront', 'src/components/cart-drawer.behavior.test.mjs'),
  nodeTest('cart-drawer-visual-contract', 'shopfront', 'src/lib/cart-drawer-visual.contract.mjs', false),
  nodeTest('purchase-path-ui', 'shopfront', 'src/lib/purchase-path-ui.contract.mjs', false),
  nodeTest('shopfront-dictionaries', 'shopfront', 'src/i18n/dictionaries.test.mjs'),
  nodeTest('shopfront-locale', 'shopfront', 'src/i18n/locale.test.mjs'),
  nodeTest('shopfront-brand-localization', 'shopfront', 'src/i18n/brands.test.mjs'),
  nodeTest('buyer-wishlist', 'shopfront', 'src/pages/WishlistPage.behavior.test.mjs'),
  nodeTest('cart-groups', 'shopfront', 'src/lib/cart-groups.contract.mjs', false),
  nodeTest('cart-review', 'shopfront', 'src/lib/cart-review.contract.mjs', false),
  nodeTest('payment-availability', 'shopfront', 'src/lib/payment-availability.contract.mjs', false),
  nodeTest('support-floating-layout', 'shopfront', 'src/components/support-floating-layout.contract.mjs', false),
  nodeTest('production-assets-contract', 'shopfront', 'src/lib/production-assets.contract.mjs'),
  nodeTest('visual-assets-behavior', 'shopfront', 'src/components/visual-assets.behavior.test.cjs'),
  nodeTest('pdp-visual-hierarchy', 'shopfront', 'src/components/pdp-visual-hierarchy.behavior.test.mjs', false),
  nodeTest('analytics-consent-ui', 'shopfront', 'src/components/analytics-consent-ui.contract.mjs', false),
  nodeTest('opening-readiness-links-contract', 'erp', 'src/components/OpeningReadinessChecklist.links.contract.mjs'),
  nodeTest('fulfillment-readiness-contract', 'erp', 'src/lib/fulfillment-readiness.contract.mjs', false),
  nodeTest('platform-category-mapping-contract', 'shopfront', 'src/pages/CatalogAdminPage.platform-category-mappings.contract.mjs'),
  nodeTest('platform-category-mapping-behavior', 'shopfront', 'src/pages/CatalogAdminPage.platform-category-mappings.behavior.test.mjs'),
  nodeTest('home-page-behavior', 'shopfront', 'src/components/home.behavior.test.mjs'),
  nodeTest('refund-summary-behavior', 'shopfront', 'src/components/RefundSummaryPanel.behavior.test.mjs'),
  nodeTest('buyer-policy', 'shopfront', 'src/lib/shop-policy.test.mjs'),
  nodeTest('shop-journal-redirect', 'shopfront', 'src/lib/journal-redirect.test.mjs'),
  nodeTest('module-presentation', 'shopfront', 'src/storefront/module-presentation.test.mjs'),
  nodeTest('artwork-files', 'erp', 'src/storefront/artwork-library.test.mjs'),
  nodeTest('storefront-preview-contract', 'erp', 'src/lib/storefront-preview.contract.mjs', false),
  nodeTest('storefront-api-contract', 'erp', 'src/lib/storefront-api.contract.mjs', false),
  nodeTest('storefront-create-flow', 'erp', 'src/storefront/storefront-create-flow.test.cjs'),
  nodeTest('storefront-activities-contract', 'erp', 'src/storefront/storefront-activities.contract.mjs', false),
  nodeTest('t02-erp-auth-bootstrap-contract', 'erp', 'src/lib/t02-erp-auth-bootstrap.contract.mjs', false),
  nodeTest('t02-erp-page-accessibility-contract', 'erp', 'src/lib/t02-erp-page-accessibility.contract.mjs', false),
  nodeTest('analytics-minimization', 'shopfront', 'src/lib/analytics-minimization.test.mjs'),
  nodeTest('analytics-v1-contract', 'shopfront', 'src/lib/analytics-v1.contract.mjs', false),
  nodeTest('analytics-consent-contract', 'shopfront', 'src/state/analytics-consent.contract.mjs', false),
  nodeTest('track-contract', 'shopfront', 'src/api/track.contract.mjs', false),
  nodeTest('data-boundary-contract', 'shopfront', 'src/api/data-boundary.contract.mjs', false),
  nodeTest('page-view-tracker-contract', 'shopfront', 'src/lib/page-view-tracker.contract.mjs', false),
  nodeTest('pending-checkout-contract', 'shopfront', 'src/lib/pending-checkout.contract.mjs', false),
  nodeTest('pending-checkout-behavior', 'shopfront', 'src/lib/pending-checkout.behavior.test.mjs'),
  nodeTest('order-detail-contract', 'shopfront', 'src/lib/order-detail.contract.mjs', false),
  nodeTest('t12-landed-cost-contract', 'shopfront', 'src/lib/t12-landed-cost.contract.mjs', false),
  nodeTest('quotation-identity', 'shopfront', 'src/lib/shipping-quote.contract.mjs', false),
  nodeTest('quotation-dom-lifecycle', 'shopfront', 'src/api/shipping-quote.lifecycle.contract.mjs', false),
  nodeTest('collection-source-contract', 'shopfront', 'src/storefront/collection-binding.contract.mjs', false),
  nodeTest('editor-history', 'erp', 'src/storefront/editor-history.test.cjs'),
  nodeTest('editor-draft-reliability', 'erp', 'src/storefront/editor-draft-reliability.test.cjs'),
  npm('editor-fields', 'unit', 'erp', 'verify:storefront-editor'),
  nodeTest('merchant-funnel-ui-contract', 'erp', 'src/pages/merchant-funnel.contract.mjs', false),
  nodeTest('single-store-routes', 'shopfront', 'src/lib/single-store.test.mjs'),
  nodeTest('single-store-api', 'shopfront', 'src/api/single-store.behavior.test.mjs'),
  nodeTest('opening-readiness-contract', 'erp', 'src/components/OpeningReadinessChecklist.contract.mjs', false),
  nodeTest('opening-readiness-behavior', 'erp', 'src/components/OpeningReadinessChecklist.behavior.test.mjs'),
  nodeTest('offer-price-breakdown-behavior', 'shopfront', 'src/components/OfferPriceBreakdown.behavior.test.mjs'),
  nodeTest('variant-selection-contract', 'shopfront', 'src/lib/variant-selection.contract.mjs', false),
  nodeTest('offer-selection-contract', 'shopfront', 'src/lib/offer-selection.contract.mjs', false),
  npm('erp-typecheck', 'typecheck', 'erp', 'typecheck'),
  npm('shopfront-typecheck', 'typecheck', 'shopfront', 'typecheck'),
  npm('erp-build', 'build', 'erp', 'build'),
  npm('shopfront-build', 'build', 'shopfront', 'build'),
  npm('shopfront-production-mock-gate', 'build', 'shopfront', 'verify:production-mock-gate'),
].filter(check => scope === 'all' || check.group === scope);

if (buildDir) {
  for (const check of checks) {
    if (check.id === 'erp-build') check.args.push('--', '--outDir', path.join(buildDir, 'erp'));
    if (check.id === 'shopfront-build') check.args.push('--', '--outDir', path.join(buildDir, 'store'));
    if (check.id === 'shopfront-production-mock-gate') check.args.push('--', path.join(buildDir, 'store'));
  }
}

const report = {
  schema_version: 1, scope, started_at: new Date().toISOString(), node: process.version,
  evidence_kind: 'local_frontend_regression_only',
  exclusions: ['real-service browser journeys', 'backend regressions', 'production rollout', 'live payment or refund'],
  checks: [], status: 'running',
};
for (const check of checks) {
  console.log(`\n[${check.group}] ${check.id}`);
  const started = Date.now();
  const cacheDir = mkdtempSync(path.join(tmpdir(), 'map-vite-regression-'));
  let result;
  try {
    result = spawnSync(check.command, check.args, {
      cwd: check.cwd,
      stdio: 'inherit',
      env: {
        ...process.env,
        MAP_VITE_TEST: '1',
        MAP_VITE_TEST_CACHE_DIR: cacheDir,
        VITE_USE_MOCK: '0',
        MAP_SHOPFRONT_REAL_API_ONLY: '1',
      },
      timeout: 180_000,
    });
  } finally {
    rmSync(cacheDir, { recursive: true, force: true });
  }
  const passed = result.status === 0 && !result.error && !result.signal;
  report.checks.push({ id: check.id, group: check.group, command: [check.command, ...check.args],
    exit_code: result.status, signal: result.signal || null, error: result.error?.message || null,
    elapsed_ms: Date.now() - started, status: passed ? 'passed' : 'failed' });
  if (!passed && !keepGoing) break;
}
report.status = report.checks.length === checks.length && report.checks.every(check => check.status === 'passed') ? 'passed' : 'failed';
report.not_run = checks.slice(report.checks.length).map(check => check.id);
report.finished_at = new Date().toISOString();
if (output) writeFileSync(output, `${JSON.stringify(report, null, 2)}\n`, { flag: 'wx' });
console.log(`\nLocal frontend regression: ${report.status}; ${report.checks.filter(check => check.status === 'passed').length}/${checks.length} groups passed.`);
console.log('This result is not real-service browser or production acceptance.');
process.exitCode = report.status === 'passed' ? 0 : 1;
