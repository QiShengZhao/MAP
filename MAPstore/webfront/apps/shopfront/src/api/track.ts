/* v1 storefront telemetry boundary.
 *
 * The sender is deliberately shared with ordinary shop events so every
 * request carries the same consent, allowlisted context and idempotency shape.
 * Unknown/denied events are dropped before fetch; telemetry never blocks order
 * creation or navigation.
 */
import { analyticsDevice, legacyAttribution, sendLegacyShopEvent } from "@/lib/analytics";

/** Backend operational funnel allowlist. Search/intent events use the separate
 * trackShopEvent entrypoint and remain blocked until a real consent authority. */
export type FunnelEvent =
  | "product_view"
  | "add_to_cart"
  | "begin_checkout"
  | "payment_redirect"
  | "payment_fail";

interface TrackExtra {
  product_id?: string;
  order_id?: string;
  variant_id?: string;
  placement?: string;
  meta?: Record<string, unknown>;
}

export function trackFunnel(event: FunnelEvent, extra: TrackExtra = {}): void {
  // Compatibility path only: until shopfront has a real consent authority,
  // these established non-query funnel events remain legacy, unkeyed signals.
  sendLegacyShopEvent(event, extra.meta || {}, {
    product_id: extra.product_id || "",
    order_id: extra.order_id || "",
    variant_id: extra.variant_id || "",
    placement: extra.placement || "",
    device: analyticsDevice(),
    path: window.location.pathname + (window.location.hash || ""),
    ...legacyAttribution(),
  });
}
