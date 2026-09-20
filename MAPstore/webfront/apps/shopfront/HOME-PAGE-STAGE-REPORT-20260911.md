# Shopfront HomePage stage report

Date: 2026-09-11

## Scope

- Implemented only the buyer-facing Shopfront home page and its home-specific styling/test.
- Preserved the warm ivory and cobalt marketplace direction.
- Reused `public/images/marketplace/global-discovery-v1.jpg` as decorative discovery artwork; it is not product inventory.
- Preserved live `useCategories()` and `useMarketplaceProducts()` calls. No generated or fixture product data was added.
- No changes to `shop.tsx`, order/checkout, API/types/i18n, ERP, README, or shared runner.

## Changed files

- `src/components/home.tsx`
- `src/styles/marketplace.css`
- `src/components/home.behavior.test.mjs`
- `src/components/home.component.behavior.test.mjs`

## Delivered behavior

- Search-first hero with accessible GET search form.
- Desktop/mobile discovery links and real category navigation.
- Live latest, sale, and rated product shelves using existing product cards and seller/price data.
- Explicit loading skeletons, retryable error states, empty states, keyboard focus treatment, reduced-motion compatibility, RTL artwork mirroring, and mobile horizontal overflow containment.
- No generated imagery is used as a product image.

## Evidence

- Passed: `node --test src/components/home.behavior.test.mjs` (1 test, 1 pass).
- Component behavior test added separately with explicit local fixtures; it covers loading-to-render, empty, error/retry, and basename-aware encoded search behavior. This test is not real API evidence.
- Passed: `node --test src/components/home.component.behavior.test.mjs` (4 behavior subtests, 5 total tests including the parent suite, 0 failures). The mounted test uses the same Provider stack as the app (`QueryClientProvider`, `I18nProvider`, `CartProvider`, `UIProvider`, and basename-aware memory router).
- The mounted fixture run emitted an environment-only Vite HMR WebSocket bind warning on port `24678`, plus an existing shared `src/components/ui.tsx` `Img` warning for `fetchPriority`; neither was changed in this HomePage-only test task.
- Playwright screenshot check: blocked because this workspace has no resolvable `playwright` or `@playwright/test` package. The Vite server started successfully at `http://127.0.0.1:5180/store/`, but no non-Playwright browser automation or dependency installation was used.
- Screenshots: not produced due to the Playwright runtime blocker; this is intentionally recorded as unverified rather than claimed complete.
