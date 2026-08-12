import { Card } from "../../components/ui";
import { Link } from "react-router-dom";

const ACTIONS = [
  { to: "/collection", title: "数据采集", desc: "粘贴商品页，AI 解析为商品草稿" },
  { to: "/listing", title: "AI Listing", desc: "批量生成多语种刊登文案" },
  { to: "/website", title: "网站 AI", desc: "AI 翻译与 SEO 生成" },
  { to: "/stats", title: "智能问数", desc: "用自然语言分析经营数据" },
  { to: "/crm", title: "CRM AI", desc: "客户富集、跟进草稿、下一步动作" },
  { to: "/channels", title: "AI 铺货分发", desc: "生成待审批的渠道铺货任务" },
];

export function AgentQuickActionsTab() {
  return (
    <div className="space-y-4">
      <Card title="业务 AI 快捷入口" desc="业务页保留快捷操作，结果统一回到 Agent 工作台">
        <div className="grid gap-3 md:grid-cols-2">
          {ACTIONS.map((a) => (
            <Link key={a.to} to={a.to} className="rounded-lg border border-border p-4 hover:bg-surface">
              <b className="text-sm">{a.title}</b>
              <p className="mt-1 text-xs text-dim">{a.desc}</p>
            </Link>
          ))}
        </div>
      </Card>
    </div>
  );
}
