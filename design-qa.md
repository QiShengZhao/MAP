# Shopfront sparse discovery and fallback asset QA

## Comparison target

- Source visual truth: `/tmp/map-shopfront-demo-polish-playwright-20260912/home-desktop-1440.png` and `/tmp/map-shopfront-demo-polish-playwright-20260912/home-mobile-390.png`.
- Rendered implementation: `/tmp/map-shopfront-demo-polish-playwright-20260912-final/home-desktop-1440.png`, `/tmp/map-shopfront-demo-polish-playwright-20260912-final/home-mobile-390.png`, and `/tmp/map-shopfront-demo-polish-playwright-20260912-final/catalog-desktop-1440.png`.
- Combined focused comparisons: `/tmp/map-shopfront-demo-polish-playwright-20260912-final/home-desktop-before-after.png` and `/tmp/map-shopfront-demo-polish-playwright-20260912-final/home-mobile-before-after.png`.
- Viewports: desktop `1440 x 1000` and mobile `390 x 844`, device scale factor `1`.
- Full-page pixels: source desktop `1440 x 1910`, implementation desktop `1440 x 1935`; source and implementation mobile `390 x 3291`.
- State: English storefront, exactly two products returned by the real marketplace API, real categories, dismissed analytics prompt, no request interception or mock data.

## Findings

No actionable P0, P1, or P2 differences remain in the requested scope.

- Fonts and typography: unchanged from the established Shopfront design system; card title, merchant, price, and exploration-panel hierarchy remain readable at both viewports.
- Spacing and layout rhythm: the desktop cards now measure `320px` each instead of about `154px`; they fill the product side of the shelf without exceeding the bounded track, while the `415px` exploration panel remains aligned. Mobile cards remain `162px` each and the panel remains stacked without overflow.
- Colors and visual tokens: existing ivory, cobalt, border, and surface tokens are unchanged.
- Image quality and asset fidelity: real merchant images remain authoritative. Missing imagery uses the existing generated neutral asset with its original crop and visible honesty label.
- Copy and content: all product, category, shipping, and merchant content comes from existing real API data or existing product copy; no products, stores, totals, or claims were added.
- DOM semantics: the generated neutral fallback is a `figure` with a stable asset kind and `loading`/`loaded` state. Browser checks verify semantic state plus successful decoding and do not depend on the asset filename.

## Comparison history

1. Initial evidence showed the generic four-column discovery rule overriding the sparse grid at `1440px`, producing two `154px` cards and unused space. `/store/shop` visibly rendered the neutral generated asset, but the browser assertion could not identify it reliably.
2. The sparse selector was made more specific and its two tracks were bounded at `320px`. The fallback gained semantic figure, asset-kind, responsive-media, and load-state markers.
3. Post-fix Chrome Playwright passed `45/45` checks. Desktop card widths are `320px`; mobile card widths remain `162px`; runtime errors, console errors, request failures, and horizontal overflow are all zero.

Focused shelf comparisons were required because the full-page screenshots make the card-width regression too small to judge reliably. The catalog screenshot and DOM evidence cover the fallback asset state.

## Implementation checklist

- [x] Correct the desktop sparse-grid cascade.
- [x] Keep two real cards bounded and responsive.
- [x] Preserve the compact mobile layout.
- [x] Add stable generated-asset semantics without filename coupling.
- [x] Pass focused contracts and typecheck.
- [x] Pass real-service Chrome Playwright at both viewports.

final result: passed
