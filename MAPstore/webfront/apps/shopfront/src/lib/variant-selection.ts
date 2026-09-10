import type { Product, ProductVariant } from '../api/types';

/** A requested combination must resolve to exactly one SKU. Never substitute. */
export function variantForOptions(variants: ProductVariant[], options: Record<string, string>) {
  const entries = Object.entries(options);
  const matches = variants.filter(v => Object.keys(v.options || {}).length === entries.length
    && entries.every(([key, value]) => v.options?.[key] === value));
  return matches.length === 1 ? matches[0] : undefined;
}

/** Always lead with the selected SKU image, even when it is already in the gallery. */
export function variantGallery(product: Pick<Product, 'images' | 'image_url'> | undefined, variant?: ProductVariant) {
  const gallery = product?.images?.length ? product.images.map(image => image.url) : [product?.image_url];
  return [...new Set([variant?.image_url, ...gallery].filter((url): url is string => Boolean(url)))];
}
