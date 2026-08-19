// 网站管理：站点配置 / CMS 内容 / 多语言内容 / 渠道店铺（2026 跨境 ERP 水准）
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import {
  erpApi,
  type ChannelStore,
  type SeoAudit,
  type WebsiteI18nRow,
  type WebsitePageRow,
  type WebsiteSeoConfig,
  type WebsiteSite,
} from "../api";
import {
  Badge, Card, Field, Modal, PageHeader, Table,
  inputCls, selectCls, statusTone, useToast,
} from "../components/ui";

const LOCALES = [
  { v: "en", l: "英语" }, { v: "zh-TW", l: "繁体中文" }, { v: "ko", l: "韩语" },
  { v: "ja", l: "日语" }, { v: "vi", l: "越南语" }, { v: "ar", l: "阿拉伯语" },
];
const CURRENCIES = ["USD", "EUR", "GBP", "HKD", "JPY", "KRW", "VND", "AED"];
const PAGE_TYPES = [
  { v: "home", l: "首页" }, { v: "about", l: "关于我们" }, { v: "terms", l: "条款政策" },
  { v: "help", l: "帮助中心" }, { v: "custom", l: "自定义" },
];
const CHANNELS = [
  { v: "amazon", l: "Amazon" }, { v: "temu", l: "Temu" }, { v: "shopify", l: "Shopify" },
  { v: "tiktok", l: "TikTok Shop" }, { v: "walmart", l: "Walmart" }, { v: "ebay", l: "eBay" },
  { v: "aliexpress", l: "AliExpress" }, { v: "own_store", l: "自有商店" },
];
const REGIONS = ["US", "EU", "JP", "KR", "VN", "AE", "HK", "GB"];
const localeName = (v: string) => LOCALES.find((l) => l.v === v)?.l ?? v;
const pageTypeName = (v: string) => PAGE_TYPES.find((t) => t.v === v)?.l ?? v;
const channelName = (v: string) => CHANNELS.find((c) => c.v === v)?.l ?? v;

const TABS = [
  { k: "sites", l: "站点配置", icon: "🌐" },
  { k: "pages", l: "CMS 内容", icon: "📄" },
  { k: "i18n", l: "多语言内容", icon: "🌍" },
  { k: "seo", l: "SEO 优化", icon: "🔍" },
  { k: "stores", l: "渠道店铺", icon: "🏪" },
] as const;
type TabKey = (typeof TABS)[number]["k"];

/* ---------------- 店铺状态条（Shopify 式多商家：前台可见性） ---------------- */
function ShopStatusBar() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [showApply, setShowApply] = useState(false);
  const [applyForm, setApplyForm] = useState({ store_name: "", store_slug: "", description: "", contact_email: "", store_names: {} as Record<string, string> });
  const { data } = useQuery({
    queryKey: ["erp", "shop-profile"],
    queryFn: () => erpApi(api).erpShopProfile(),
  });
  const submitApply = useMutation({
    mutationFn: () => {
      const store_names = Object.fromEntries(
        Object.entries(applyForm.store_names).filter(([, v]) => v.trim() !== ""),
      );
      return erpApi(api).shopApply({ ...applyForm, store_names });
    },
    onSuccess: () => {
      setShowApply(false);
      qc.invalidateQueries({ queryKey: ["erp", "shop-profile"] });
      toast.ok("入驻申请已提交，等待平台审核");
    },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "提交失败"),
  });
  if (!data) return null;
  const s = data.shop;
  const statusToneOf = (st: string) =>
    st === "active" ? "accent" : st === "apply" ? "warn" : "neutral";
  const statusName = (st: string) =>
    st === "active" ? "营业中" : st === "approved" ? "待激活" : st === "apply" ? "审核中" : "已冻结";
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-border bg-panel px-4 py-3 text-sm">
      <span className="text-xs text-dim">店铺状态</span>
      {s ? (
        <>
          <Badge tone={statusToneOf(s.status)}>{statusName(s.status)}</Badge>
          <span className="font-medium">{s.store_name}</span>
          <span className="text-xs text-dim">/{s.store_slug}</span>
          <span className="text-xs text-dim">平台抽成 {(s.commission_rate_bps / 100).toFixed(2)}%</span>
          {data.frontend_visible ? (
            <a className="text-accent hover:underline" href={data.storefront_url} target="_blank" rel="noreferrer">查看前台店铺 ↗</a>
          ) : (
            <span className="text-xs text-dim">· 商品前台不可见（{data.hint}）</span>
          )}
        </>
      ) : (
        <>
          <span className="text-dim">{data.hint}</span>
          <Button variant="ghost" onClick={() => setShowApply(true)}>申请入驻</Button>
        </>
      )}
      <span className="ml-auto text-xs text-dim">商品 {data.product_active}/{data.product_total} 在售</span>

      <Modal open={showApply} onClose={() => setShowApply(false)} title="申请入驻开店">
        <div className="space-y-3">
          <Field label="店铺名称 *"><input className={inputCls} value={applyForm.store_name} onChange={(e) => setApplyForm({ ...applyForm, store_name: e.target.value })} placeholder="如 Acme Industrial Parts" /></Field>
          <Field label="店铺 slug（前台链接 /shop/xxx）"><input className={inputCls} value={applyForm.store_slug} onChange={(e) => setApplyForm({ ...applyForm, store_slug: e.target.value })} placeholder="acme-parts（留空自动生成）" /></Field>
          <Field label="店铺简介"><textarea className={inputCls} rows={2} value={applyForm.description} onChange={(e) => setApplyForm({ ...applyForm, description: e.target.value })} placeholder="主营品类、目标市场…" /></Field>
          <details className="col-span-2 rounded-lg border border-border px-3 py-2">
            <summary className="cursor-pointer text-xs text-dim">多语言店铺名（22 语，仅填需要覆盖的）</summary>
            <div className="mt-2 grid max-h-64 grid-cols-2 gap-2 overflow-y-auto">
              {["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"].map((l) => (
                <label key={l} className="block text-[11px] text-dim">{l}
                  <input className={inputCls} value={applyForm.store_names[l] ?? ""}
                    onChange={(e) => setApplyForm({ ...applyForm, store_names: { ...applyForm.store_names, [l]: e.target.value } })} />
                </label>
              ))}
            </div>
          </details>
          <Field label="联系邮箱"><input className={inputCls} value={applyForm.contact_email} onChange={(e) => setApplyForm({ ...applyForm, contact_email: e.target.value })} placeholder="seller@example.com" /></Field>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setShowApply(false)}>取消</Button>
          <Button disabled={!applyForm.store_name || submitApply.isPending} onClick={() => submitApply.mutate()}>
            {submitApply.isPending ? "提交中…" : "提交申请"}
          </Button>
        </div>
      </Modal>
    </div>
  );
}

export function WebsitePage() {
  const [tab, setTab] = useState<TabKey>("sites");
  return (
    <div className="space-y-4">
      <PageHeader
        title="网站管理"
        desc="站点配置 · CMS 内容 · 多语言 · SEO · 渠道店铺 —— 一站式买家前台运营（跨境）"
      />
      <ShopStatusBar />
      <div className="flex gap-1 rounded-lg border border-border bg-panel p-1">
        {TABS.map((t) => (
          <button key={t.k} onClick={() => setTab(t.k)}
            className={`flex-1 rounded-md px-3 py-2 text-sm transition-colors ${
              tab === t.k ? "bg-accent font-medium text-white" : "text-dim hover:bg-surface hover:text-text"}`}>
            <span className="mr-1">{t.icon}</span>{t.l}
          </button>
        ))}
      </div>
      {tab === "sites" && <SitesTab />}
      {tab === "pages" && <PagesTab />}
      {tab === "i18n" && <I18nTab />}
      {tab === "seo" && <SeoTab />}
      {tab === "stores" && <StoresTab />}
    </div>
  );
}

/* ---------------- 站点配置 ---------------- */
const emptySite = {
  code: "", name: "", domain: "", status: "draft", is_default: false,
  default_locale: "en", locales: ["en"], currencies: ["USD"], timezone: "UTC",
  seo_title: "", seo_description: "", seo_keywords: "", logo_url: "",
  favicon_url: "", footer_text: "", note: "",
};

function SitesTab() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState<WebsiteSite | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState<Record<string, unknown>>({ ...emptySite });

  const { data, isLoading, refetch } = useQuery({
    queryKey: ["erp", "website", "sites"],
    queryFn: () => erpApi(api).websiteSites(),
  });
  const sites = data?.sites ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "website", "sites"] });

  const save = useMutation({
    mutationFn: () => (editing
      ? erpApi(api).updateWebsiteSite(editing.id, form)
      : erpApi(api).createWebsiteSite(form)),
    onSuccess: () => { invalidate(); setShowForm(false); setEditing(null); toast.ok(editing ? "已更新站点" : "已创建站点"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "保存失败"),
  });
  const remove = useMutation({
    mutationFn: (id: string) => erpApi(api).deleteWebsiteSite(id),
    onSuccess: () => { invalidate(); toast.ok("已删除站点（含页面与翻译）"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "删除失败"),
  });

  const openNew = () => { setEditing(null); setForm({ ...emptySite }); setShowForm(true); };
  const openEdit = (s: WebsiteSite) => { setEditing(s); setForm({ ...s, locales: [...s.locales], currencies: [...s.currencies] }); setShowForm(true); };

  const toggleLocale = (v: string) => {
    const cur = (form.locales as string[]) || [];
    setForm({ ...form, locales: cur.includes(v) ? cur.filter((x) => x !== v) : [...cur, v] });
  };
  const toggleCurrency = (v: string) => {
    const cur = (form.currencies as string[]) || [];
    setForm({ ...form, currencies: cur.includes(v) ? cur.filter((x) => x !== v) : [...cur, v] });
  };

  return (
    <Card title="站点列表" desc={`共 ${sites.length} 个站点 · 支持多语言 / 多币种 / 多时区`}
      actions={<Button onClick={openNew}>新增站点</Button>}>
      <Table<WebsiteSite>
        rowKey={(s) => s.id}
        rows={sites}
        loading={isLoading}
        onRetry={() => refetch()}
        empty="暂无站点，点击「新增站点」创建第一个独立站"
        cols={[
          { key: "name", label: "站点", render: (s) => (
            <div className="flex items-center gap-2">
              <span className="font-medium">{s.name}</span>
              {s.is_default && <Badge tone="accent">默认</Badge>}
            </div>
          ) },
          { key: "code", label: "业务码", render: (s) => <span className="text-dim">{s.code}</span> },
          { key: "domain", label: "域名", render: (s) => s.domain ? <span className="text-accent">{s.domain}</span> : <span className="text-dim">—</span> },
          { key: "locales", label: "启用语言", render: (s) => (
            <div className="flex flex-wrap gap-1">{s.locales.map((l) => <Badge key={l} tone={l === s.default_locale ? "accent" : "neutral"}>{localeName(l)}</Badge>)}</div>
          ) },
          { key: "currencies", label: "币种", render: (s) => <span className="text-dim">{s.currencies.join(" / ")}</span> },
          { key: "status", label: "状态", render: (s) => <Badge tone={statusTone(s.status)}>{s.status === "published" ? "已发布" : s.status === "paused" ? "已暂停" : "草稿"}</Badge> },
          { key: "op", label: "操作", action: true, render: (s) => (
            <div className="flex flex-wrap gap-2">
              <Button variant="ghost" onClick={() => openEdit(s)}>编辑</Button>
              <Button variant="ghost" onClick={() => { if (confirm(`确认删除站点「${s.name}」？其页面与翻译将一并删除`)) remove.mutate(s.id); }}>删除</Button>
            </div>
          ) },
        ]}
      />

      <Modal open={showForm} onClose={() => setShowForm(false)} title={editing ? "编辑站点" : "新增站点"} width="max-w-2xl">
        <div className="grid grid-cols-2 gap-3">
          <Field label="站点名称 *"><input className={inputCls} value={(form.name as string) ?? ""} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="如 主站 / 美国站" /></Field>
          <Field label="业务码（唯一）"><input className={inputCls} value={(form.code as string) ?? ""} onChange={(e) => setForm({ ...form, code: e.target.value })} placeholder="留空自动取名称" /></Field>
          <Field label="域名"><input className={inputCls} value={(form.domain as string) ?? ""} onChange={(e) => setForm({ ...form, domain: e.target.value })} placeholder="shop.example.com" /></Field>
          <Field label="时区">
            <select className={selectCls} value={(form.timezone as string) ?? "UTC"} onChange={(e) => setForm({ ...form, timezone: e.target.value })}>
              {["UTC", "Asia/Hong_Kong", "Asia/Tokyo", "Asia/Seoul", "Asia/Ho_Chi_Minh", "Asia/Dubai", "Europe/London", "Europe/Berlin", "America/New_York", "America/Los_Angeles"].map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
          </Field>
          <Field label="默认语言">
            <select className={selectCls} value={(form.default_locale as string) ?? "en"} onChange={(e) => setForm({ ...form, default_locale: e.target.value })}>
              {LOCALES.map((l) => <option key={l.v} value={l.v}>{l.l}</option>)}
            </select>
          </Field>
          <Field label="站点状态">
            <select className={selectCls} value={(form.status as string) ?? "draft"} onChange={(e) => setForm({ ...form, status: e.target.value })}>
              <option value="draft">草稿</option><option value="published">已发布</option><option value="paused">已暂停</option>
            </select>
          </Field>
        </div>
        <div className="mt-2">
          <Field label="启用语言（跨境 6 语种矩阵）">
            <div className="flex flex-wrap gap-2">
              {LOCALES.map((l) => (
                <label key={l.v} className="flex cursor-pointer items-center gap-1.5 rounded-lg border border-border px-2.5 py-1.5 text-xs hover:bg-surface">
                  <input type="checkbox" checked={(form.locales as string[])?.includes(l.v)} onChange={() => toggleLocale(l.v)} />
                  {l.l}
                </label>
              ))}
            </div>
          </Field>
          <Field label="结算币种">
            <div className="flex flex-wrap gap-2">
              {CURRENCIES.map((c) => (
                <label key={c} className="flex cursor-pointer items-center gap-1.5 rounded-lg border border-border px-2.5 py-1.5 text-xs hover:bg-surface">
                  <input type="checkbox" checked={(form.currencies as string[])?.includes(c)} onChange={() => toggleCurrency(c)} />
                  {c}
                </label>
              ))}
            </div>
          </Field>
        </div>
        <div className="mt-2 space-y-3 border-t border-border/60 pt-3">
          <p className="text-xs font-medium text-dim">SEO 与品牌</p>
          <Field label="SEO 标题"><input className={inputCls} value={(form.seo_title as string) ?? ""} onChange={(e) => setForm({ ...form, seo_title: e.target.value })} /></Field>
          <Field label="SEO 描述"><textarea className={inputCls} rows={2} value={(form.seo_description as string) ?? ""} onChange={(e) => setForm({ ...form, seo_description: e.target.value })} /></Field>
          <Field label="SEO 关键词"><input className={inputCls} value={(form.seo_keywords as string) ?? ""} onChange={(e) => setForm({ ...form, seo_keywords: e.target.value })} /></Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Logo URL"><input className={inputCls} value={(form.logo_url as string) ?? ""} onChange={(e) => setForm({ ...form, logo_url: e.target.value })} /></Field>
            <Field label="Favicon URL"><input className={inputCls} value={(form.favicon_url as string) ?? ""} onChange={(e) => setForm({ ...form, favicon_url: e.target.value })} /></Field>
          </div>
          <Field label="页脚文案"><textarea className={inputCls} rows={2} value={(form.footer_text as string) ?? ""} onChange={(e) => setForm({ ...form, footer_text: e.target.value })} placeholder="© 2026 Company. All rights reserved." /></Field>
          <Field label="备注"><input className={inputCls} value={(form.note as string) ?? ""} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={!!form.is_default} onChange={(e) => setForm({ ...form, is_default: e.target.checked })} />
            设为默认站点（默认语言内容作为翻译源）
          </label>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setShowForm(false)}>取消</Button>
          <Button disabled={!form.name || save.isPending} onClick={() => save.mutate()}>{editing ? "保存" : "创建"}</Button>
        </div>
      </Modal>
    </Card>
  );
}

/* ---------------- CMS 页面 ---------------- */
const emptyPage = { site_id: "", slug: "", title: "", page_type: "custom", content: "", status: "draft", sort_order: 0, seo_title: "", seo_description: "" };

function PagesTab() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [siteId, setSiteId] = useState("");
  const [editing, setEditing] = useState<WebsitePageRow | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState<Record<string, unknown>>({ ...emptyPage });

  const { data: sitesData } = useQuery({ queryKey: ["erp", "website", "sites"], queryFn: () => erpApi(api).websiteSites() });
  const sites = sitesData?.sites ?? [];
  useEffect(() => { if (!siteId && sites.length) setSiteId(sites[0].id); }, [sites, siteId]);

  const { data, isLoading, refetch } = useQuery({
    queryKey: ["erp", "website", "pages", siteId],
    queryFn: () => erpApi(api).websitePages(siteId || undefined),
    enabled: !!siteId,
  });
  const pages = data?.pages ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "website", "pages"] });

  const save = useMutation({
    mutationFn: () => (editing
      ? erpApi(api).updateWebsitePage(editing.id, form)
      : erpApi(api).createWebsitePage(form)),
    onSuccess: () => { invalidate(); setShowForm(false); setEditing(null); toast.ok(editing ? "已保存页面" : "已创建页面"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "保存失败"),
  });
  const publish = useMutation({
    mutationFn: ({ id, status }: { id: string; status: "draft" | "published" }) => erpApi(api).publishWebsitePage(id, status),
    onSuccess: (_d, v) => { invalidate(); toast.ok(v.status === "published" ? "已发布" : "已下架"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "操作失败"),
  });
  const remove = useMutation({
    mutationFn: (id: string) => erpApi(api).deleteWebsitePage(id),
    onSuccess: () => { invalidate(); toast.ok("已删除页面"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "删除失败"),
  });

  const openNew = () => { setEditing(null); setForm({ ...emptyPage, site_id: siteId, status: "draft", sort_order: 0 }); setShowForm(true); };
  const openEdit = (p: WebsitePageRow) => { setEditing(p); setForm({ ...p }); setShowForm(true); };

  return (
    <Card title="CMS 页面" desc="首页 / 关于 / 条款 / 帮助中心等前台页面内容管理"
      actions={
        <div className="flex items-center gap-2">
          <select className={selectCls} value={siteId} onChange={(e) => setSiteId(e.target.value)}>
            {sites.length === 0 && <option value="">暂无站点</option>}
            {sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          <Button onClick={openNew} disabled={!siteId}>新增页面</Button>
        </div>
      }>
      {sites.length === 0 ? (
        <p className="py-10 text-center text-sm text-dim">请先在「站点配置」创建站点</p>
      ) : (
        <Table<WebsitePageRow>
          rowKey={(p) => p.id}
          rows={pages}
          loading={isLoading}
          onRetry={() => refetch()}
          empty="该站点暂无页面，点击「新增页面」创建"
          cols={[
            { key: "title", label: "标题", render: (p) => <span className="font-medium">{p.title}</span> },
            { key: "slug", label: "Slug", render: (p) => <span className="text-dim">/{p.slug}</span> },
            { key: "type", label: "类型", render: (p) => pageTypeName(p.page_type) },
            { key: "status", label: "状态", render: (p) => p.status === "published" ? <Badge tone="accent">已发布</Badge> : <Badge tone="warn">草稿</Badge> },
            { key: "published_at", label: "发布时间", render: (p) => p.published_at ? new Date(p.published_at).toLocaleDateString() : <span className="text-dim">—</span> },
            { key: "op", label: "操作", action: true, render: (p) => (
              <div className="flex flex-wrap gap-2">
                <Button variant="ghost" onClick={() => publish.mutate({ id: p.id, status: p.status === "published" ? "draft" : "published" })}>
                  {p.status === "published" ? "下架" : "发布"}
                </Button>
                <Button variant="ghost" onClick={() => openEdit(p)}>编辑</Button>
                <Button variant="ghost" onClick={() => { if (confirm(`确认删除页面「${p.title}」？`)) remove.mutate(p.id); }}>删除</Button>
              </div>
            ) },
          ]}
        />
      )}

      <Modal open={showForm} onClose={() => setShowForm(false)} title={editing ? "编辑页面" : "新增页面"} width="max-w-2xl">
        <div className="grid grid-cols-2 gap-3">
          <Field label="所属站点">
            <select className={selectCls} value={(form.site_id as string) ?? ""} onChange={(e) => setForm({ ...form, site_id: e.target.value })}>
              {sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          </Field>
          <Field label="页面类型">
            <select className={selectCls} value={(form.page_type as string) ?? "custom"} onChange={(e) => setForm({ ...form, page_type: e.target.value })}>
              {PAGE_TYPES.map((t) => <option key={t.v} value={t.v}>{t.l}</option>)}
            </select>
          </Field>
          <Field label="标题 *"><input className={inputCls} value={(form.title as string) ?? ""} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="如 关于我们" /></Field>
          <Field label="Slug（URL 路径，同站点唯一）"><input className={inputCls} value={(form.slug as string) ?? ""} onChange={(e) => setForm({ ...form, slug: e.target.value })} placeholder="about（留空取标题）" /></Field>
          <Field label="状态">
            <select className={selectCls} value={(form.status as string) ?? "draft"} onChange={(e) => setForm({ ...form, status: e.target.value })}>
              <option value="draft">草稿</option><option value="published">直接发布</option>
            </select>
          </Field>
          <Field label="排序（越小越靠前）"><input type="number" className={inputCls} value={(form.sort_order as number) ?? 0} onChange={(e) => setForm({ ...form, sort_order: Number(e.target.value) })} /></Field>
        </div>
        <Field label="内容（支持 Markdown / HTML）">
          <textarea className={inputCls} rows={8} value={(form.content as string) ?? ""} onChange={(e) => setForm({ ...form, content: e.target.value })} placeholder="页面正文内容…" />
        </Field>
        <div className="space-y-3 border-t border-border/60 pt-3">
          <p className="text-xs font-medium text-dim">SEO</p>
          <Field label="SEO 标题"><input className={inputCls} value={(form.seo_title as string) ?? ""} onChange={(e) => setForm({ ...form, seo_title: e.target.value })} /></Field>
          <Field label="SEO 描述"><textarea className={inputCls} rows={2} value={(form.seo_description as string) ?? ""} onChange={(e) => setForm({ ...form, seo_description: e.target.value })} /></Field>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setShowForm(false)}>取消</Button>
          <Button disabled={!form.title || !form.site_id || save.isPending} onClick={() => save.mutate()}>{editing ? "保存" : "创建"}</Button>
        </div>
      </Modal>
    </Card>
  );
}

/* ---------------- 多语言内容 ---------------- */
const FIELD_NAMES: Record<string, string> = {
  name: "站点名称", title: "标题", content: "正文", seo_title: "SEO 标题",
  seo_description: "SEO 描述", footer_text: "页脚文案",
};

function I18nTab() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [siteId, setSiteId] = useState("");
  const [refType, setRefType] = useState<"site" | "page">("site");
  const [refId, setRefId] = useState("");
  const [editing, setEditing] = useState<WebsiteI18nRow | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState({ value: "", translated: false, auto_translated: false });

  const { data: sitesData } = useQuery({ queryKey: ["erp", "website", "sites"], queryFn: () => erpApi(api).websiteSites() });
  const sites = sitesData?.sites ?? [];
  useEffect(() => { if (!siteId && sites.length) { setSiteId(sites[0].id); setRefId(sites[0].id); } }, [sites, siteId]);
  useEffect(() => { if (refType === "site") setRefId(siteId); }, [refType, siteId]);

  const { data: pagesData } = useQuery({
    queryKey: ["erp", "website", "pages", siteId],
    queryFn: () => erpApi(api).websitePages(siteId || undefined),
    enabled: !!siteId,
  });
  const pages = pagesData?.pages ?? [];
  const effectiveRefId = refType === "page" ? refId : siteId;
  const site = sites.find((s) => s.id === siteId);

  const { data, isLoading, refetch } = useQuery({
    queryKey: ["erp", "website", "i18n", siteId, refType, effectiveRefId],
    queryFn: () => erpApi(api).websiteI18n({ site_id: siteId, ref_type: refType, ref_id: effectiveRefId }),
    enabled: !!siteId && !!effectiveRefId,
  });
  const items = data?.items ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "website", "i18n"] });

  const generate = useMutation({
    mutationFn: () => erpApi(api).generateWebsiteI18n({
      site_id: siteId, ref_type: refType, ref_id: effectiveRefId,
      locales: (site?.locales ?? []).filter((l) => l !== site?.default_locale),
    }),
    onSuccess: (d) => {
      invalidate();
      const msg = `生成 ${d.generated} 条` + (d.failed ? `，失败 ${d.failed} 条` : "") + (d.skipped ? `，跳过 ${d.skipped} 条` : "");
      toast.ok(d.ai_enabled ? `AI 翻译完成：${msg}` : `AI 未启用（网关未配置），跳过 ${d.skipped} 条`);
    },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "AI 翻译失败"),
  });
  const saveItem = useMutation({
    mutationFn: () => erpApi(api).updateWebsiteI18n(editing!.id, form),
    onSuccess: () => { invalidate(); setShowForm(false); toast.ok("已保存翻译"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "保存失败"),
  });

  const openEdit = (r: WebsiteI18nRow) => { setEditing(r); setForm({ value: r.value, translated: r.translated, auto_translated: r.auto_translated }); setShowForm(true); };

  return (
    <Card title="多语言内容" desc={`跨境语言矩阵：${LOCALES.map((l) => l.l).join(" / ")}，默认语言为翻译源`}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <select className={selectCls} value={siteId} onChange={(e) => setSiteId(e.target.value)}>
            {sites.length === 0 && <option value="">暂无站点</option>}
            {sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          <select className={selectCls} value={refType} onChange={(e) => setRefType(e.target.value as "site" | "page")}>
            <option value="site">站点字段</option>
            <option value="page">页面内容</option>
          </select>
          {refType === "page" && (
            <select className={selectCls} value={refId} onChange={(e) => setRefId(e.target.value)}>
              {pages.map((p) => <option key={p.id} value={p.id}>{p.title}</option>)}
            </select>
          )}
          <Button disabled={!siteId || !effectiveRefId || generate.isPending} onClick={() => generate.mutate()}>
            {generate.isPending ? "翻译中…" : "AI 生成翻译"}
          </Button>
        </div>
      }>
      {sites.length === 0 ? (
        <p className="py-10 text-center text-sm text-dim">请先在「站点配置」创建站点</p>
      ) : (
        <Table<WebsiteI18nRow>
          rowKey={(r) => r.id}
          rows={items}
          loading={isLoading}
          onRetry={() => refetch()}
          empty="暂无翻译条目，点击「AI 生成翻译」批量翻译默认语言内容"
          cols={[
            { key: "locale", label: "语言", render: (r) => <Badge tone={r.locale === site?.default_locale ? "accent" : "neutral"}>{localeName(r.locale)}</Badge> },
            { key: "field", label: "字段", render: (r) => FIELD_NAMES[r.field] ?? r.field },
            { key: "value", label: "译文", render: (r) => <span className="line-clamp-1 max-w-[420px] text-dim">{r.value || "（空）"}</span> },
            { key: "translated", label: "状态", render: (r) => r.translated
              ? (r.auto_translated ? <Badge tone="accent">AI 译</Badge> : <Badge tone="neutral">已译</Badge>)
              : <Badge tone="warn">待翻译</Badge> },
            { key: "updated_at", label: "更新时间", render: (r) => new Date(r.updated_at).toLocaleString() },
            { key: "op", label: "操作", action: true, render: (r) => <Button variant="ghost" onClick={() => openEdit(r)}>编辑</Button> },
          ]}
        />
      )}

      <Modal open={showForm} onClose={() => setShowForm(false)} title={`编辑翻译 · ${localeName(editing?.locale ?? "")} / ${FIELD_NAMES[editing?.field ?? ""] ?? editing?.field}`}>
        {editing && (
          <div className="space-y-3">
            <Field label="译文内容">
              <textarea className={inputCls} rows={6} value={form.value} onChange={(e) => setForm({ ...form, value: e.target.value })} />
            </Field>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={form.translated} onChange={(e) => setForm({ ...form, translated: e.target.checked })} />
              标记为已翻译
            </label>
            {form.auto_translated && <p className="text-xs text-dim">该条由 AI 自动生成，人工修改后请保留「已翻译」状态</p>}
            <div className="flex justify-end gap-2 pt-2">
              <Button variant="ghost" onClick={() => setShowForm(false)}>取消</Button>
              <Button disabled={saveItem.isPending} onClick={() => saveItem.mutate()}>保存</Button>
            </div>
          </div>
        )}
      </Modal>
    </Card>
  );
}

/* ---------------- 渠道店铺 ---------------- */
const emptyStore = {
  channel: "amazon", store_code: "", store_name: "", region: "US",
  currency: "USD", status: "active", auth_status: "not_authorized",
  external_shop_id: "", website_site_id: "", note: "",
};

function StoresTab() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState<ChannelStore | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState<Record<string, unknown>>({ ...emptyStore });

  const { data: sitesData } = useQuery({ queryKey: ["erp", "website", "sites"], queryFn: () => erpApi(api).websiteSites() });
  const sites = sitesData?.sites ?? [];

  const { data, isLoading, refetch } = useQuery({
    queryKey: ["erp", "website", "stores"],
    queryFn: () => erpApi(api).websiteStores(),
  });
  const stores = data?.stores ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "website", "stores"] });

  const save = useMutation({
    mutationFn: () => (editing
      ? erpApi(api).updateWebsiteStore(editing.id, form)
      : erpApi(api).createWebsiteStore(form)),
    onSuccess: () => { invalidate(); setShowForm(false); setEditing(null); toast.ok(editing ? "已更新店铺" : "已新增店铺"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "保存失败"),
  });
  const remove = useMutation({
    mutationFn: (id: string) => erpApi(api).deleteWebsiteStore(id),
    onSuccess: () => { invalidate(); toast.ok("已删除店铺"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "删除失败"),
  });
  const sync = useMutation({
    mutationFn: (id: string) => erpApi(api).syncWebsiteStore(id),
    onSuccess: () => { invalidate(); toast.ok("已触发同步"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "同步失败"),
  });

  const openNew = () => { setEditing(null); setForm({ ...emptyStore }); setShowForm(true); };
  const openEdit = (s: ChannelStore) => { setEditing(s); setForm({ ...s }); setShowForm(true); };
  const storeTone = (s: ChannelStore) => s.status === "active" ? "accent" : s.status === "paused" ? "warn" : "err";
  const authTone = (s: ChannelStore) => s.auth_status === "authorized" ? "accent" : s.auth_status === "expired" ? "err" : "warn";

  return (
    <Card title="渠道店铺" desc="Amazon / Temu / Shopify 等跨境渠道 × 站点矩阵，统一授权与同步管理"
      actions={<Button onClick={openNew}>新增店铺</Button>}>
      <Table<ChannelStore>
        rowKey={(s) => s.id}
        rows={stores}
        loading={isLoading}
        onRetry={() => refetch()}
        empty="暂无渠道店铺，点击「新增店铺」接入第一个跨境渠道"
        cols={[
          { key: "channel", label: "渠道", render: (s) => <span className="font-medium">{channelName(s.channel)}</span> },
          { key: "store_name", label: "店铺", render: (s) => (
            <div>
              <div className="font-medium">{s.store_name}</div>
              <div className="text-xs text-dim">{s.store_code}</div>
            </div>
          ) },
          { key: "region", label: "站点/区域", render: (s) => s.region || <span className="text-dim">—</span> },
          { key: "currency", label: "币种", render: (s) => <span className="text-dim">{s.currency}</span> },
          { key: "auth", label: "授权", render: (s) => <Badge tone={authTone(s)}>{s.auth_status === "authorized" ? "已授权" : s.auth_status === "expired" ? "已过期" : "未授权"}</Badge> },
          { key: "status", label: "状态", render: (s) => <Badge tone={storeTone(s)}>{s.status === "active" ? "营业中" : s.status === "paused" ? "已暂停" : "已冻结"}</Badge> },
          { key: "last_sync_at", label: "最近同步", render: (s) => s.last_sync_at ? new Date(s.last_sync_at).toLocaleString() : <span className="text-dim">从未</span> },
          { key: "op", label: "操作", action: true, render: (s) => (
            <div className="flex flex-wrap gap-2">
              <Button variant="ghost" disabled={s.auth_status !== "authorized" || sync.isPending}
                title={s.auth_status !== "authorized" ? "未授权无法同步" : undefined}
                onClick={() => sync.mutate(s.id)}>同步</Button>
              <Button variant="ghost" onClick={() => openEdit(s)}>编辑</Button>
              <Button variant="ghost" onClick={() => { if (confirm(`确认删除店铺「${s.store_name}」？`)) remove.mutate(s.id); }}>删除</Button>
            </div>
          ) },
        ]}
      />

      <Modal open={showForm} onClose={() => setShowForm(false)} title={editing ? "编辑店铺" : "新增渠道店铺"} width="max-w-xl">
        <div className="grid grid-cols-2 gap-3">
          <Field label="渠道">
            <select className={selectCls} value={(form.channel as string) ?? "amazon"} onChange={(e) => setForm({ ...form, channel: e.target.value })}>
              {CHANNELS.map((c) => <option key={c.v} value={c.v}>{c.l}</option>)}
            </select>
          </Field>
          <Field label="站点/区域">
            <select className={selectCls} value={(form.region as string) ?? "US"} onChange={(e) => setForm({ ...form, region: e.target.value })}>
              {REGIONS.map((r) => <option key={r} value={r}>{r}</option>)}
            </select>
          </Field>
          <Field label="店铺名称 *"><input className={inputCls} value={(form.store_name as string) ?? ""} onChange={(e) => setForm({ ...form, store_name: e.target.value })} placeholder="如 Amazon US 01" /></Field>
          <Field label="店铺编码（渠道内唯一）*"><input className={inputCls} value={(form.store_code as string) ?? ""} onChange={(e) => setForm({ ...form, store_code: e.target.value })} placeholder="US-01" /></Field>
          <Field label="结算币种">
            <select className={selectCls} value={(form.currency as string) ?? "USD"} onChange={(e) => setForm({ ...form, currency: e.target.value })}>
              {CURRENCIES.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          </Field>
          <Field label="外部店铺 ID"><input className={inputCls} value={(form.external_shop_id as string) ?? ""} onChange={(e) => setForm({ ...form, external_shop_id: e.target.value })} /></Field>
          <Field label="授权状态">
            <select className={selectCls} value={(form.auth_status as string) ?? "not_authorized"} onChange={(e) => setForm({ ...form, auth_status: e.target.value })}>
              <option value="not_authorized">未授权</option><option value="authorized">已授权</option><option value="expired">已过期</option>
            </select>
          </Field>
          <Field label="店铺状态">
            <select className={selectCls} value={(form.status as string) ?? "active"} onChange={(e) => setForm({ ...form, status: e.target.value })}>
              <option value="active">营业中</option><option value="paused">已暂停</option><option value="suspended">已冻结</option>
            </select>
          </Field>
          <Field label="关联自有站点" className="col-span-2">
            <select className={selectCls} value={(form.website_site_id as string) ?? ""} onChange={(e) => setForm({ ...form, website_site_id: e.target.value })}>
              <option value="">不关联</option>
              {sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          </Field>
          <Field label="备注" className="col-span-2"><input className={inputCls} value={(form.note as string) ?? ""} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setShowForm(false)}>取消</Button>
          <Button disabled={!form.store_name || !form.store_code || save.isPending} onClick={() => save.mutate()}>{editing ? "保存" : "创建"}</Button>
        </div>
      </Modal>
    </Card>
  );
}

/* ---------------- SEO 优化 ---------------- */
const SEO_SCHEMA_TYPES = ["Organization", "Product", "FAQPage",
                          "BreadcrumbList", "ItemList", "Article"];

function SeoTab() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [siteId, setSiteId] = useState("");
  // SEO 配置表单
  const [cfg, setCfg] = useState<WebsiteSeoConfig>({
    primary_keywords: [], meta_robots: "index,follow", schema_types: [],
    robots_rules: [], brand_name: "", social_links: [],
  });
  const [kwInput, setKwInput] = useState("");
  const [rulesText, setRulesText] = useState("[]");
  const [socialText, setSocialText] = useState("");

  const { data: sitesData } = useQuery({
    queryKey: ["erp", "website", "sites"],
    queryFn: () => erpApi(api).websiteSites(),
  });
  const sites = sitesData?.sites ?? [];
  useEffect(() => { if (!siteId && sites.length) setSiteId(sites[0].id); }, [sites, siteId]);

  const { data: seoData } = useQuery({
    queryKey: ["erp", "website", "seo", siteId],
    queryFn: () => erpApi(api).websiteSeo(siteId),
    enabled: !!siteId,
  });
  const { data: auditData, isLoading: auditLoading } = useQuery({
    queryKey: ["erp", "website", "seo-audit", siteId],
    queryFn: () => erpApi(api).websiteSeoAudit(siteId),
    enabled: !!siteId,
  });
  const { data: smapData } = useQuery({
    queryKey: ["erp", "website", "seo-sitemap", siteId],
    queryFn: () => erpApi(api).websiteSeoSitemap(siteId),
    enabled: !!siteId,
  });
  const { data: robotsData } = useQuery({
    queryKey: ["erp", "website", "seo-robots", siteId],
    queryFn: () => erpApi(api).websiteSeoRobots(siteId),
    enabled: !!siteId,
  });

  const audit: SeoAudit | undefined = auditData?.audit;
  const pending = audit?.pending_pages ?? [];
  const config = seoData?.config;

  useEffect(() => {
    if (config) {
      setCfg({ ...config });
      setRulesText(JSON.stringify(config.robots_rules ?? [], null, 2));
      setSocialText((config.social_links ?? []).join("\n"));
    }
  }, [config]);

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["erp", "website", "seo", siteId] });
    qc.invalidateQueries({ queryKey: ["erp", "website", "seo-audit", siteId] });
    qc.invalidateQueries({ queryKey: ["erp", "website", "seo-sitemap", siteId] });
    qc.invalidateQueries({ queryKey: ["erp", "website", "seo-robots", siteId] });
  };

  const save = useMutation({
    mutationFn: () => {
      let rules: unknown;
      try { rules = JSON.parse(rulesText || "[]"); }
      catch { return Promise.reject(new Error("robots 规则 JSON 格式错误")); }
      if (!Array.isArray(rules)) return Promise.reject(new Error("robots 规则必须是数组"));
      return erpApi(api).updateWebsiteSeo(siteId, {
        primary_keywords: cfg.primary_keywords, meta_robots: cfg.meta_robots,
        schema_types: cfg.schema_types, robots_rules: rules,
        brand_name: cfg.brand_name,
        social_links: socialText.split("\n").map((s) => s.trim()).filter(Boolean),
      });
    },
    onSuccess: () => { invalidate(); toast.ok("SEO 配置已保存"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "保存失败"),
  });

  const generate = useMutation({
    mutationFn: () => erpApi(api).generateWebsiteSeo(siteId, { pages_limit: 50 }),
    onSuccess: (d) => {
      invalidate();
      let msg = "AI 生成完成：生成 " + d.generated + " 条";
      if (d.skipped) msg += "，跳过 " + d.skipped + " 条";
      if (d.failed) msg += "，失败 " + d.failed + " 条";
      toast.ok(d.ai_enabled ? msg : "AI 未启用（网关未配置），未写入任何内容");
    },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "AI 生成失败"),
  });

  const addKeyword = () => {
    const k = kwInput.trim();
    if (k && !cfg.primary_keywords.includes(k)) {
      setCfg({ ...cfg, primary_keywords: [...cfg.primary_keywords, k] });
    }
    setKwInput("");
  };
  const toggleSchema = (t: string) => setCfg({
    ...cfg,
    schema_types: cfg.schema_types.includes(t)
      ? cfg.schema_types.filter((x) => x !== t) : [...cfg.schema_types, t],
  });

  return (
    <div className="space-y-4">
      <Card title="SEO 健康度" desc="站点字段 / 页面完成率 / 翻译覆盖率 / 结构化数据 / 关键词 五维审计"
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <select className={selectCls} value={siteId} onChange={(e) => setSiteId(e.target.value)}>
              {sites.length === 0 && <option value="">暂无站点</option>}
              {sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
            <Button disabled={!siteId || generate.isPending} onClick={() => generate.mutate()}>
              {generate.isPending ? "生成中…" : "✨ AI 生成缺失 SEO"}
            </Button>
          </div>
        }>
        {sites.length === 0 ? (
          <p className="py-10 text-center text-sm text-dim">请先在「站点配置」创建站点</p>
        ) : auditLoading ? (
          <p className="py-8 text-center text-sm text-dim">审计中…</p>
        ) : (
          <div className="space-y-4">
            <div className="grid grid-cols-3 gap-3">
              <div className="rounded-xl border border-border bg-surface p-4 text-center">
                <p className="text-xs text-dim">健康度得分</p>
                <p className="tnum mt-1 text-[28px] font-semibold leading-none">
                  {audit?.score ?? 0}<span className="text-sm text-dim">/100</span>
                </p>
              </div>
              <div className="rounded-xl border border-border bg-surface p-4 text-center">
                <p className="text-xs text-dim">待优化页面</p>
                <p className="tnum mt-1 text-[28px] font-semibold leading-none text-yellow-500">{pending.length}</p>
              </div>
              <div className="rounded-xl border border-border bg-surface p-4 text-center">
                <p className="text-xs text-dim">Sitemap 条目</p>
                <p className="tnum mt-1 text-[28px] font-semibold leading-none">
                  {(smapData?.stats.products ?? 0) + (smapData?.stats.categories ?? 0) + (smapData?.stats.cms_pages ?? 0) + (smapData?.stats.core_pages ?? 0)}
                </p>
              </div>
            </div>

            {/* 检查清单 */}
            <div className="divide-y divide-border/60 rounded-xl border border-border bg-panel">
              {(audit?.checks ?? []).map((c, i) => (
                <div key={i} className="flex items-center gap-3 px-4 py-2.5">
                  <span className={`h-2 w-2 shrink-0 rounded-full ${
                    c.status === "ok" ? "bg-ok" : c.status === "warn" ? "bg-yellow-500" : "bg-dim/40"}`} />
                  <span className="w-24 shrink-0 text-xs text-dim">{c.group}</span>
                  <span className="min-w-0 flex-1 truncate text-sm">{c.item}</span>
                  <span className="hidden max-w-[320px] truncate text-xs text-dim md:inline">{c.tip}</span>
                </div>
              ))}
            </div>

            {/* 待优化页面 */}
            {pending.length > 0 && (
              <div>
                <p className="mb-2 text-xs font-medium text-dim">待优化页面（缺 SEO 标题 / 描述）</p>
                <div className="overflow-x-auto rounded-xl border border-border bg-panel">
                  <table className="w-full text-sm">
                    <thead>
                      <tr>
                        <th className="px-4 py-2.5 text-left font-medium text-dim">页面</th>
                        <th className="px-4 py-2.5 text-left font-medium text-dim">Slug</th>
                        <th className="px-4 py-2.5 text-left font-medium text-dim">缺失</th>
                      </tr>
                    </thead>
                    <tbody>
                      {pending.map((p) => (
                        <tr key={p.id} className="border-t border-border/60">
                          <td className="px-4 py-2.5">{p.title}</td>
                          <td className="px-4 py-2.5 text-dim">/{p.slug}</td>
                          <td className="px-4 py-2.5">
                            <div className="flex gap-1">
                              {p.missing.includes("title") && <Badge tone="warn">标题</Badge>}
                              {p.missing.includes("description") && <Badge tone="warn">描述</Badge>}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        )}
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        {/* SEO 配置 */}
        <Card title="SEO 配置" desc="核心关键词与结构化数据（供 AI 生成与前台 SSR 使用）">
          <div className="space-y-3">
            <Field label="核心关键词（回车添加，最多 20 个）">
              <div className="flex flex-wrap gap-1.5 rounded-lg border border-border bg-white p-2">
                {cfg.primary_keywords.map((k) => (
                  <span key={k} className="flex items-center gap-1 rounded-full bg-accent/10 px-2 py-0.5 text-xs text-accent">
                    {k}
                    <button onClick={() => setCfg({ ...cfg, primary_keywords: cfg.primary_keywords.filter((x) => x !== k) })}>✕</button>
                  </span>
                ))}
                <input className="min-w-[120px] flex-1 border-0 bg-transparent text-sm outline-none placeholder:text-dim/60"
                  value={kwInput} onChange={(e) => setKwInput(e.target.value)}
                  onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addKeyword(); } }}
                  placeholder={cfg.primary_keywords.length ? "" : "industrial parts…"} />
              </div>
            </Field>
            <Field label="meta robots 指令">
              <select className={selectCls} value={cfg.meta_robots} onChange={(e) => setCfg({ ...cfg, meta_robots: e.target.value })}>
                {["index,follow", "noindex,nofollow", "index,noindex", "noindex,follow"].map((v) => <option key={v} value={v}>{v}</option>)}
              </select>
            </Field>
            <Field label="结构化数据（JSON-LD 类型开关）">
              <div className="flex flex-wrap gap-2">
                {SEO_SCHEMA_TYPES.map((t) => (
                  <label key={t} className="flex cursor-pointer items-center gap-1.5 rounded-lg border border-border px-2.5 py-1.5 text-xs hover:bg-surface">
                    <input type="checkbox" checked={cfg.schema_types.includes(t)} onChange={() => toggleSchema(t)} />
                    {t}
                  </label>
                ))}
              </div>
            </Field>
            <Field label="品牌名（Organization.name）"><input className={inputCls} value={cfg.brand_name} onChange={(e) => setCfg({ ...cfg, brand_name: e.target.value })} placeholder="MAP" /></Field>
            <Field label="社交链接（每行一个，仅真实链接）">
              <textarea className={inputCls} rows={2} value={socialText} onChange={(e) => setSocialText(e.target.value)} placeholder="https://x.com/yourbrand" />
            </Field>
          </div>
        </Card>

        {/* robots 扩展 + 站点文件预览 */}
        <div className="space-y-4">
          <Card title="robots.txt 扩展规则" desc="JSON 数组，追加到平台基础规则之后（预览见下方）">
            <textarea className={inputCls} rows={5} value={rulesText} onChange={(e) => setRulesText(e.target.value)}
              placeholder='[{"user_agent": "Googlebot", "disallow": ["/checkout/", "/cart/"]}]' />
            <div className="mt-3 flex justify-end">
              <Button disabled={!siteId || save.isPending} onClick={() => save.mutate()}>保存 SEO 配置</Button>
            </div>
          </Card>
          <Card title="站点文件状态" desc="由平台 SEO 引擎（/sitemap.xml · /llms.txt）自动生成">
            <div className="space-y-2 text-sm">
              <div className="flex items-center justify-between rounded-lg border border-border bg-surface px-3 py-2">
                <span className="text-dim">Sitemap</span>
                {smapData?.sitemap_url
                  ? <a className="text-accent" href={smapData.sitemap_url} target="_blank" rel="noreferrer">{smapData.sitemap_url}</a>
                  : <span className="text-dim">—</span>}
              </div>
              <div className="flex items-center justify-between rounded-lg border border-border bg-surface px-3 py-2">
                <span className="text-dim">robots.txt</span>
                {smapData?.robots_url
                  ? <a className="text-accent" href={smapData.robots_url} target="_blank" rel="noreferrer">{smapData.robots_url}</a>
                  : <span className="text-dim">—</span>}
              </div>
              <pre className="max-h-40 overflow-auto rounded-lg border border-border bg-surface p-3 text-xs text-dim">
                {robotsData?.content ?? "加载中…"}
              </pre>
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}
