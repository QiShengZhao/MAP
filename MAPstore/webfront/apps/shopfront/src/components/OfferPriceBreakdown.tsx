export interface OfferPriceBreakdownProps {
  /** Pass Offer.price_basis without coercion. Unknown API values fail closed. */
  priceBasis: unknown;
  /** Pass Offer.fees without converting absent amounts to zero. */
  fees: unknown;
  /** Localized item price including its original currency; never a landed total. */
  formattedItemPrice: string | null;
  labels: {
    itemPrice: string;
    shipping: string;
    tax: string;
    notQuoted: string;
    unavailable: string;
    itemPriceOnly: string;
  };
}

function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : null;
}

/** Presentation only: does not quote, convert currency, or calculate a total. */
export function OfferPriceBreakdown({ priceBasis, fees, formattedItemPrice, labels }: OfferPriceBreakdownProps) {
  const itemOnly = priceBasis === "item_price_only";
  const feeFields = record(fees);
  const feeLabel = (key: "shipping" | "tax") => {
    const fee = record(feeFields?.[key]);
    return itemOnly && fee?.status === "not_quoted" && fee.amount_cents === null
      ? labels.notQuoted : labels.unavailable;
  };
  const itemPrice = itemOnly && typeof formattedItemPrice === "string" && formattedItemPrice.trim()
    ? formattedItemPrice : labels.unavailable;

  return <div className="min-w-0 text-sm">
    <dl className="space-y-2">
      <div className="flex flex-wrap justify-between gap-x-4 gap-y-1">
        <dt className="text-ink-dim">{labels.itemPrice}</dt>
        <dd className="break-words font-semibold">{itemPrice}</dd>
      </div>
      <div className="flex flex-wrap justify-between gap-x-4 gap-y-1">
        <dt className="text-ink-dim">{labels.shipping}</dt>
        <dd className="break-words">{feeLabel("shipping")}</dd>
      </div>
      <div className="flex flex-wrap justify-between gap-x-4 gap-y-1">
        <dt className="text-ink-dim">{labels.tax}</dt>
        <dd className="break-words">{feeLabel("tax")}</dd>
      </div>
    </dl>
    <p className="mt-2 text-xs text-ink-dim">{itemOnly ? labels.itemPriceOnly : labels.unavailable}</p>
  </div>;
}
