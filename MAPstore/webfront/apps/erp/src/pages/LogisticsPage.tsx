import { useSearchParams } from "react-router-dom";
import { CarriersPage } from "./CarriersPage";
import { FulfillmentPage } from "./FulfillmentPage";

const TABS = [
  { key: "carriers", label: "物流承运商" },
  { key: "fulfillment", label: "打单发货" },
];

export function LogisticsPage() {
  const [params, setParams] = useSearchParams();
  const active = params.get("tab") ?? "carriers";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setParams(t.key === "carriers" ? {} : { tab: t.key })}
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

      {active === "carriers" && <CarriersPage />}
      {active === "fulfillment" && <FulfillmentPage />}
    </div>
  );
}
