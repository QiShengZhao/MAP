import { useSellerShop } from "@/api/hooks";
import { useI18n } from "@/i18n";
import type { CartGroup } from "@/lib/cart-groups";

/** Share the product page's localized shop lookup, including for pre-upgrade carts. */
export function useCartSeller(group?: Pick<CartGroup, "shop" | "items">) {
  const { lang, t } = useI18n();
  const shop = group?.shop || "platform";
  const { data } = useSellerShop(group?.shop, lang);
  const saved = group?.items.find(item => item.shopName)?.shopName;
  return (data?.store_slug === shop && data.store_name.trim()) || saved || group?.shop || t("cart.platformStore");
}
