import fs from "node:fs";
import path from "node:path";

const runtime = process.env.T02_PLAYWRIGHT_RUNTIME || process.env.MAP_PLAYWRIGHT_MODULE;
if (!runtime || !path.isAbsolute(runtime)) throw new Error("T02_PLAYWRIGHT_RUNTIME must be absolute");
const playwright = await import(runtime);
const { chromium } = playwright.default || playwright;
const shopfront = process.env.T02_SHOPFRONT_BASE;
const erp = process.env.T02_ERP_BASE;
const output = process.env.T02_EVIDENCE_DIR;
const erpEmail = process.env.T02_ERP_EMAIL || "policy-a@example.com";
const erpPassword = process.env.T02_ERP_PASSWORD || "Str0ng!Passw0rd";
if (!shopfront || !erp || !output) throw new Error("T02 bases and evidence directory are required");
fs.mkdirSync(output, { recursive: true });

const evidence = { source: "real isolated services; no route.fulfill; Playwright system Chrome", checks: [], screenshots: [], failures: [], blocked: [], responses: [], runtimeErrors: [], consoleErrors: [], expectedConsoleErrors: [] };
const check = (name, value) => { const passed = Boolean(value); evidence.checks.push({ name, passed }); return passed; };
const noOverflow = async (page, name) => check(`${name}: no horizontal overflow`, await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1));
const screenshot = async (page, name) => { const file = path.join(output, `${name}.png`); await page.screenshot({ path: file, fullPage: true, animations: "disabled" }); evidence.screenshots.push(file); };
const failureSlug = value => value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 80) || "page";
const captureFailure = async (page, name, error) => {
  let state = { url: page?.url?.() || "", title: "", headings: [] };
  if (page) state = await page.evaluate(() => ({
    url: location.href,
    title: document.title,
    headings: [...document.querySelectorAll("h1, h2")].map(node => node.textContent?.trim()).filter(Boolean),
    readyState: document.readyState,
    mainCount: document.querySelectorAll("main").length,
    mainH1Count: document.querySelectorAll("main h1").length,
    loadingMarkers: [...document.querySelectorAll('[data-loading="true"]')].map(node => ({ tag: node.tagName, text: node.textContent?.trim().slice(0, 120) }))
  })).catch(() => state);
  const file = path.join(output, `failure-${failureSlug(name)}.png`);
  if (page) await page.screenshot({ path: file, fullPage: true, animations: "disabled" }).catch(() => {});
  evidence.failures.push({ name, ...state, screenshot: page ? file : null, error: String(error?.stack || error || "unknown failure") });
};
const recordBlocked = (name, reason) => evidence.blocked.push({ name, reason });
const runCase = async (page, name, task) => {
  const start = evidence.checks.length;
  let error;
  try { await task(); } catch (caught) { error = caught; }
  const failedChecks = evidence.checks.slice(start).filter(item => !item.passed);
  if (error || failedChecks.length) await captureFailure(page, name, error || new Error(failedChecks.map(item => item.name).join("; ")));
};
const visible = locator => locator.filter({ visible: true });
const waitPage = async (page, rootSelector = "main") => {
  await page.waitForLoadState("domcontentloaded");
  await page.waitForLoadState("load", { timeout: 20_000 });
  await page.locator(rootSelector).first().waitFor({ state: "visible", timeout: 20_000 });
  await page.waitForFunction(selector => {
    const root = document.querySelector(selector);
    if (!root) return false;
    const isDisplayed = node => {
      const style = getComputedStyle(node);
      const rect = node.getBoundingClientRect();
      return style.display !== "none" && style.visibility !== "hidden" && rect.width > 0 && rect.height > 0;
    };
    // A route can contain independent async regions (for example a fallback shelf)
    // that remain aria-busy after the primary route has rendered. Only an explicit
    // visible data-loading marker blocks route readiness; the heading/state below
    // remains the required content assertion.
    const loading = [...root.querySelectorAll('[data-loading="true"]')].some(isDisplayed);
    const h1 = [...root.querySelectorAll("h1")].filter(node => isDisplayed(node) && node.textContent?.trim());
    const explicitState = [...root.querySelectorAll('[role="alert"], [role="status"], [data-state], [data-status]')].some(node => isDisplayed(node) && node.textContent?.trim());
    return document.readyState === "complete" && !loading && (h1.length === 1 || h1.length === 0 && [...root.querySelectorAll("h2")].some(isDisplayed) || explicitState);
  }, rootSelector, { timeout: 20_000 });
};
const gotoShop = async (page, route) => {
  const target = new URL(route, shopfront);
  await page.goto(target.href, { waitUntil: "domcontentloaded", timeout: 30_000 });
  await page.waitForURL(url => url.origin === target.origin && url.pathname === target.pathname && url.search === target.search, { timeout: 20_000 });
  await waitPage(page);
};
const intersects = (a, b) => Boolean(a && b && a.x < b.x + b.width && a.x + a.width > b.x && a.y < b.y + b.height && a.y + a.height > b.y);

async function assertPageSemantics(page, name) {
  check(`${name}: main landmark`, await page.locator("main").count() === 1);
  const heading = page.locator("main h1, main h2").first();
  await heading.waitFor({ state: "visible", timeout: 20_000 }).catch(() => {});
  check(`${name}: heading`, await heading.isVisible().catch(() => false));
  const formFields = visible(page.locator("main input, main select, main textarea"));
  const formFieldsNamed = await formFields.evaluateAll(nodes => nodes.every(node => {
    const id = node.id;
    return Boolean(node.getAttribute("aria-label") || node.getAttribute("aria-labelledby") || (id && document.querySelector(`label[for="${CSS.escape(id)}"]`)) || node.closest("label"));
  }));
  check(`${name}: visible form fields have accessible names`, formFieldsNamed);
  await noOverflow(page, name);
}

async function assertFocusRing(page, locator, name) {
  await locator.focus();
  check(`${name}: keyboard focus is visible`, await locator.evaluate(el => {
    const s = getComputedStyle(el);
    return el.matches(":focus-visible") && s.boxShadow !== "none" && s.outlineStyle !== "none";
  }));
}

async function assertTouchTargets(page, name) {
  const controls = visible(page.locator("main button, main input, main select, main textarea"));
  const offenders = await controls.evaluateAll(nodes => nodes.flatMap(node => {
    const target = node.matches("input[type=checkbox], input[type=radio]") ? node.closest("label") : node;
    const rect = (target || node).getBoundingClientRect();
    const label = node.getAttribute("aria-label") || node.textContent?.trim().replace(/\s+/g, " ") || "";
    const classes = typeof node.className === "string" ? node.className.split(/\s+/).filter(Boolean).slice(0, 3).join(".") : "";
    return rect.width >= 44 && rect.height >= 44 ? [] : [`${node.tagName.toLowerCase()}${node.id ? `#${node.id}` : ""}${label ? ` [${label}]` : classes ? ` [.${classes}]` : ""} ${Math.round(rect.width)}x${Math.round(rect.height)}`];
  }));
  check(`${name}: visible primary controls meet 44px touch target${offenders.length ? ` [${offenders.join(", ")}]` : ""}`, offenders.length === 0);
}

async function assertReducedMotion(page, name) {
  await page.emulateMedia({ reducedMotion: "reduce" });
  check(`${name}: reduced motion disables transitions`, await page.evaluate(() => [...document.querySelectorAll("main *")].every(el => {
    const s = getComputedStyle(el);
    return parseFloat(s.transitionDuration || "0") <= 0.001 && parseFloat(s.animationDuration || "0") <= 0.001;
  })));
}

async function assertFloatingSafe(page, name) {
  const entries = visible(page.locator(".analytics-consent-entry, .support-launch"));
  const entryRects = await entries.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect()).map(rect => ({ x: rect.x, y: rect.y, right: rect.right, bottom: rect.bottom })));
  const controls = visible(page.locator("main input, main select, main textarea, main button, main [role=alert]"));
  const targetRects = await controls.evaluateAll(nodes => nodes.filter(node => !node.closest(".shop-global-utilities")).map(node => {
    const rect = node.getBoundingClientRect();
    return { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom };
  }));
  const result = entryRects.every(rect => targetRects.every(other => !(rect.x < other.right && rect.right > other.left && rect.y < other.bottom && rect.bottom > other.top)));
  check(`${name}: global floating entries do not cover controls or errors`, result);
  check(`${name}: floating entries remain keyboard reachable`, await entries.evaluateAll(nodes => nodes.every(node => {
    const rect = node.getBoundingClientRect();
    return rect.width >= 44 && rect.height >= 44 && !node.hasAttribute("disabled");
  })));
  const postal = visible(page.locator("input[autocomplete='postal-code']")).first();
  await postal.scrollIntoViewIfNeeded().catch(() => {});
  if (await postal.count()) {
    await postal.focus();
    check(`${name}: postal field remains focusable after scroll`, await postal.evaluate(el => document.activeElement === el));
    const postalRect = await postal.boundingBox();
    const entryRects = await entries.evaluateAll(nodes => nodes.map(node => { const r = node.getBoundingClientRect(); return { x: r.x, y: r.y, width: r.width, height: r.height }; }));
    check(`${name}: floating entries avoid focused postal field`, entryRects.every(rect => !intersects(rect, postalRect)));
  }
}

async function assertCartDialog(page, name) {
  const trigger = page.locator("[aria-controls='cart-drawer']").first();
  await trigger.focus();
  await trigger.click();
  const dialog = page.getByRole("dialog", { name: /cart|购物车/i });
  await dialog.waitFor({ state: "visible" });
  check(`${name}: cart dialog has modal semantics`, await dialog.getAttribute("aria-modal") === "true");
  const focusables = dialog.locator("a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled])");
  const first = focusables.first(); const last = focusables.last();
  await first.focus(); await page.keyboard.press("Tab");
  check(`${name}: cart dialog keeps Tab focus inside`, await dialog.locator(":focus").count() === 1);
  await last.focus(); await page.keyboard.press("Tab");
  check(`${name}: cart dialog wraps forward focus`, await dialog.locator(":focus").count() === 1);
  await dialog.getByRole("button", { name: /close|关闭/i }).first().click();
  check(`${name}: cart dialog restores trigger focus`, await trigger.evaluate(el => document.activeElement === el));
}

async function shopfrontJourney(viewport) {
  const context = await browser.newContext({ viewport, locale: "en-US" });
  const page = await context.newPage(); page.setDefaultTimeout(15_000);
  await page.addInitScript(() => { localStorage.setItem("mapshop_lang", "en"); localStorage.setItem("mapshop.analytics.consent-dismissed", "1"); localStorage.removeItem("mapshop_cart"); });
  page.on("pageerror", e => evidence.runtimeErrors.push(`${viewport.width}: ${e.message}`));
  page.on("console", m => {
    if (m.type() !== "error") return;
    const location = m.location().url;
    const entry = `${viewport.width}: ${m.text()}${location ? ` (${location})` : ""}`;
    if (/\/favicon\.ico(?:\?|$)/i.test(location)) evidence.expectedConsoleErrors.push(entry);
    else evidence.consoleErrors.push(entry);
  });
  page.on("response", r => { if (r.url().includes("/v1/") && r.request().method() === "GET") evidence.responses.push({ viewport: viewport.width, status: r.status(), url: r.url() }); });

  const routes = [
    ["home", "/store/"], ["search", "/store/search?q=TEST"], ["list", "/store/shop"],
    ["pdp", null],
    ["merchant", "/store/shop/t06v-alpha"], ["orders", "/store/orders"],
    ["after-sales", "/store/orders/not-a-real-order"],
  ];
  for (const [name, route] of routes) await runCase(page, `${viewport.width}px ${name}`, async () => {
    if (name === "pdp") {
      await gotoShop(page, "/store/shop");
      const productLink = page.locator('a[href*="/product/t06v-long-product"]').first();
      await productLink.waitFor({ state: "visible" });
      const productResponse = page.waitForResponse(response => response.url().includes("/v1/shop/products/t06v-long-product") && response.request().method() === "GET", { timeout: 20_000 });
      await productLink.click();
      await page.waitForURL(url => url.pathname.includes("/product/t06v-long-product"), { timeout: 20_000 });
      await productResponse;
      await waitPage(page);
      await page.waitForFunction(() => {
        const options = [...document.querySelectorAll("main .pdp-option-button")].filter(button => {
          const style = getComputedStyle(button);
          const rect = button.getBoundingClientRect();
          return style.display !== "none" && style.visibility !== "hidden" && rect.width > 0 && rect.height > 0;
        });
        return options.length === 0 || options.every(button => {
          const rect = button.getBoundingClientRect();
          return rect.width >= 44 && rect.height >= 44;
        });
      }, { timeout: 5_000 }).catch(() => {});
    } else await gotoShop(page, route);
    await assertPageSemantics(page, `${viewport.width}px ${name}`);
    await assertTouchTargets(page, `${viewport.width}px ${name}`);
    await screenshot(page, `shop-${name}-${viewport.width}`);
  });

  await runCase(page, `${viewport.width}px home interaction`, async () => {
    await gotoShop(page, "/store/");
    await assertFocusRing(page, page.locator("form[role=search] input").first(), `${viewport.width}px home search`);
    await assertReducedMotion(page, `${viewport.width}px home`);
    await assertCartDialog(page, `${viewport.width}px cart`);
  });

  await runCase(page, `${viewport.width}px checkout interaction`, async () => {
    await gotoShop(page, "/store/shop");
    const productLink = page.locator('a[href*="/product/t06v-long-product"]').first();
    await productLink.waitFor({ state: "visible" });
    const productResponse = page.waitForResponse(response => response.url().includes("/v1/shop/products/t06v-long-product") && response.request().method() === "GET", { timeout: 20_000 });
    await productLink.click();
    await page.waitForURL(url => url.pathname.includes("/product/t06v-long-product"), { timeout: 20_000 });
    await productResponse;
    await waitPage(page);
    const variant = page.getByRole("button", { name: "Red", exact: true });
    if (await variant.count()) await variant.click();
    const add = page.getByRole("button", { name: /add to cart|加入购物车/i }).first();
    if (await add.count() && await add.isEnabled()) {
      await add.click();
      await page.getByRole("dialog", { name: /cart|购物车/i }).waitFor();
      await page.getByRole("button", { name: /close|关闭/i }).first().click();
    }
    await gotoShop(page, "/store/checkout?group=%5B%22t06v-alpha%22%2C%22USD%22%5D");
    await assertPageSemantics(page, `${viewport.width}px checkout`);
    await assertFloatingSafe(page, `${viewport.width}px checkout`);
    await screenshot(page, `shop-checkout-safe-${viewport.width}`);
    const rtl = await page.evaluate(() => { document.documentElement.setAttribute("dir", "rtl"); return document.documentElement.getAttribute("dir"); });
    await noOverflow(page, `${viewport.width}px checkout RTL`);
    check(`${viewport.width}px checkout RTL document`, rtl === "rtl");
  });
  await context.close();
}

async function erpJourney() {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, locale: "zh-CN" });
  const page = await context.newPage(); page.setDefaultTimeout(20_000);
  page.on("pageerror", e => evidence.runtimeErrors.push(`erp: ${e.message}`));
  page.on("console", m => {
    if (m.type() !== "error") return;
    const location = m.location().url;
    const entry = `erp: ${m.text()}${location ? ` (${location})` : ""}`;
    if (/\/favicon\.ico(?:\?|$)/i.test(location)) evidence.expectedConsoleErrors.push(entry);
    else evidence.consoleErrors.push(entry);
  });
  let erpAuthenticated = false;
  await runCase(page, "ERP login", async () => {
    if (process.env.T02_ERP_BOOTSTRAP === "register") {
      const bootstrap = await page.request.post(new URL("/v1/auth/register", erp).href, {
        data: { email: erpEmail, password: erpPassword, tenant_name: `T02 ERP Acceptance ${Date.now()}`, code: "" },
      });
      check("ERP login: isolated account bootstrap uses real auth API", [200, 201, 409].includes(bootstrap.status()));
      if (![200, 201, 409].includes(bootstrap.status())) throw new Error(`ERP account bootstrap returned ${bootstrap.status()}`);
    }
    const target = new URL("/login", erp);
    await page.goto(target.href, { waitUntil: "domcontentloaded", timeout: 30_000 });
    await page.waitForURL(url => url.pathname === target.pathname, { timeout: 20_000 });
    await waitPage(page, "#erp-main, main");
  await page.getByLabel("邮箱").fill(erpEmail);
  await page.getByLabel("密码").fill(erpPassword);
    const loginResponse = page.waitForResponse(response => response.url().endsWith("/v1/auth/login") && response.request().method() === "POST", { timeout: 30_000 });
    const erpSessionResponse = page.waitForResponse(response => response.url().endsWith("/v1/auth/erp-session") && response.request().method() === "POST", { timeout: 30_000 });
  await page.getByRole("button", { name: "登录", exact: true }).click();
    const loggedIn = await loginResponse;
    check("ERP login: real auth API accepted isolated credentials", loggedIn.status() === 200);
    if (loggedIn.status() !== 200) throw new Error(`ERP login returned ${loggedIn.status()}`);
    const erpSession = await erpSessionResponse;
    check("ERP login: real ERP bootstrap API accepted session", erpSession.status() === 200);
    if (erpSession.status() !== 200) throw new Error(`ERP bootstrap returned ${erpSession.status()}`);
    await page.waitForURL(url => url.origin === target.origin && !url.pathname.endsWith("/login"), { timeout: 30_000 });
    const leftLogin = !new URL(page.url()).pathname.endsWith("/login");
    check("ERP login: left login URL after authenticated redirect", leftLogin);
    if (!leftLogin) throw new Error(`ERP login remained on ${page.url()}`);
    await waitPage(page, "#erp-main, main");
    const identity = await page.evaluate(() => {
      const raw = localStorage.getItem("map.erp.session");
      if (!raw) return null;
      const session = JSON.parse(raw);
      return {
        userEmail: session.userEmail || "",
        tenantId: session.tenantId || "",
        role: session.role || "",
        accountType: session.accountType || "",
        tenantIds: Array.isArray(session.tenants) ? session.tenants.map(item => item?.id).filter(Boolean) : [],
        hasAccessToken: typeof session.accessToken === "string" && session.accessToken.length > 20,
      };
    });
    evidence.erpIdentity = identity;
    check("ERP login: authenticated session has access token", !!identity?.hasAccessToken);
    check("ERP login: authenticated identity matches submitted account", identity?.userEmail === erpEmail);
    check("ERP login: authenticated tenant is selected from returned tenants", Boolean(identity?.tenantId && identity.tenantIds.includes(identity.tenantId)));
    check("ERP login: account type is authorized for ERP", ["merchant", "self_operated", "platform_manager"].includes(identity?.accountType));
    if (!identity?.hasAccessToken || identity.userEmail !== erpEmail || !identity.tenantIds.includes(identity.tenantId) || !["merchant", "self_operated", "platform_manager"].includes(identity.accountType)) throw new Error("ERP identity/bootstrap did not establish a valid tenant session");
    erpAuthenticated = true;
  });
  const erpRoutes = [["design", "/store/design"], ["marketing", "/marketing"], ["after-sale", "/orders?tab=after-sale"]];
  if (!erpAuthenticated) {
    for (const [name] of erpRoutes) recordBlocked(`ERP ${name}`, "ERP login did not complete; route not executed");
    await context.close();
    return;
  }
  for (const [name, route] of erpRoutes) {
    await runCase(page, `ERP ${name}`, async () => {
    const target = new URL(route, erp);
    await page.goto(target.href, { waitUntil: "domcontentloaded", timeout: 30_000 });
    await page.waitForURL(url => url.pathname === target.pathname && url.search === target.search, { timeout: 20_000 });
    await waitPage(page, "#erp-main, main");
    await page.locator("#erp-main h1, #erp-main h2").first().waitFor({ state: "visible", timeout: 20_000 });
    check(`ERP ${name}: main landmark`, await page.locator("#erp-main, main").count() >= 1);
    check(`ERP ${name}: heading`, await page.locator("h1, h2").count() > 0);
    check(`ERP ${name}: visible fields have accessible names`, await visible(page.locator("input, select, textarea")).evaluateAll(nodes => nodes.every(node => Boolean(node.getAttribute("aria-label") || node.getAttribute("aria-labelledby") || (node.id && document.querySelector(`label[for="${CSS.escape(node.id)}"]`)) || node.closest("label")))));
    const buttons = await visible(page.locator("button")).evaluateAll(nodes => nodes.map(node => {
      const rect = node.getBoundingClientRect();
      const styles = getComputedStyle(node);
      return { name: node.getAttribute("aria-label") || node.textContent?.trim().replace(/\s+/g, " ") || "(unnamed)", x: Math.round(rect.x * 100) / 100, y: Math.round(rect.y * 100) / 100, width: Math.round(rect.width * 100) / 100, height: Math.round(rect.height * 100) / 100, focusedStyle: styles.outlineStyle !== "none" || styles.boxShadow !== "none" };
    }));
    evidence.erpButtonBounds ??= {};
    evidence.erpButtonBounds[name] = buttons;
    const offenders = buttons.filter(button => button.width < 44 || button.height < 44);
    check(`ERP ${name}: visible buttons meet 44px touch target${offenders.length ? ` [${offenders.map(button => `${button.name} ${button.width}x${button.height}`).join(", ")}]` : ""}`, offenders.length === 0);
    const headings = await page.locator("h1, h2").evaluateAll(nodes => nodes.map(node => node.textContent?.trim()).filter(Boolean));
    evidence.erpHeadings ??= {};
    evidence.erpHeadings[name] = headings;
    if (name === "marketing") check("ERP marketing: exactly one h1", await page.locator("#erp-main h1").count() === 1);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
    evidence.erpOverflow ??= {};
    evidence.erpOverflow[name] = overflow;
    check(`ERP ${name}: no desktop overflow`, overflow);
    await screenshot(page, `erp-${name}-1440`);
    });
  }
  await context.close();
}

const browser = await chromium.launch({ channel: "chrome", headless: true, args: ["--no-proxy-server"] });
try {
  const journeys = process.env.T02_ERP_ONLY === "1"
    ? [["ERP 1440", erpJourney]]
    : [["Shopfront 1440", () => shopfrontJourney({ width: 1440, height: 1000 })], ["Shopfront 390", () => shopfrontJourney({ width: 390, height: 844 })], ["ERP 1440", erpJourney]];
  for (const [name, journey] of journeys) {
    try { await journey(); } catch (error) { await captureFailure(null, name, error); }
  }
  check("no unexpected runtime errors", evidence.runtimeErrors.length === 0);
  check("no unexpected console errors", evidence.consoleErrors.length === 0);
  evidence.passed = evidence.checks.every(item => item.passed) && evidence.failures.length === 0;
  if (!evidence.passed) throw new Error(`T02 collected ${evidence.checks.filter(item => !item.passed).length} failed checks and ${evidence.failures.length} route failures`);
} catch (error) {
  evidence.passed = false; evidence.fatal = String(error.stack || error); console.error(evidence.fatal); process.exitCode = 1;
} finally {
  fs.writeFileSync(path.join(output, "evidence.json"), JSON.stringify(evidence, null, 2));
  await browser.close();
}
