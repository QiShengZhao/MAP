/* Run with: node --experimental-strip-types src/lib/order-detail.contract.mjs */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const client = fs.readFileSync(path.join(root, "api/client.ts"), "utf8");
const types = fs.readFileSync(path.join(root, "api/types.ts"), "utf8");
const page = fs.readFileSync(path.join(root, "pages/shop.tsx"), "utf8");
const app = fs.readFileSync(path.join(root, "App.tsx"), "utf8");
const preload = fs.readFileSync(path.join(root, "router/preload.ts"), "utf8");

for (const method of ["getOrder", "payOrder", "cancelOrder", "requestRefund", "cancelRefund", "confirmReceipt", "createReturn", "getReturns"]) {
  if (!client.includes(`${method}:`)) throw new Error(`shopApi missing real ${method}`);
}
for (const type of ["OrderDetail", "ShipmentDetail", "ReturnRequest"]) {
  if (!types.includes(`interface ${type}`)) throw new Error(`missing ${type} type`);
}
if (!page.includes("export function OrderDetailPage()")) throw new Error("missing member order detail page");
for (const method of ["shopApi.getOrder", "shopApi.payOrder", "shopApi.cancelOrder", "shopApi.requestRefund", "shopApi.cancelRefund", "shopApi.confirmReceipt", "shopApi.createReturn", "shopApi.getReturns"]) {
  if (!page.includes(method)) throw new Error(`order detail does not consume ${method}`);
}
const orderDetail = page.slice(page.indexOf("export function OrderDetailPage()"), page.indexOf("function OrderCard"));
for (const gate of ["pending_payment", "REFUNDABLE_ORDER_STATUSES", "partially_refunded", "RETURNABLE_ORDER_STATUSES", "detail.charges?.[key]", "data-charge-status", "data-charge-source", "data-charge-currency", 't("offers.notQuoted")']) {
  if (!orderDetail.includes(gate)) throw new Error(`missing server-state gate ${gate}`);
}
if (page.includes("dduDisclosure")) throw new Error("order detail must not render legacy dduDisclosure");
if (!page.includes("isLoggedIn") || !page.includes("guest")) throw new Error("order detail must distinguish member and guest authority");
if (!app.includes('path="/orders/:orderId"')) throw new Error("member order detail route missing");
if (!preload.includes('"orders-detail"')) throw new Error("order detail preload missing");
if (page.includes("guestOrder.*shopApi.cancel") || page.includes("guestOrder.*shopApi.request")) throw new Error("guest lookup must not expose mutation authority");
for (const marker of ["detail.shipments", "data-testid=\"order-shipment\"", "data-tracking-present=\"false\"", "shipment.events", "data-testid=\"shipment-events\"", "data-testid=\"shipment-exception\""]) {
  if (!page.includes(marker)) throw new Error(`buyer order detail missing package projection marker: ${marker}`);
}
if (page.includes("detail.status} · {shipment.status") || page.includes("detail.status === shipment.status")) throw new Error("package status must not be inferred from Order.status");
for (const marker of [
  't("order.package", { n: shipmentIndex + 1 })',
  't("order.trackingUnavailable")',
  't("order.exceptionReason")',
  't("order.eventTimeUnavailable")',
  "new Date(event.occurred_at).toLocaleString(lang)",
]) {
  if (!orderDetail.includes(marker)) throw new Error(`package detail must localize ${marker}`);
}

console.log("phase4C member order detail contract: ok");
