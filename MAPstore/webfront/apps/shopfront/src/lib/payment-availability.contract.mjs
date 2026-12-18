/*
 * Checkout must never turn a country/language assumption into an order.
 * This small source contract keeps the fail-closed UI guard and its 22-locale
 * buyer-facing states present without introducing a second test framework.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const read = (relative) => fs.readFileSync(path.join(root, relative), "utf8");
const checkout = read("src/pages/shop.tsx");
const locales = [
  "en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl",
  "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he",
];
const paymentKeys = [
  "paymentMethodsTitle",
  "paymentMethodsHint",
  "paymentMethodsVerifiedBy",
  "paymentMethodsSelectCountry",
  "paymentMethodsChecking",
  "paymentMethodsUnavailable",
  "paymentMethodsError",
  "submitError",
  "submitting",
];

const requireText = (source, text, reason) => {
  if (!source.includes(text)) throw new Error(reason);
};

requireText(checkout, "const shop = STORE_SLUG;", "checkout must always select the default store");
requireText(checkout, "country, paymentCurrency, shop, quoteItems",
  "checkout must query the Order-owned method endpoint for the selected country/currency and cart");
requireText(checkout, "paymentMethods.isSuccess", "checkout must wait for an authoritative successful response");
requireText(checkout, "availablePaymentMethods.length > 0", "checkout must require a non-empty authoritative method list");
requireText(checkout, "typeof method.code === \"string\"", "malformed payment-method records must fail closed");
requireText(checkout, "if (!hasAvailablePaymentMethod)", "submit must fail closed before createOrder");
requireText(checkout, "data-status=\"payment-methods-unavailable\"", "empty method results need an explicit unavailable state");
requireText(checkout, "disabled={!canSubmit}", "the place-order button must reflect the payment guard");

const guardIndex = checkout.indexOf("if (!hasAvailablePaymentMethod)");
const createIndex = checkout.indexOf("shopApi.createOrder");
if (guardIndex < 0 || createIndex < 0 || guardIndex > createIndex) {
  throw new Error("payment-method guard must execute before order creation");
}

for (const locale of locales) {
  const source = read(`src/i18n/${locale}.ts`);
  for (const key of paymentKeys) {
    const marker = `checkout.${key}`;
    if (!source.includes(`\"${marker}\"`) && !source.includes(`'${marker}'`)) {
      throw new Error(`${locale} is missing the checkout payment key ${marker}`);
    }
  }
}

console.log("checkout payment availability contract: ok");
