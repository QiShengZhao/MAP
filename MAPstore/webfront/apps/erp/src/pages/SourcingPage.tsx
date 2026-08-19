import { useSearchParams } from "react-router-dom";
import { SuppliersPage } from "./SuppliersPage";
import { PurchasePage } from "./PurchasePage";
import { CollectionPage } from "./CollectionPage";
import { MigrationPage } from "./MigrationPage";
import { ListingPage } from "./ListingPage";

const TABS = [
  { key: "suppliers", label: "供应商" },
  { key: "purchase", label: "智能采购" },
  { key: "collection", label: "数据采集" },
  { key: "migration", label: "数据搬家" },
  { key: "listing", label: "刊登上货" },
];

export function SourcingPage() {
  const [params, setParams] = useSearchParams();
  const active = params.get("tab") ?? "suppliers";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setParams(t.key === "suppliers" ? {} : { tab: t.key })}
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

      {active === "suppliers" && <SuppliersPage />}
      {active === "purchase" && <PurchasePage />}
      {active === "collection" && <CollectionPage />}
      {active === "migration" && <MigrationPage />}
      {active === "listing" && <ListingPage />}
    </div>
  );
}
