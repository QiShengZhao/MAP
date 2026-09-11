# Shop development batch 05 / 2026-09-10

## Scope

The third-batch ERP publication-diff/log browser gap is closed, as are merchant
article shelf failure/retry and quotation DOM lifecycle fixture issues. T09
collection real-browser acceptance also passed after correcting unsupported
ordering assumptions; it proves actual returned products, limits and isolation.
The full T00-T17 plan is not yet complete. No commit, push or deployment.
ERP stays desktop-browser only; buyer storefront keeps mobile support.

## T09: schema-to-renderer consistency

Owner: main. Render the fields actually accepted by ERP schema: hero title,
subtitle, image_url and cta_url; rich_text.text; grid.columns. Preserve safe
legacy reads without overriding explicit empty current fields. Reject executable
or ambiguous URLs in hero presentation. The same renderer serves configured
storefront and preview. Carry the shared buyer destination and language into
published layout query identity; non-404 failures must be visible and retryable.

Changed Shopfront `storefront/content.tsx`; added `module-presentation.ts` and
`module-presentation.test.mjs`. Five helper tests passed. Type/build and actual
browser results are recorded separately, not inferred from helper success.

## T08: merchant-friendly property editing

Owner: Terra / Faraday. Replace exposed schema keys with meaningful Chinese
labels/help for the existing schema, multiline text for actual body, suitable
bounded numeric inputs and relative-path-compatible URL inputs. Preserve schema,
autosave, edit history, publication cache refresh and buyer preview. No mobile ERP.

## Real service module acceptance

Owner: Terra / Erdos. Publish actual hero/rich-text/grid content in an isolated
merchant, then inspect buyer desktop/mobile image loading, rendered subtitle and
body, CTA destination, configured columns and destination visibility. Use an
existing real generated illustration as an explicit test image, not a fabricated
product. Capture screenshots and clean up temporary services. No API mocks.

## Renderer local build evidence

Five `module-presentation.test.mjs` tests, Shopfront typecheck and production
build passed, all exit 0. Actual module/browser acceptance is still pending.
The build's pre-existing Vite `__dirname` advisory is non-fatal.

## T08 property editor implementation evidence

Faraday updated `editor-state.ts` field metadata and `StorefrontEditorPage.tsx`
controls with Chinese labels/help, title/subtitle constraints, safe-relative URL
hints, 5-row plain-text textarea (12000-character maximum) and collection limit
integer control (1..48). Payload/schema, autosave, undo/redo and publication-log
cache updates remain intact. ERP remains desktop-browser only.
`verify:storefront-editor`, six editor-history tests, typecheck and build passed.
Existing policy browser scripts are being adjusted to the new textarea; a field
metadata contract alone is not proof of the updated browser interaction.

Policy script compatibility update: `shop_policy_playwright.cjs` and
`opening_readiness_playwright.cjs` now locate the `正文` textarea by its exact
accessible label instead of selecting the first input. No assertions were removed
or added, and these two scripts were not rerun in this update. Real module
acceptance is still running under Erdos; no completion claim is made for it.

## Module real-service browser result

Erdos's new `shop_modules_local_harness.py` and `shop_modules_playwright.cjs`
passed 25 checks, exit 0: actual ERP API publication, loaded configured image,
subtitle/text rendering, internal CTA navigation, US/CN module visibility, and
buyer 1440px/390px viewport bounds. Screenshots were inspected. Evidence:
`/tmp/map-shop-modules-acceptance/evidence.json`, `modules-390-US.png`,
`modules-1440-CN.png`. Temporary services/database were cleaned.

This run used an empty product database: columns=3 was persisted but a nonempty
three-column grid was not observed. A follow-up uses actual isolated test product
rows and real APIs to verify computed columns and cards, without replacing API
responses. Column-layout acceptance remains pending until that result arrives.

## Nonempty grid acceptance closed

The follow-up retained prior coverage and passed all 31 real-browser checks.
Four isolated TEST products were returned by the real product API. At 1440px,
computed grid columns were 448px / 448px / 448px and the fourth card wrapped;
at 390px, two 171px columns rendered without page overflow. Image, CTA, US/CN
visibility and a separate empty merchant remained covered. Only the harness and
browser script changed. Evidence is in `/tmp/map-shop-modules-acceptance`.
Temporary services and databases were cleaned. This resolves the earlier missing
nonempty-grid proof, not the entire development plan.
