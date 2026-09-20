# T08 storefront keyboard sorting stage report

## Scope

The existing editor had pointer drag-and-drop and mouse/keyboard-focusable text buttons, but no explicit keyboard sorting shortcut, boundary feedback, or screen-reader announcement. The dedicated editor change adds `Alt+ArrowUp` / `Alt+ArrowDown`, native disabled states at the first/last module, `aria-setsize` / `aria-posinset`, and a polite live status. It continues to use the existing `moveModule` and `updateModules` paths, so undo/redo, revision saves, and the three controlled presets remain unchanged.

## Verification

- Dedicated behavior test: `node --test MAPstore/webfront/apps/erp/src/storefront/storefront-sort.behavior.test.cjs` -> 2 passed, 0 failed.
- ERP typecheck: `npm run typecheck --workspace=@map/erp` -> passed (`tsc --noEmit`).
- Real ERP desktop Playwright: `T08_ERP_BASE=http://127.0.0.1:5375 node MAPstore/webfront/scripts/verify-storefront-sort-playwright.cjs` -> 8/8 passed on a fresh isolated API at `8397`; all observed storefront API responses were successful, no mock/`route.fulfill`, no runtime or console errors.
- Real coverage: created an isolated page, applied the existing product-dense preset, verified first/last button disabled states, moved the first module with `Alt+ArrowDown`, verified order change and persisted `PUT /draft 200`, then verified bottom-boundary live feedback.
- Screenshot: `/private/tmp/map-t08-sort-erp-1440-1789103414855.png`.
- No shared files, README, runner, API, types, or i18n were changed.
