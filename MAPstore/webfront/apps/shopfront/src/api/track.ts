/* v1 storefront telemetry boundary.
 *
 * The sender is deliberately shared with ordinary shop events so every
 * request carries the same consent, allowlisted context and idempotency shape.
 * Unknown/denied events are dropped before fetch; telemetry never blocks order
 * creation or navigation.
 */
import { sendShopfrontSignal } from "@/lib/analytics";
import type { AnalyticsConsent } from "@/state/analytics-consent";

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
  product_ids?: string[];
  order_id?: string;
  variant_id?: string;
  checkoutItems?: Array<{ product_id: string; variant_id?: string; content_source_token?: string }>;
  placement?: string;
  meta?: Record<string, unknown>;
  /** Kept out of meta/context and passed only to the versioned transport. */
  analyticsRedirectToken?: string | null;
  /** Hume-issued key; only payment_redirect may use it as its request key. */
  analyticsRedirectIdempotencyKey?: string | null;
  contentSourceToken?: string | null;
}

/** Product detail waits for consent, then records only the product currently on screen. */
export function shouldTrackCurrentProductView(consent: AnalyticsConsent, productId: string | undefined, lastTrackedProductId: string) {
  return consent === "granted" && Boolean(productId) && productId !== lastTrackedProductId;
}

export function trackFunnel(event: FunnelEvent, extra: TrackExtra = {}): void {
  sendShopfrontSignal(event, {
    product_id: extra.product_id,
    product_ids: extra.product_ids,
    variant_id: extra.variant_id,
    checkoutItems: extra.checkoutItems,
    order_id: extra.order_id,
    placement: extra.placement,
    meta: extra.meta,
    analyticsRedirectToken: extra.analyticsRedirectToken,
    analyticsRedirectIdempotencyKey: extra.analyticsRedirectIdempotencyKey,
    contentSourceToken: extra.contentSourceToken,
  });
}
