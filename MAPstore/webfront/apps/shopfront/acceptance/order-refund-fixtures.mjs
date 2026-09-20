import assert from "node:assert/strict";

export const PORTS = { gateway: 8817, shopfront: 5817 };
export const PASSWORD = "Str0ng!Passw0rd";

export function assertReady(line) {
  const match = line.match(/^READY (.+)$/);
  assert(match, `unexpected harness readiness line: ${line}`);
  return Object.fromEntries(match[1].split(" ").map(pair => pair.split("=", 2)));
}

export function pagePath(orderId) {
  return `/store/orders/${encodeURIComponent(orderId)}`;
}
