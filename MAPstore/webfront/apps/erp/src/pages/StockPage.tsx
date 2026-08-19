import { useSearchParams } from "react-router-dom";
import { ProductsPage } from "./ProductsPage";
import { InventoryPage } from "./InventoryPage";

const TABS = [
  { key: "products", label: "产品管理" },
  { key: "inventory", label: "库存管理" },
];

export function StockPage() {
  const [params, setParams] = useSearchParams();
  const active = params.get("tab") ?? "products";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setParams(t.key === "products" ? {} : { tab: t.key })}
            className={`rounded-full px-4 py-2 text-sm transition-colors ${
              active === t.key
                ? "bg-accent text-white"
                : "border border-border text-dim hover:bg-surface hover:text-text"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {active === "products" && <ProductsPage />}
      {active === "inventory" && <InventoryPage />}
    </div>
  );
}
