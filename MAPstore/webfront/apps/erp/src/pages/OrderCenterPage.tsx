import { WorkspaceTabs } from "../components/WorkspaceTabs";
import { ShopOrdersPage } from "./ShopOrdersPage";
import { AfterSalePage } from "./AfterSalePage";
import { OrderOperationsPage } from "./OrderOperationsPage";
import { CommerceOrdersPage } from "./CommerceOrdersPage";
export function OrderCenterPage() {
  return <WorkspaceTabs tabs={[
    { key: "orders", label: "店铺订单", content: <ShopOrdersPage /> },
    { key: "after-sale", label: "售后审批", content: <AfterSalePage /> },
    { key: "operations", label: "拆单与补发", content: <OrderOperationsPage /> },
    { key: "platform", label: "全平台订单 · 只读", platformOnly: true, content: <CommerceOrdersPage /> },
  ]} />;
}
