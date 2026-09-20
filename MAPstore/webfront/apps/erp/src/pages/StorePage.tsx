import { Navigate, useSearchParams } from "react-router-dom";
import { WorkspaceTabs } from "../components/WorkspaceTabs";
import { ShopProfilePage } from "./ShopProfilePage";
import { ChannelsPage } from "./ChannelsPage";
import { SettlementPage } from "./SettlementPage";
import { CommerceContentPage } from "./CommerceContentPage";
import { MerchantContentGovernancePage } from "./MerchantContentGovernancePage";
import { PlatformContentGovernancePage } from "./PlatformContentGovernancePage";
import { StorefrontEditorPage } from "./StorefrontEditorPage";
export function StorePage() {
  const [params] = useSearchParams();
  const legacy: Record<string, string> = { orders: "/orders", "after-sale": "/orders?tab=after-sale", coupons: "/marketing?tab=coupons", website: "/store?tab=profile" };
  const target = legacy[params.get("tab") ?? ""];
  if (target) return <Navigate to={target} replace />;
  return <WorkspaceTabs tabs={[
    { key: "profile", label: "店铺资料与入驻", content: <ShopProfilePage /> },
    { key: "channels", label: "销售渠道", content: <ChannelsPage /> },
    { key: "settlement", label: "结算中心", content: <SettlementPage /> },
    { key: "design", label: "店铺装修", content: <StorefrontEditorPage /> },
    { key: "content", label: "商城公告与页面", platformOnly: true, content: <CommerceContentPage /> },
    { key: "merchant-articles", label: "商家文章", content: <MerchantContentGovernancePage /> },
    { key: "articles", label: "平台文章审核", platformOnly: true, content: <PlatformContentGovernancePage /> },
  ]} />;
}
