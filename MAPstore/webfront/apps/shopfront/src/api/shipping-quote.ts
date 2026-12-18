import { useQuery } from "@tanstack/react-query";
import { shopApi } from "./client";
import {
  normalizeDestinationCountry,
  isShippingQuoteCurrent,
  resolveShippingQuote,
  shippingQuoteIdentity,
  type ShippingQuoteLine,
} from "@/lib/shipping-quote";

export type { ShippingQuoteLine } from "@/lib/shipping-quote";

/**
 * Every consumer uses the same request identity and consumes React Query's
 * AbortSignal. A changed destination or basket therefore cancels the obsolete
 * request; cached data is never treated as a current quote while revalidating.
 */
export function useShippingQuote({
  country,
  shop,
  lines,
  revision,
  currency,
  enabled = true,
}: {
  country: string;
  shop?: string;
  lines: ShippingQuoteLine[];
  revision?: string | number;
  currency?: string;
  enabled?: boolean;
}) {
  const [destination, merchant, items, quoteRevision] = shippingQuoteIdentity({ country, shop, lines, revision });
  const query = useQuery({
    queryKey: ["shipping-quote", destination, merchant, items, quoteRevision, currency],
    queryFn: ({ signal }) => resolveShippingQuote(
      signal,
      () => shopApi.getShippingQuote(destination, items, merchant || undefined, signal, currency),
    ),
    enabled: Boolean(enabled && destination && items),
    retry: false,
    staleTime: 0,
    refetchOnMount: "always",
  });
  return { ...query, isCurrent: isShippingQuoteCurrent(query.isSuccess, query.isFetching, query.data) };
}

export { normalizeDestinationCountry };
