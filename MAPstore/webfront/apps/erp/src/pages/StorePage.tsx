import { Navigate, useSearchParams } from "react-router-dom";
import { WorkspaceTabs } from "../components/WorkspaceTabs";
import { ShopProfilePage } from "./ShopProfilePage";
import { ChannelsPage } from "./ChannelsPage";
import { SettlementPage } from "./SettlementPage";
import { CommerceContentPage } from "./CommerceContentPage";
import { MerchantContentGovernancePage } from "./MerchantContentGovernancePage";
import { PlatformContentGovernancePage } from "./PlatformContentGovernancePage";
import { StorefrontEditorPage } from "./StorefrontEditorPage";
import { ShopsPage } from "./ShopsPage";
import { CommerceUsersPage } from "./CommerceUsersPage";
import { PaymentChannelsPage } from "./PaymentChannelsPage";
import { PayoutsPage } from "./PayoutsPage";
import { useCommerceAuth } from "../commerceAuth";
import { canEditOwnStorefront } from "../storefront/permissions";
export function StorePage() {
  const { session } = useCommerceAuth();
  const [params] = useSearchParams();
  const legacy: Record<string, string> = { orders: "/orders", "after-sale": "/orders?tab=after-sale", coupons: "/marketing?tab=coupons", website: "/store?tab=profile" };
  const target = legacy[params.get("tab") ?? ""];
  if (target) return <Navigate to={target} replace />;
  return <WorkspaceTabs tabs={[
    { key: "shops", label: "商家与自营商城", platformOnly: true, content: <ShopsPage /> },
    { key: "users", label: "Commerce 用户", platformOnly: true, content: <CommerceUsersPage /> },
    { key: "payments", label: "支付通道", platformOnly: true, content: <PaymentChannelsPage /> },
    { key: "payouts", label: "提现管理", platformOnly: true, content: <PayoutsPage /> },
    { key: "profile", label: "店铺资料与入驻", content: <ShopProfilePage /> },
    { key: "channels", label: "销售渠道", content: <ChannelsPage /> },
    { key: "settlement", label: "结算中心", content: <SettlementPage /> },
    ...(canEditOwnStorefront(session) ? [{ key: "design", label: "店铺装修", description: "编辑店铺页面，预览买家端的桌面和移动布局", content: <StorefrontEditorPage /> }] : []),
    { key: "content", label: "商城公告与页面", platformOnly: true, content: <CommerceContentPage /> },
    { key: "merchant-articles", label: "商家文章", content: <MerchantContentGovernancePage /> },
    { key: "articles", label: "平台文章审核", platformOnly: true, content: <PlatformContentGovernancePage /> },
  ]} />;
}
