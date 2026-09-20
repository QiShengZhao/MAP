# T02/T06 shared image compatibility report

## Scope

`Img` now emits the lowercase native `fetchpriority="high"` attribute only for priority images, while non-priority images remain `loading="lazy"` without the unsupported React `fetchPriority` prop. Images now carry explicit width/height declarations. `ProductImage` supplies a stable non-empty alt fallback for products with no name and keeps the existing no-image accessible placeholder.

## Verification

- Real React/JSDOM mount and product-card layout tests: 2 passed, 0 failed. The mount test confirms native `fetchpriority`, eager/lazy loading, explicit dimensions, no-image alt fallback, and no `fetchPriority` warning.
- Shopfront typecheck: blocked by a pre-existing unrelated error at `src/components/shopping.tsx:24` (string not assignable to the country union). No out-of-scope production file was changed.
- Homepage real Playwright v1: failed before homepage assertions because the real isolated analytics-consent `POST` returned `403`; this failure is preserved at `/tmp/map-t02-t06-image-playwright-20260911/evidence.json`.
- Homepage real Playwright v3: 21/21 checks passed with real refusal/grant consent POSTs returning `200`, consent cookies present, real homepage API responses, search URL/query retention, desktop/mobile screenshots, empty/error states, overflow checks, and no runtime/console errors. Evidence is at `/tmp/map-t02-t06-image-playwright-20260911-v3/evidence.json`.
- Image semantics covered: priority image emits `fetchpriority="high"` and eager loading; normal image remains lazy and omits the React-warning prop; native width/height are present; empty image/name uses an accessible placeholder and non-empty product alt fallback.
- Visual fix: product cards now use direction-aware layout, min-width constraints, long-title wrapping, safe image alt fallback, and explicit image dimensions without dropping lazy loading. Responsive screenshots are `/tmp/map-t02-t06-image-playwright-20260911-v3/home-desktop-1440.png` and `/tmp/map-t02-t06-image-playwright-20260911-v3/home-mobile-390.png`; no-image fallback is covered by the mount test.
- Dedicated services used for the completed browser run: API `8697`, Shopfront `5698`; no mock or `route.fulfill` was used. Both services are now stopped.
- No README, runner, shared i18n/types, or API files changed.
