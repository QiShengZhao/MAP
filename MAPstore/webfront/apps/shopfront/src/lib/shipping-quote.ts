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

/** A checkout may submit only a settled quote for its exact cart currency. */
export function isShippingQuoteReady(isCurrent: boolean, quoteCurrency: string | undefined, cartCurrency: string) {
  return isCurrent && quoteCurrency === cartCurrency;
}
