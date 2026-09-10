import { WorkspaceTabs } from "../components/WorkspaceTabs";
import { MarketingAutomationPage } from "./MarketingAutomationPage";
import { CouponsPage } from "./CouponsPage";
export function MarketingPage() {
  return <WorkspaceTabs tabs={[
    { key: "campaigns", label: "活动与自动化", content: <MarketingAutomationPage /> },
    { key: "coupons", label: "店铺优惠券", content: <CouponsPage /> },
  ]} />;
}
