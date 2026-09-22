import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const component = readFileSync(new URL("./AnalyticsConsentPreferences.tsx", import.meta.url), "utf8");
const styles = readFileSync(new URL("../styles/marketplace.css", import.meta.url), "utf8");

assert.match(component, /role="dialog"/);
assert.match(component, /aria-modal="false"/);
assert.match(component, /aria-labelledby="analytics-consent-title"/);
assert.match(component, /aria-describedby="analytics-consent-purpose"/);
assert.match(component, /className=\{`analytics-consent-panel\$\{/);
assert.match(component, /key === "Escape"/);
assert.match(component, /titleRef\.current\?\.focus\(\)/);
assert.doesNotMatch(component, /fixed inset-x-3 bottom-16/);
assert.doesNotMatch(component, /defaultChecked|\bchecked\s*=/);
assert.match(styles, /\.analytics-consent-panel\s*\{/);
assert.match(styles, /\.analytics-consent-panel[^}]*position:\s*relative/);
assert.match(styles, /\.analytics-consent-panel[^}]*z-index:\s*1/);
assert.match(styles, /\.analytics-consent-panel[^}]*:focus-visible/);
assert.match(styles, /\.analytics-consent-entry\s*\{[^}]*min-width:\s*44px[^}]*min-height:\s*44px/);
assert.match(styles, /@media\s*\(max-width:\s*600px\)[\s\S]*\.shop-global-utilities\s*\{[\s\S]*display:\s*flex/);
assert.match(styles, /\.shop-global-utilities \.analytics-consent-entry\s*\{[\s\S]*position:\s*static/);
assert.match(styles, /shop-global-utilities:has\(\+ main \.marketplace-product-page\)[\s\S]*bottom:\s*calc\(0\.75rem \+ 77px \+ env\(safe-area-inset-bottom\)\)/);
assert.match(styles, /@media\s*\(max-width:\s*600px\)[\s\S]*\.shop-global-utilities \.analytics-consent-entry\s*\{[\s\S]*align-self:\s*flex-start[\s\S]*height:\s*44px/);
console.log("analytics consent UI contract: non-blocking, non-preselected, accessible panel checks passed");
