type PolicyModule = {
  id?: string;
  type?: string;
  config?: { title?: unknown; text?: unknown; body?: unknown };
  visibility?: { enabled?: boolean; countries?: string[] };
};

export type ShopPolicySnapshot = {
  slug?: string;
  schema_version?: number;
  variant_id?: string;
  modules?: PolicyModule[];
};

// A legacy CMS page or experiment is not an immutable merchant policy release.
export function publishedPolicySections(page: ShopPolicySnapshot, country: string) {
  if (page.slug !== "returns" || !Number.isInteger(page.schema_version)
      || (page.schema_version ?? 0) < 1 || !/^[1-9]\d*$/.test(page.variant_id ?? "")) return [];
  const destination = country.toUpperCase();
  return (Array.isArray(page.modules) ? page.modules : []).flatMap((module, index) => {
    if (!module || module.type !== "rich_text" || module.visibility?.enabled === false) return [];
    const countries = module.visibility?.countries;
    if (countries?.length && !countries.includes(destination)) return [];
    // Current ERP rich_text uses text; body is retained for older snapshots.
    // An explicitly empty text must not revive a stale legacy body.
    const source = typeof module.config?.text === "string" ? module.config.text : module.config?.body;
    const body = typeof source === "string" ? source.trim() : "";
    if (!body) return [];
    return [{ key: `${module.id || "policy"}-${index}`,
      title: typeof module.config?.title === "string" ? module.config.title : "", body }];
  });
}
