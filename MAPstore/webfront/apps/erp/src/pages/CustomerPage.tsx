import { WorkspaceTabs } from "../components/WorkspaceTabs";
import { CRMPage } from "./CRMPage";
import { SupportPage } from "./SupportPage";
import { MemberPage } from "./MemberPage";
import { NotificationsPage } from "./NotificationsPage";

export function CustomerPage() {
  return <WorkspaceTabs tabs={[
    { key: "crm", label: "客户管理", content: <CRMPage /> },
    { key: "support", label: "客服接待", content: <SupportPage /> },
    { key: "members", label: "会员与忠诚度", content: <MemberPage /> },
    { key: "notifications", label: "客户通知", content: <NotificationsPage /> },
  ]} />;
}
