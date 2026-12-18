import { Minus, Plus, Store, Trash2 } from "lucide-react";
import { Link } from "react-router-dom";
import { useI18n } from "@/i18n";
import type { CartGroup } from "@/lib/cart-groups";
import { money } from "@/lib/format";
import { variantText } from "@/lib/variant-text";
import { useCart } from "@/state/cart";
import { useCartSeller } from "@/state/cart-seller";
import { Img } from "./ui";

export function CartGroupHeading({ group, drawer = false }: { group: CartGroup; drawer?: boolean }) {
  const { t } = useI18n();
  const seller = useCartSeller(group);
  const count = group.items.reduce((total, item) => total + item.qty, 0);
  const Title = drawer ? "h4" : "h2";
  return <Title className={`cart-seller${drawer ? " cart-drawer-group-title" : ""}`} data-currency-role="checkout-group">
    <Store size={18} aria-hidden="true" />
    <bdi>{t("cart.groupLabel", { seller, currency: group.currency })}</bdi>
    <span>{t("cart.itemCount", { count })}</span>
  </Title>;
}

export function CartLines({ group, onFollow }: { group: CartGroup; onFollow?: () => void }) {
  const { t } = useI18n();
  const { setQty, remove } = useCart();
  return <ul className="cart-lines">
    {group.items.map(item => {
      const params = new URLSearchParams();
      if (item.shop) params.set("shop", item.shop);
      if (item.variant_id) params.set("variant", item.variant_id);
      return <li key={item.id} className="cart-line">
        <Img src={item.image_url} alt={item.name} fallback="card" className="cart-line-image" />
        <div className="min-w-0">
          <Link className="cart-line-name" onClick={onFollow}
            to={{ pathname: "/product/" + encodeURIComponent(item.slug || item.productId), search: params.toString() }}>
            {item.name}
          </Link>
          {item.variant_label && <p className="text-xs text-ink-dim">{variantText(item.variant_label, t)}{item.variant_sku && ` · ${item.variant_sku}`}</p>}
          <bdi className="cart-price">{money(item.price_cents, item.currency)}</bdi>
          <div className="cart-line-controls">
            <div role="group" aria-label={t("cart.qty") + " · " + item.name}>
              <button type="button" aria-label={t("product.qtyDec")} disabled={item.qty <= 1} onClick={() => setQty(item.id, item.qty - 1)}><Minus size={16} aria-hidden="true" /></button>
              <span aria-live="polite">{item.qty}</span>
              <button type="button" aria-label={t("product.qtyInc")} disabled={item.qty >= 99} onClick={() => setQty(item.id, item.qty + 1)}><Plus size={16} aria-hidden="true" /></button>
            </div>
            <button className="cart-remove" type="button" aria-label={t("cart.removeItem", { name: item.name })} title={t("cart.remove")} onClick={() => remove(item.id)}>
              <Trash2 size={17} aria-hidden="true" />
            </button>
          </div>
        </div>
      </li>;
    })}
  </ul>;
}
