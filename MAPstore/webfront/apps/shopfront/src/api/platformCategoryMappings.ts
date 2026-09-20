import { req } from "./client";

export type CategoryOption = { id: string; name: string; slug: string };
export type MerchantOption = { tenant_id: string; store_slug: string; store_name: string };
export type PlatformCategoryMapping = {
  id: string;
  platform_category_id: string;
  merchant_tenant_id: string;
  merchant_category_id: string;
};
export type MappingList = {
  mappings: PlatformCategoryMapping[];
  total: number;
  page: number;
  page_size: number;
};

function flatten(nodes: any[], parent = ""): CategoryOption[] {
  return (nodes || []).flatMap((node) => [
    { id: node.id, name: node.name, slug: node.slug },
    ...flatten(node.children, node.id),
  ]);
}

function categories(response: any): CategoryOption[] {
  return flatten(Array.isArray(response?.categories) ? response.categories : []);
}

export const platformCategoryMappingsApi = {
  getPlatformCategories: async (): Promise<CategoryOption[]> =>
    categories(await req("/v1/shop/categories")),
  getMerchantShops: async (): Promise<MerchantOption[]> =>
    (await req<any>("/v1/shop/shops", { query: { page: 1, page_size: 48 } })).shops || [],
  getMerchantCategories: async (shop: string): Promise<CategoryOption[]> =>
    categories(await req("/v1/shop/categories", { query: { shop } })),
  getMappings: (page = 1): Promise<MappingList> =>
    req("/v1/shop/marketplace/platform-category-mappings", {
      query: { page, page_size: 50 }, auth: true,
    }),
  upsertMapping: (body: Pick<PlatformCategoryMapping, "platform_category_id" | "merchant_category_id"> & { merchant_shop: string }) =>
    req<PlatformCategoryMapping>("/v1/shop/marketplace/platform-category-mappings", {
      method: "PUT", body, auth: true,
    }),
  deleteMapping: (id: string) =>
    req<{ ok: true }>(`/v1/shop/marketplace/platform-category-mappings/${encodeURIComponent(id)}`, {
      method: "DELETE", auth: true,
    }),
};
