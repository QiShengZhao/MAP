export interface ShippingQuoteLine {
  productId: string;
  variantId?: string;
  quantity: number;
}

export function normalizeDestinationCountry(country: string) {
  const normalized = country.trim().toUpperCase();
  return /^[A-Z]{2}$/.test(normalized) ? normalized : "";
}

/**
 * Quote identity is deliberately SKU-based, not cart-line-based. Two custom
 * lines for the same SKU still need one aggregate shipping quantity, while a
 * variant, quantity, country, merchant, or catalog-price revision must force
 * a new server quote.
 */
export function shippingQuoteItems(lines: ShippingQuoteLine[]) {
  const quantities = new Map<string, number>();
  for (const line of lines) {
    const productId = line.productId.trim();
    const quantity = Number.isFinite(line.quantity) ? Math.floor(line.quantity) : 0;
    if (!productId || quantity < 1) continue;
    const variantId = line.variantId?.trim() || "";
    const sku = `${productId}${variantId ? `~${variantId}` : ""}`;
    quantities.set(sku, (quantities.get(sku) || 0) + quantity);
  }
  return [...quantities.entries()].sort(([left], [right]) => left.localeCompare(right))
    .map(([sku, quantity]) => `${sku}:${quantity}`).join(",");
}

export function shippingQuoteIdentity({
  country,
  shop,
  lines,
  revision = "",
}: {
  country: string;
  shop?: string;
  lines: ShippingQuoteLine[];
  revision?: string | number;
}) {
  return [normalizeDestinationCountry(country), shop || "", shippingQuoteItems(lines), String(revision)];
}

function abortError() {
  const error = new Error("Shipping quote request was superseded");
  error.name = "AbortError";
  return error;
}

/**
 * `fetch` normally rejects on abort. The second check also discards an
 * implementation that settles after it observed the signal, so an obsolete
 * quote cannot become the value for a newer request.
 */
export async function resolveShippingQuote<T>(signal: AbortSignal | undefined, request: () => Promise<T>) {
  if (signal?.aborted) throw abortError();
  const response = await request();
  if (signal?.aborted) throw abortError();
  return response;
}

export function isShippingQuoteCurrent(isSuccess: boolean, isFetching: boolean, data: unknown) {
  return isSuccess && !isFetching && data !== undefined;
}

/** The quote API uses 422 for a destination that the merchant cannot serve. */
export function isShippingUnavailableError(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  const value = error as { status?: unknown; message?: unknown };
  return value.status === 422 && typeof value.message === "string" && /shipping not available/i.test(value.message);
}

/** A checkout may submit only a settled quote for its exact cart currency. */
export function hasKnownShippingFee(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && Number.isInteger(value) && value >= 0;
}

/** A quote id is an opaque server digest; client-created ids are never valid. */
export function hasServerQuoteId(value: unknown): value is string {
  return typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
}

/** Reject incomplete/stale API responses; only Order validates money facts. */
export function hasServerQuoteSnapshot(value: unknown, quoteId: unknown): boolean {
  if (!hasServerQuoteId(quoteId) || !value || typeof value !== "object" || Array.isArray(value)) return false;
  const snapshot = value as Record<string, unknown>;
  return snapshot.schema_version === 1 && snapshot.quote_id === quoteId;
}

export function hasKnownTaxQuote(tax: unknown): boolean {
  if (tax === null || typeof tax !== "object" || Array.isArray(tax)) return false;
  const value = tax as Record<string, unknown>;
  if (value.status === "not_quoted" || value.source === "none") return false;
  if (value.collected === true) return hasKnownShippingFee(value.payable_cents);
  if (value.collected === false) return hasKnownShippingFee(value.due_on_delivery_cents);
  return false;
}

export function hasConfirmedCharge(value: unknown): boolean {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const charge = value as Record<string, unknown>;
  return charge.status === "confirmed"
    && typeof charge.source === "string" && charge.source.trim().length > 0
    && typeof charge.currency === "string" && charge.currency.trim().length > 0
    && hasKnownShippingFee(charge.amount_cents);
}

/** Strictly validate one durable charge fact before rendering it as money. */
export function isChargeFact(value: unknown): boolean {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const charge = value as Record<string, unknown>;
  return (charge.status === "confirmed" || charge.status === "not_quoted" || charge.status === "unknown")
    && typeof charge.source === "string" && charge.source.trim().length > 0
    && typeof charge.currency === "string" && charge.currency.trim().length > 0
    && (charge.status !== "confirmed"
      ? charge.amount_cents === null
      : hasKnownShippingFee(charge.amount_cents));
}

export function hasCompleteFeeQuote(tax: unknown, charges: unknown): boolean {
  if (!hasKnownTaxQuote(tax) || charges === null || typeof charges !== "object") return false;
  const facts = charges as Record<string, unknown>;
  return [facts.tax, facts.duty, facts.brokerage].every((fact) => isChargeFact(fact) && hasConfirmedCharge(fact));
}

export function isShippingQuoteReady(isCurrent: boolean, quoteCurrency: string | undefined, cartCurrency: string, shippingFeeCents?: unknown, tax?: unknown, charges?: unknown) {
  // Keep the historical three-argument predicate for contract consumers; all
  // buyer-facing quote renderers pass the fourth argument and therefore use
  // the stricter fee-completeness gate.
  if (arguments.length < 4) return isCurrent && quoteCurrency === cartCurrency;
  if (!isCurrent || quoteCurrency !== cartCurrency || !hasKnownShippingFee(shippingFeeCents)) return false;
  if (arguments.length < 5) return true;
  if (arguments.length < 6) return hasKnownTaxQuote(tax);
  return hasCompleteFeeQuote(tax, charges);
}
