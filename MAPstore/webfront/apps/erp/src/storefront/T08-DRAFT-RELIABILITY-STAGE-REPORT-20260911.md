# T08 storefront draft reliability stage report

## Scope

This slice keeps the existing history, autosave generation guard, revision saves, 409 conflict actions, and three controlled presets. It adds local draft recovery keyed by page, an explicit choice between keeping local edits and loading the server version after refresh, and preserves unknown module records when presets are applied. Unknown modules now show the server-provided non-editable reason and cannot be copied, toggled, or deleted.

ERP acceptance is desktop-only. The editor's mobile option remains buyer Shopfront preview, not mobile ERP acceptance.

## Verification

- `node --test MAPstore/webfront/apps/erp/src/storefront/editor-draft-reliability.test.cjs`: **2 passed, 0 failed**. This is a local state-fixture test, not a real API claim; it covers page scoping, malformed recovery rejection, revision base, and unknown config preservation.
- `npm run typecheck --workspace=@map/erp`: **exit 0** (`tsc --noEmit`).
- Real ERP Playwright: **9 checks passed** using the absolute Playwright runtime, `channel: "chrome"`, and the T15 proxy-bypass launch flags. The self-contained harness used isolated SQLite, real ASGI API `18208`, and ERP Vite `15208`, then cleaned both services and its temporary database. Coverage included real workspace GET, unknown-module PUT `422` fail-closed, unknown-config preservation/disabled delete, legal draft PUT `200`, dirty/saving status, refresh recovery choice with local value retained, stale draft PUT `409` with server winner retained, buyer mobile preview inside desktop ERP, and no unexpected runtime/console errors. Expected `404/422/409` browser console responses were recorded separately, not hidden. Final evidence: `/private/tmp/map-t08-draft-reliability-final-20260911.json` and the generated `map-t08-draft-reliability-1440-*.png` in `/private/tmp`.

## Files

- `apps/erp/src/storefront/editor-state.ts`
- `apps/erp/src/pages/StorefrontEditorPage.tsx`
- `apps/erp/src/storefront/editor-draft-reliability.test.cjs`
- `apps/erp/src/storefront/editor-draft-reliability.playwright.cjs`
- `backend/tests/t08_draft_reliability_real_harness.py` (self-contained real API/Vite launcher)

No production deploy, commit, or payment action was performed.
