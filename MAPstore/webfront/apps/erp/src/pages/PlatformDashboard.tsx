import {
  ArrowUpRight, Blocks, BookOpenText, ChevronRight, ClipboardCheck, CreditCard, FileClock,
  Headset, MessageSquareText, Newspaper, PackageCheck, ReceiptText, ShieldCheck, Store,
  UserRoundCog, Wallet, type LucideIcon,
} from "lucide-react";
import { Link } from "react-router-dom";
import { PageHeader } from "../components/ui";
import { erpSearchEntries } from "../navigation";
import { useCommerceAuth } from "../commerceAuth";

interface Shortcut {
  to: string;
  label: string;
  hint: string;
  icon: LucideIcon;
  tone?: string;
}

const frequent: Shortcut[] = [
  { to: "/store?tab=shops", label: "商家与自营商城", hint: "入驻审核与经营授权", icon: Store, tone: "bg-blue-50 text-accent" },
  { to: "/stock?tab=review", label: "商品审核", hint: "核对商品与目标市场", icon: PackageCheck, tone: "bg-teal-50 text-teal-700" },
  { to: "/orders?tab=platform", label: "全平台订单", hint: "跨店铺查询 · 只读", icon: ReceiptText, tone: "bg-violet-50 text-violet-700" },
  { to: "/customers?tab=support", label: "平台客服", hint: "处理会话与工单", icon: Headset, tone: "bg-orange-50 text-orange-700" },
];

const groups: { title: string; items: Shortcut[] }[] = [
  { title: "商品与内容", items: [
    { to: "/stock?tab=categories", label: "公共分类", hint: "维护商城分类目录", icon: Blocks },
    { to: "/stock?tab=identity-links", label: "同款归并治理", hint: "核对平台主档与卖家 SKU", icon: ClipboardCheck },
    { to: "/stock?tab=review-feedback", label: "评价审核", hint: "审核买家评价并查看记录", icon: MessageSquareText },
    { to: "/store?tab=articles", label: "平台文章审核", hint: "审核商家提交的文章", icon: BookOpenText },
    { to: "/store?tab=content", label: "公共内容", hint: "维护公告、帮助与政策页面", icon: Newspaper },
  ] },
  { title: "交易与账号", items: [
    { to: "/orders?tab=platform-after-sale", label: "平台售后审核", hint: "处理跨店铺退款与退货申请", icon: FileClock },
    { to: "/store?tab=payments", label: "支付通道", hint: "管理收单渠道与配置", icon: CreditCard },
    { to: "/store?tab=payouts", label: "提现管理", hint: "审批提现与查看结算明细", icon: Wallet },
    { to: "/store?tab=users", label: "Commerce 用户", hint: "管理平台权限与账号状态", icon: UserRoundCog },
    { to: "/settings?section=workspace", label: "工作空间", hint: "查看当前账号归属与权限", icon: ShieldCheck },
  ] },
];

export function PlatformDashboard() {
  const { session } = useCommerceAuth();
  if (!session?.isPlatformAdmin) return null;
  const routes = new Set(erpSearchEntries(session.role, true).map(item => item.route));
  routes.add("/settings?section=workspace");
  const allowed = (item: Shortcut) => routes.has(item.to);
  return (
    <div className="space-y-5">
      <PageHeader title="平台管理工作台" desc="当前账号管理全平台。经营店铺请使用独立的自营或商户账号。" />
      <nav className="grid grid-cols-4 gap-3 xl:gap-4" aria-label="平台常用功能">
        {frequent.filter(allowed).map(({ to, label, hint, icon: Icon, tone }) => (
          <Link key={to} to={to} className="group rounded-xl border border-border bg-panel p-4 shadow-sm transition-colors hover:border-accent/50 xl:p-5">
            <span className="mb-3 flex items-center justify-between">
              <span className={`grid h-10 w-10 place-items-center rounded-xl ${tone}`}><Icon aria-hidden size={21} /></span>
              <ArrowUpRight aria-hidden size={18} className="text-slate-400 group-hover:text-accent" />
            </span>
            <span className="block text-[15px] font-semibold group-hover:text-accent">{label}</span>
            <span className="mt-1 block text-xs text-dim">{hint}</span>
          </Link>
        ))}
      </nav>
      <div className="grid grid-cols-2 gap-4">
        {groups.map(({ title, items }) => (
          <section key={title} className="rounded-xl border border-border bg-panel shadow-sm">
            <h2 className="border-b border-border px-5 py-4 text-[15px] font-semibold">{title}</h2>
            <ul className="divide-y divide-border/70 px-3 py-1.5">
              {items.filter(allowed).map(({ to, label, hint, icon: Icon }) => (
                <li key={to}>
                  <Link to={to} className="group flex items-center gap-3 rounded-lg px-2 py-3 hover:bg-surface xl:py-3.5">
                    <span className="grid h-9 w-9 place-items-center rounded-lg bg-surface text-dim group-hover:bg-panel group-hover:text-accent"><Icon aria-hidden size={18} /></span>
                    <span className="flex-1">
                      <span className="block text-sm font-medium group-hover:text-accent">{label}</span>
                      <span className="mt-0.5 block text-xs text-dim">{hint}</span>
                    </span>
                    <ChevronRight aria-hidden size={16} className="text-slate-400 group-hover:text-accent" />
                  </Link>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
    </div>
  );
}
