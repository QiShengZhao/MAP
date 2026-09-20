# T05/T08 unknown storefront module compatibility report

## Scope

The editor now identifies an unregistered or retired module as unavailable, keeps it in the draft untouched, and explains that the original configuration is retained and not editable. The buyer renderer now fail-closes unknown module types with a safe accessible status section, without reading or executing their configuration; known modules continue through their existing render paths.

## Verification

- ERP unknown-module behavior test: `2/2` passed.
- Shopfront unknown-module behavior test: `1/1` passed.
- ERP and Shopfront typecheck: both passed (`tsc --noEmit`).
- Real Playwright: `5/5` passed using isolated API `8497`, ERP `5475`, Shopfront `5498`, Chrome channel `chrome`, real API calls only, no mock or `route.fulfill`. Coverage includes real page creation, draft `PUT 200`, publish `POST 200`, ERP desktop, Shopfront buyer `390`, known module rendering, real empty state, overflow, and runtime/console checks.
- Screenshots: `/private/tmp/map-t05-compat-editor-1440-1789104010414.png` and `/private/tmp/map-t05-compat-shopfront-390-1789104010478.png`.
- Unknown-module fixture coverage is deterministic unit coverage because the real publishing API rejects unregistered module types; the buyer renderer never executes unknown configuration and shows a safe status section instead.
- The first Playwright attempt failed because its dedicated script omitted the real publish step; that failure was preserved and the script was corrected and re-run successfully.
- No README, runner, shared types, i18n, or API files changed.
