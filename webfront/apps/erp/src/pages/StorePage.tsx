import { useSearchParams } from "react-router-dom";
import { ShopOrdersPage } from "./ShopOrdersPage";
import { AfterSalePage } from "./AfterSalePage";
import { CouponsPage } from "./CouponsPage";
import { WebsitePage } from "./WebsitePage";
import { CRMPage } from "./CRMPage";
import { ChannelsPage } from "./ChannelsPage";
import { SettlementPage } from "./SettlementPage";

const TABS = [
  { key: "orders", label: "商城订单" },
  { key: "after-sale", label: "售后审批" },
  { key: "coupons", label: "优惠券" },
  { key: "website", label: "网站管理" },
  { key: "crm", label: "客户管理" },
  { key: "channels", label: "渠道与分发" },
  { key: "settlement", label: "结算中心" },
];

export function StorePage() {
  const [params, setParams] = useSearchParams();
  const active = params.get("tab") ?? "orders";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setParams(t.key === "orders" ? {} : { tab: t.key })}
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

      {active === "orders" && <ShopOrdersPage />}
      {active === "after-sale" && <AfterSalePage />}
      {active === "coupons" && <CouponsPage />}
      {active === "website" && <WebsitePage />}
      {active === "crm" && <CRMPage />}
      {active === "channels" && <ChannelsPage />}
      {active === "settlement" && <SettlementPage />}
    </div>
  );
}
