import { useSearchParams } from "react-router-dom";
import { CRMPage } from "./CRMPage";
import { SupportPage } from "./SupportPage";

const TABS = [
  { key: "crm", label: "客户管理" },
  { key: "support", label: "客服工单" },
];

export function CustomerPage() {
  const [params, setParams] = useSearchParams();
  const active = params.get("tab") ?? "crm";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setParams(t.key === "crm" ? {} : { tab: t.key })}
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

      {active === "crm" && <CRMPage />}
      {active === "support" && <SupportPage />}
    </div>
  );
}
