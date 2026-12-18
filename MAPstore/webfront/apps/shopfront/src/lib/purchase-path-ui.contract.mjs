import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const read = (relative) => fs.readFileSync(path.join(root, relative), "utf8");
const product = read("src/pages/shop.tsx");
const ui = read("src/components/ui.tsx");
const layout = read("src/components/layout.tsx");
const app = read("src/App.tsx");
const sticky = read("src/components/experience/StickyBar.tsx");
const pkg = JSON.parse(read("package.json"));

const requireText = (source, text, reason) => {
  if (!source.includes(text)) throw new Error(reason);
};
const forbidText = (source, text, reason) => {
  if (source.includes(text)) throw new Error(reason);
};

if (!pkg.dependencies?.["lucide-react"]) throw new Error("purchase path must use the shared icon package");

requireText(product, "{rating > 0 && ratingCount > 0 &&", "product ratings require a positive score and review count");
requireText(ui, "{rating > 0 && ratingCount > 0 &&", "card ratings require a positive score and review count");
forbidText(product, "DEMO_VIDEOS.product", "product pages must not publish a sample video");
forbidText(product, "product.watch", "product pages must not leave an empty video stage after sample media removal");

requireText(product, "RetryableErrorState", "product load failures need a retryable error state");
requireText(product, "reviewsQuery.isError", "review failures must be distinct from a genuine empty review list");
for (const key of ["product.askTitle", "product.askHint", "product.asking", "product.ask", "product.asked", "product.photoUrls", "market.savedFailed"]) {
  requireText(product, `t("${key}")`, `purchase path must localize ${key}`);
}
requireText(product, "new Date(p.sale_policy.dispatch_by).toLocaleDateString(lang)", "dispatch dates must use the storefront language");
requireText(product, "localizedMarkets(lang)", "checkout must localize its destination names");
requireText(product, "value={market.code}", "checkout must submit the destination code");
requireText(product, "checkout.zonesError", "checkout must expose shipping-zone failures");
requireText(product, "grid-cols-1 gap-4 sm:grid-cols-2", "checkout address fields must reflow on narrow screens");
requireText(product, "aria-pressed={selected}", "variant selection must expose its selected state");
requireText(read("src/components/cart-lines.tsx"), "cart.removeItem", "cart removal controls need item-specific accessible names");
requireText(product, "<CartLines group={group}", "cart page must render shared quantity and remove controls");
requireText(layout, "<CartLines group={group}", "cart drawer must render shared quantity and remove controls");

requireText(layout, "aria-labelledby=\"cart-drawer-title\"", "cart dialog needs an accessible name");
requireText(layout, "event.key !== \"Tab\"", "cart dialog must keep keyboard focus inside the modal");
requireText(layout, "const trigger = previousFocus.current", "cart dialog must remember its trigger");
requireText(layout, "trigger.focus()", "cart dialog must return focus to its trigger");
requireText(layout, "restoreFocus()", "cart dialog must restore focus on close");
requireText(layout, "if (fallback?.isConnected) fallback.focus()", "cart dialog needs a safe focus fallback when its trigger unmounts");
requireText(layout, "data-cart-drawer-backdrop", "cart dialog backdrop must use the shared close path");
requireText(app, "function ShopfrontStateProviders", "all Shopfront routes need one stable provider composition");
requireText(app, "<ShopfrontStateProviders>", "routes must render inside the stable provider composition");
requireText(sticky, "tabIndex={show ? 0 : -1}", "off-screen sticky CTA must not remain keyboard-focusable");

console.log("purchase path UI contract: ok");
