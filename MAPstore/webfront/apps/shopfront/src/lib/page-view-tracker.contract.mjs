import assert from "node:assert/strict";
import fs from "node:fs";
import { pageViewNavigationId, shouldTrackPageView } from "./page-view-tracker.ts";

const sent = new Set();
const initial = pageViewNavigationId("default", "/shop");
assert.equal(shouldTrackPageView("unknown", initial, sent), false, "unknown consent must not queue or emit the initial view");
assert.equal(shouldTrackPageView("denied", initial, sent), false, "withdrawal must block the current view");
assert.equal(shouldTrackPageView("granted", initial, sent), true, "a confirmed grant emits the current navigation once");
sent.add(initial);
assert.equal(shouldTrackPageView("granted", initial, sent), false, "consent refresh and Strict Mode replay cannot duplicate a navigation");
const next = pageViewNavigationId("next", "/product/sku-1");
assert.equal(shouldTrackPageView("granted", next, sent), true, "a new navigation may emit after consent");
assert.equal(shouldTrackPageView("denied", next, sent), false, "revocation blocks subsequent navigation");

const app = fs.readFileSync(new URL("../App.tsx", import.meta.url), "utf8");
assert.match(app, /useAnalyticsConsent\(\)/, "App must subscribe to the authority-backed consent state");
assert.match(app, /pageViewNavigationId\(location\.key, location\.pathname\)/, "App must deduplicate the current router navigation");
console.log("page view tracker: confirmed grant, current-navigation-only, dedupe, and revocation gates passed");
