import type { ProductVariant } from '../api/types';
export function offerSelection(variants: ProductVariant[], requested: string) {
  if (requested) {
    const variant = variants.find(v => v.id === requested);
    return { variant, unavailable: !variant };
  }
  return { variant: variants.find(v => v.in_stock) ?? variants[0], unavailable: false };
}
