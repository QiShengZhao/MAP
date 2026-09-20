import fs from "node:fs";
import assert from "node:assert/strict";

const runner = fs.readFileSync(new URL("../../../../apps/shopfront/acceptance/t02-key-journeys-a11y.playwright.mjs", import.meta.url), "utf8");
const wrapper = fs.readFileSync(new URL("../../../../apps/shopfront/acceptance/t02-key-journeys-a11y.runner.mjs", import.meta.url), "utf8");
const erpLogin = runner.slice(runner.indexOf("async function erpJourney"));

assert.match(erpLogin, /\/v1\/auth\/register/);
assert.match(erpLogin, /\/v1\/auth\/login/);
assert.match(erpLogin, /\/v1\/auth\/erp-session/);
assert.match(erpLogin, /authenticated tenant is selected from returned tenants/);
assert.match(erpLogin, /account type is authorized for ERP/);
assert.doesNotMatch(erpLogin, /localStorage\.setItem/);
assert.doesNotMatch(erpLogin, /route\.fulfill/);
assert.match(wrapper, /net\.createServer/);
assert.match(wrapper, /SHOPFRONT_T06_VERTICAL_GATEWAY_PORT/);
assert.match(wrapper, /--strictPort/);
console.log("t02 ERP auth/bootstrap contract: ok");
