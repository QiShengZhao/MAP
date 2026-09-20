export const CATALOG_PAGE_SIZE = 24;
export function catalogParams(params: URLSearchParams) {
  const sorts = ["new", "rating", "price_asc", "price_desc"];
  const parsed = Number(params.get("page") || 1);
  const cents = (key: string) => {
    const raw = params.get(key);
    if (!raw) return undefined;
    const value = Number(raw);
    return Number.isSafeInteger(value) && value >= 0 && value <= 2_147_483_647 ? value : undefined;
  };
  const minPrice = cents("min_price_cents");
  const maxPrice = cents("max_price_cents");
  return {
    ...(params.get("q") ? { q: params.get("q")!.slice(0, 128) } : {}),
    ...(params.get("category") ? { category: params.get("category") } : {}),
    ...(params.get("brand") ? { brand: params.get("brand")!.trim().slice(0, 128) } : {}),
    ...(params.get("attribute_key") && params.get("attribute_value")
      ? {
          attribute_key: params.get("attribute_key")!.slice(0, 64),
          attribute_value: params.get("attribute_value")!.slice(0, 128),
        }
      : {}),
    ...(sorts.includes(params.get("sort") || "") ? { sort: params.get("sort") } : {}),
    ...( /^[A-Z]{3}$/.test(params.get("currency") || "") ? { currency: params.get("currency") } : {}),
    ...(params.get("in_stock") === "true" ? { in_stock: true } : {}),
    ...(/^[1-5]$/.test(params.get("min_rating") || "") ? { min_rating: Number(params.get("min_rating")) } : {}),
    ...(minPrice !== undefined ? { min_price_cents: minPrice } : {}),
    ...(maxPrice !== undefined && (minPrice === undefined || minPrice <= maxPrice) ? { max_price_cents: maxPrice } : {}),
    page: Number.isSafeInteger(parsed) && parsed > 0 ? parsed : 1,
    page_size: CATALOG_PAGE_SIZE,
  };
}
