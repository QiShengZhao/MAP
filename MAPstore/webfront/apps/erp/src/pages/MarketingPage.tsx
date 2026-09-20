import { WorkspaceTabs } from "../components/WorkspaceTabs";
import { MarketingAutomationPage } from "./MarketingAutomationPage";
import { CouponsPage } from "./CouponsPage";
import { StorefrontActivitiesPanel } from "../storefront/StorefrontActivitiesPanel";
export function MarketingPage() {
  return <div className="erp-t02-touch-targets space-y-4">
    <header>
      <h1 className="text-xl font-semibold tracking-tight">营销运营</h1>
      <p className="mt-0.5 text-sm text-dim">管理店铺活动、营销自动化与优惠券。</p>
    </header>
    <WorkspaceTabs tabs={[
      { key: "storefront-activities", label: "店铺活动编排", content: <StorefrontActivitiesPanel /> },
      { key: "campaigns", label: "活动与自动化", content: <MarketingAutomationPage /> },
      { key: "coupons", label: "店铺优惠券", content: <CouponsPage /> },
    ]} />
  </div>;
}
