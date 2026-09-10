/** Translate recognized display labels while keeping option/SKU identity intact. */
export function variantText(value: string | undefined, t: (key: string) => string): string {
  if (value === "Edition") return t("product.optionEdition");
  if (value === "Standard") return t("product.optionStandard");
  if (value === "Edition: Standard") return `${t("product.optionEdition")}: ${t("product.optionStandard")}`;
  return value || "";
}
