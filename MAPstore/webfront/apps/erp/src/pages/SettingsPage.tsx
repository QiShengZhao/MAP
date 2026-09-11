import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import { useToast } from "../components/ui";

function entryAssets(doc: Document) {
  return Array.from(doc.querySelectorAll('script[type="module"][src], link[rel="stylesheet"][href]'))
    .map((script) => new URL((script.getAttribute("src") || script.getAttribute("href"))!, window.location.origin + import.meta.env.BASE_URL).href)
    .sort().join("\n");
}

const sections = [
  { id: "profile", label: "个人中心", description: "账号资料与登录" },
  { id: "workspace", label: "工作空间", description: "组织归属与权限" },
  { id: "sop", label: "SOP 中心", description: "标准流程与 AI 执行助手" },
  { id: "updates", label: "版本更新", description: "检查和更新网页版本" },
];
const roleNames: Record<string, string> = { owner: "所有者", admin: "管理员", member: "成员" };

type SopTemplate = { id: string; title: string; category: string; cadence: string; goal: string; steps: Array<{ title: string; detail: string; evidence: string }>; prompt: string };
const sopTemplates: SopTemplate[] = [
  { id: "daily-health", title: "每日经营巡检", category: "日常经营", cadence: "每日开工前 · 10 分钟", goal: "先发现会影响成交、履约和资金的问题，再决定今天的优先级。", steps: [
    { title: "查看异常中心", detail: "确认待发货、退款、支付和同步失败是否有新增高优先级事项。", evidence: "记录异常编号与负责人" },
    { title: "检查库存预警", detail: "处理缺货与低于安全库存的 SKU；区分商城账面库存和已入仓库存。", evidence: "补货或调拨决定" },
    { title: "确认今日履约", detail: "核对待发货订单、地址异常和承运商可用性。", evidence: "预计发货时间" },
  ], prompt: "你是 ERP 运营主管。根据我提供的异常、库存和待发货数据，按 P0/P1/P2 排序输出：问题、影响范围、建议动作、责任角色、截止时间。不要编造数据；信息不足时明确列出需要补充的字段。" },
  { id: "listing", title: "商品上架前检查", category: "商品", cadence: "每次上架前 · 15 分钟", goal: "确保商品信息、SKU、库存和销售规则一致，避免前台出现不可购买商品。", steps: [
    { title: "核对 SPU 与 SKU", detail: "每个可售规格都有唯一 SKU、价格、图片、启用状态和可用库存。", evidence: "SKU 矩阵完整" },
    { title: "核对销售规则", detail: "检查目标国家、币种、交期、退换政策和支付方式。", evidence: "销售范围已确认" },
    { title: "前台预览", detail: "选择不同规格，确认主图、价格、库存提示和加入购物车状态同步变化。", evidence: "预览截图或验收人" },
  ], prompt: "你是跨境商品质检员。请根据 SPU、SKU 矩阵、库存、销售范围和前台预览结果，输出上架结论：可上架/阻断。若阻断，请给出精确到 SKU 的缺失字段和修复顺序。" },
  { id: "fulfillment", title: "订单履约交接", category: "履约", cadence: "每批发货前 · 8 分钟", goal: "让订单、库存、面单和承运商状态在交接时可追溯。", steps: [
    { title: "锁定订单范围", detail: "只处理状态允许发货的订单，并确认地址、电话和商品规格。", evidence: "批次号与订单数" },
    { title: "复核库存与拣货", detail: "按实际 SKU 核验可用库存，不用 SPU 总库存替代。", evidence: "缺货与替代方案" },
    { title: "生成并复核面单", detail: "确认承运商、服务等级、运费和追踪号均已返回。", evidence: "面单与追踪号" },
  ], prompt: "你是履约风控助手。根据订单批次、SKU 库存、地址校验和承运商报价，列出不能发货的订单及原因；其余订单按承运商分组，输出交接清单。不要修改订单或库存。" },
  { id: "campaign", title: "营销活动复盘", category: "增长", cadence: "活动结束后 · 20 分钟", goal: "用真实成交、折扣和退款数据判断活动效果，而不是只看访问量。", steps: [
    { title: "冻结统计区间", detail: "写清活动开始、结束、目标市场和使用的优惠规则。", evidence: "统计口径" },
    { title: "核对交易质量", detail: "查看订单、支付成功、退款、优惠成本和缺货影响。", evidence: "可信数据来源" },
    { title: "形成下一轮动作", detail: "保留有效策略，停止无效折扣，并给出可验证假设。", evidence: "下一轮实验项" },
  ], prompt: "你是电商增长分析师。基于活动时间、订单、GMV、优惠成本、退款和库存数据，输出复盘：结果、归因假设、风险、下一轮一个可验证实验。金额必须标明币种；没有数据时不做推断。" },
];

function Detail({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="grid gap-1.5 border-b border-border/60 py-4 last:border-0 sm:grid-cols-[140px_minmax(0,1fr)] sm:gap-6"><dt className="text-sm text-dim">{label}</dt><dd className="min-w-0 break-all text-sm text-text">{children}</dd></div>;
}
function SectionCard({ title, description, children }: { title: string; description: string; children: React.ReactNode }) {
  return <section className="rounded-2xl border border-border bg-panel"><div className="border-b border-border/60 px-5 py-5 sm:px-6"><h3 className="text-base font-semibold">{title}</h3><p className="mt-1 text-sm leading-6 text-dim">{description}</p></div><div className="px-5 py-2 sm:px-6">{children}</div></section>;
}

function SopCenter({ tenantId }: { tenantId: string }) {
  const toast = useToast();
  const storageKey = `map.erp.sop-checks.${tenantId}`;
  const [query, setQuery] = useState("");
  const [activeId, setActiveId] = useState(sopTemplates[0].id);
  const [checks, setChecks] = useState<Record<string, boolean>>(() => {
    try { return JSON.parse(localStorage.getItem(storageKey) || "{}"); } catch { return {}; }
  });
  useEffect(() => { localStorage.setItem(storageKey, JSON.stringify(checks)); }, [checks, storageKey]);
  const filtered = sopTemplates.filter(item => `${item.title} ${item.category} ${item.goal}`.toLowerCase().includes(query.trim().toLowerCase()));
  const active = sopTemplates.find(item => item.id === activeId) ?? filtered[0] ?? sopTemplates[0];
  const completed = active.steps.filter((_, index) => checks[`${active.id}:${index}`]).length;
  const copyPrompt = async () => {
    try { await navigator.clipboard.writeText(active.prompt); toast.ok("AI 提示词已复制，可粘贴到任意助手"); }
    catch { toast.err("无法复制，请手动选择提示词内容"); }
  };
  return <div className="space-y-5">
    <section className="rounded-2xl border border-accent/20 bg-accent/[0.04] p-5 sm:p-6">
      <p className="text-xs font-medium tracking-wider text-accent">AI 友好 SOP 中心</p>
      <h3 className="mt-2 text-xl font-semibold tracking-tight">让 AI 帮你做判断，让人保留最终决定</h3>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-dim">每个 SOP 都包含执行步骤、应保留的证据和可直接复制的提示词。提示词要求 AI 标注数据缺口，不能替你改库存、价格、订单或资金。</p>
    </section>
    <div className="grid gap-5 lg:grid-cols-[280px_minmax(0,1fr)]">
      <aside className="space-y-3"><label className="block text-xs font-medium text-dim" htmlFor="sop-search">搜索 SOP</label><input id="sop-search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="如：库存、上架、履约" className="w-full rounded-xl border border-border bg-panel px-3 py-2.5 text-sm outline-none focus:border-accent" />
        <div className="space-y-2">{filtered.map(item => <button key={item.id} type="button" onClick={() => setActiveId(item.id)} className={`w-full rounded-xl border p-3 text-left transition-colors ${active.id === item.id ? "border-accent bg-accent/10" : "border-border bg-panel hover:border-accent/50"}`}><span className="text-xs text-dim">{item.category} · {item.cadence}</span><span className="mt-1 block text-sm font-medium">{item.title}</span></button>)}{filtered.length === 0 && <p className="rounded-xl border border-dashed border-border p-4 text-sm text-dim">没有匹配的 SOP。</p>}</div>
      </aside>
      <section className="rounded-2xl border border-border bg-panel"><div className="border-b border-border/60 p-5 sm:p-6"><div className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-xs text-dim">{active.category} · {active.cadence}</p><h3 className="mt-1 text-lg font-semibold">{active.title}</h3><p className="mt-2 text-sm leading-6 text-dim">{active.goal}</p></div><span className="rounded-full bg-surface px-3 py-1 text-xs text-dim">已完成 {completed}/{active.steps.length}</span></div></div>
        <ol className="divide-y divide-border/60">{active.steps.map((step, index) => { const key = `${active.id}:${index}`; return <li key={key} className="flex gap-3 p-5 sm:px-6"><input aria-label={`完成：${step.title}`} type="checkbox" checked={!!checks[key]} onChange={(event) => setChecks({ ...checks, [key]: event.target.checked })} className="mt-1 h-4 w-4 accent-[var(--accent)]" /><div><p className="text-sm font-medium">{index + 1}. {step.title}</p><p className="mt-1 text-sm leading-6 text-dim">{step.detail}</p><p className="mt-2 text-xs text-accent">应保留：{step.evidence}</p></div></li>; })}</ol>
        <div className="border-t border-border/60 p-5 sm:p-6"><div className="flex flex-wrap items-center justify-between gap-3"><div><p className="text-sm font-medium">AI 分析提示词</p><p className="mt-1 text-xs text-dim">复制后补充真实数据，再让 AI 给出建议。</p></div><Button onClick={() => void copyPrompt()}>复制提示词</Button></div><pre className="mt-4 whitespace-pre-wrap rounded-xl bg-surface p-4 text-xs leading-6 text-dim">{active.prompt}</pre></div>
      </section>
    </div>
  </div>;
}

export function SettingsPage() {
  const { session, isPlatformAdmin, logout, switchTenant } = useCommerceAuth();
  const queryClient = useQueryClient();
  const [switching, setSwitching] = useState(false);
  const [switchError, setSwitchError] = useState("");
  const changeWorkspace = async (id: string) => {
    setSwitching(true); setSwitchError("");
    try {
      await queryClient.cancelQueries();
      await switchTenant(id);
      queryClient.clear();
      window.location.assign(`${import.meta.env.BASE_URL}stock?tab=products`);
    } catch { setSwitchError("切换工作空间失败，当前工作空间未变，请重试。"); setSwitching(false); }
  };
  const [params, setParams] = useSearchParams();
  const visibleSections = isPlatformAdmin ? sections.filter(item => item.id !== "workspace") : sections;
  const section = visibleSections.find((item) => item.id === params.get("section")) ?? visibleSections[0];
  const tenant = session?.tenants.find((item) => item.id === session.tenantId);
  const role = roleNames[session?.role ?? ""] ?? session?.role ?? "未提供";
  const email = session?.userEmail || "未提供邮箱";
  const [update, setUpdate] = useState<"idle" | "checking" | "latest" | "available" | "error">("idle");
  const [checkedAt, setCheckedAt] = useState("");
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  async function checkUpdate() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    setUpdate("checking");
    try {
      const url = new URL(import.meta.env.BASE_URL, window.location.origin);
      url.searchParams.set("check_update", Date.now().toString());
      const response = await fetch(url, { cache: "no-store", signal: controller.signal });
      if (!response.ok || !response.headers.get("content-type")?.includes("text/html")) throw new Error("unavailable");
      const latest = entryAssets(new DOMParser().parseFromString(await response.text(), "text/html"));
      const current = entryAssets(document);
      if (!latest || !current) throw new Error("missing entry");
      setUpdate(latest === current ? "latest" : "available");
      setCheckedAt(new Date().toLocaleTimeString());
    } catch {
      if (request.current === controller) setUpdate("error");
    } finally { window.clearTimeout(timeout); }
  }
  function applyUpdate() {
    // 普通 reload 可能仍使用缓存中的 HTML；唯一查询参数确保重新请求当前
    // 入口页，而哈希化资源仍按浏览器缓存策略复用。
    const next = new URL(window.location.href);
    next.searchParams.set("erp_update", Date.now().toString());
    window.location.replace(next.toString());
  }


  const build = document.querySelector<HTMLScriptElement>('script[type="module"][src]')?.src.match(/index-([^/]+)\.js/)?.[1];
  return <div className="mx-auto max-w-5xl pb-8">
    <div className="mb-7 border-b border-border pb-6"><p className="mb-2 text-xs font-medium tracking-wider text-dim">账号、应用与经营方法</p><h2 className="text-2xl font-semibold tracking-tight">设置</h2><p className="mt-2 text-sm leading-6 text-dim">管理个人资料、工作空间、标准流程与应用更新。</p></div>
    <div className="grid items-start gap-6 md:grid-cols-[184px_minmax(0,1fr)] lg:gap-10">
      <nav aria-label="设置分类" className="flex gap-1 overflow-x-auto rounded-xl bg-panel p-1 md:sticky md:top-0 md:flex-col md:bg-transparent md:p-0">
        {visibleSections.map((item) => <button type="button" key={item.id} aria-current={section.id === item.id ? "page" : undefined} onClick={() => setParams({ section: item.id })} className={`shrink-0 rounded-lg px-3.5 py-3 text-left transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent ${section.id === item.id ? "bg-accent/10 text-accent" : "text-dim hover:bg-panel hover:text-text"}`}><span className="block text-sm font-medium">{item.label}</span><span className="mt-1 hidden text-xs md:block">{item.description}</span></button>)}
      </nav>
      <div className="min-w-0 space-y-5">
        <div><h2 className="text-lg font-semibold">{section.label}</h2><p className="mt-1 text-sm text-dim">{section.description}</p></div>
        {section.id === "profile" && <>
          <section className="rounded-2xl border border-border bg-panel p-5 sm:p-6">
            <div className="flex items-center gap-4"><div aria-hidden="true" className="flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl bg-accent/10 text-xl font-semibold text-accent">{session?.userEmail?.slice(0, 1).toUpperCase() || "M"}</div><div className="min-w-0"><p className="break-all text-base font-semibold">{email}</p><div className="mt-2 flex flex-wrap gap-2"><span className="rounded-full bg-accent/10 px-2.5 py-1 text-xs font-medium text-accent">{isPlatformAdmin ? "平台管理员" : role}</span><span className="rounded-full bg-surface px-2.5 py-1 text-xs text-dim">当前登录账号</span></div></div></div>
          </section>
          <SectionCard title="基本资料" description="以下资料来自当前登录账号。"><dl><Detail label="登录邮箱">{email}</Detail><Detail label="平台身份">{isPlatformAdmin ? "平台管理账号" : session?.accountType === "self_operated" ? "平台自营账号" : "普通商户账号"}</Detail>{!isPlatformAdmin && <><Detail label="店铺角色">{role}</Detail><Detail label="所属店铺">{tenant?.name || "未提供名称"}</Detail></>}</dl></SectionCard>
          <SectionCard title="登录管理" description="在共用设备上完成工作后，请退出账号。"><div className="flex flex-wrap items-center justify-between gap-4 py-4"><div><p className="text-sm font-medium">退出当前账号</p><p className="mt-1 text-xs leading-5 text-dim">退出前请保存尚未提交的内容。</p></div><Button variant="ghost" onClick={() => void logout()}>退出登录</Button></div></SectionCard>
        </>}
        {section.id === "workspace" && <>
          {switchError && <p role="alert" className="text-sm text-err">{switchError}</p>}
          <SectionCard title="当前工作空间" description="商品、订单和库存按工作空间归属管理。"><dl><Detail label="工作空间名称">{tenant?.name || "未提供名称"}</Detail><Detail label="空间标识"><span className="font-mono text-xs">{session?.tenantId || "未选择"}</span></Detail><Detail label="我的角色">{role}</Detail></dl></SectionCard>
          <SectionCard title="已加入的工作空间" description="展示当前账号会话中可访问的组织。"><ul className="divide-y divide-border/60">{session?.tenants.length ? session.tenants.map((item) => <li key={item.id} className="flex items-center justify-between gap-4 py-4"><div className="min-w-0"><p className="break-all text-sm font-medium">{item.name || item.id}</p><p className="mt-1 text-xs text-dim">{roleNames[item.role] || item.role}</p></div>{item.id !== session.tenantId && <Button disabled={switching} onClick={() => void changeWorkspace(item.id)}>切换工作空间</Button>}{item.id === session.tenantId && <span className="shrink-0 rounded-full bg-accent/10 px-2.5 py-1 text-xs text-accent">当前空间</span>}</li>) : <li className="py-4 text-sm text-dim">当前会话没有返回组织列表。</li>}</ul></SectionCard>
        </>}
        {section.id === "sop" && <SopCenter tenantId={session?.tenantId || "anonymous"} />}
        {section.id === "updates" && <>
          <SectionCard title="应用版本" description="MAP · 电商工作台"><dl><Detail label="应用类型">ERP 网页版</Detail><Detail label="当前构建"><span className="font-mono text-xs">{build || "开发预览"}</span></Detail><Detail label="更新方式">在线检查，手动刷新生效</Detail></dl></SectionCard>
          <SectionCard title="检查更新" description="比较服务器与当前页面版本，检查过程不会打断正在进行的工作。"><div className="py-4"><div role="status" aria-live="polite" className={`rounded-xl px-4 py-4 text-sm ${update === "error" ? "bg-err/5 text-err" : "bg-surface text-text"}`}><p className="font-medium">{{ idle: "准备检查更新", checking: "正在检查更新…", latest: "当前已是最新版本", available: "发现新版本", error: "暂时无法检查更新" }[update]}</p><p className="mt-1 text-xs leading-5 text-dim">{update === "available" ? "请先保存所有未提交的内容，然后加载服务器上的新版本。" : update === "error" ? "请检查网络连接后重试。当前页面仍可继续使用。" : checkedAt ? `上次检查时间：${checkedAt}` : "检查后会在这里显示结果。"}</p></div><div className="mt-4 flex flex-wrap gap-2"><Button disabled={update === "checking"} onClick={() => void checkUpdate()}>{update === "idle" ? "检查更新" : "重新检查"}</Button>{update === "available" && <Button variant="primary" onClick={applyUpdate}>已保存，加载新版本</Button>}</div></div></SectionCard>
        </>}
      </div>
    </div>
  </div>;
}
