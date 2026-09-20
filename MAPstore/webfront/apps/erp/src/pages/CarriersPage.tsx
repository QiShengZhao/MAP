import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type CarrierAvailability, type CarrierRow } from "../api";
import { Badge, Card, Modal, PageHeader, Table, useToast } from "../components/ui";

const TYPES = [
  { v: "express", l: "快递" },
  { v: "line", l: "专线" },
  { v: "rail", l: "铁路" },
  { v: "sea", l: "海运" },
  { v: "air", l: "空运" },
];
const APIS = [
  { v: "manual", l: "手动" },
  { v: "17track", l: "17TRACK（目录导入）" },
  { v: "4px", l: "4PX" },
  { v: "yuntu", l: "云途" },
  { v: "sf", l: "顺丰国际" },
  { v: "dhl", l: "DHL" },
  { v: "yanwen", l: "燕文" },
];
const typeLabel = (v: string) => TYPES.find((t) => t.v === v)?.l ?? v;
const apiLabel = (v: string) => APIS.find((t) => t.v === v)?.l ?? v;

export function CarriersPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState<CarrierRow | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState<Partial<CarrierRow>>({});
  const [showTrack17, setShowTrack17] = useState(false);
  const [catalogSearch, setCatalogSearch] = useState("");
  const [catalogCountry, setCatalogCountry] = useState("");
  const [selectedProviderCodes, setSelectedProviderCodes] = useState<number[]>([]);

  const { data, isLoading, refetch } = useQuery({
    queryKey: ["erp", "carriers"],
    queryFn: () => erpApi(api).carriers(),
  });
  const list = (data?.carriers ?? []) as CarrierRow[];
  const availability = useQuery({
    queryKey: ["erp", "carrier-availability"],
    queryFn: () => erpApi(api).carrierAvailability(),
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
  const yunexpress = (availability.data?.carriers ?? []).find((c) => c.api_type === "yunexpress") as CarrierAvailability | undefined;
  const yunReadiness = useQuery({
    queryKey: ["erp", "yunexpress-readiness"],
    queryFn: () => erpApi(api).yunexpressReadiness(),
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
  const yunProducts = useQuery({
    queryKey: ["erp", "yunexpress-products"],
    queryFn: () => erpApi(api).yunexpressProducts(),
    enabled: !!yunexpress,
  });
  const catalogQuery = useQuery({
    queryKey: ["erp", "carriers", "17track-catalog", catalogSearch, catalogCountry],
    queryFn: () => erpApi(api).track17CarrierCatalog({ q: catalogSearch || undefined, country: catalogCountry || undefined, limit: 200 }),
    enabled: showTrack17,
  });
  const catalogRows = catalogQuery.data?.carriers ?? [];

  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "carriers"] });

  const config = (() => {try {return typeof form.config === 'string' ? JSON.parse(form.config || '{}') : form.config || {};}catch{return {};}})() as Record<string,any>;
  const updateConfig = (patch:Record<string,unknown>) => setForm({...form,config:JSON.stringify({...config,...patch})});
  const goods = Array.isArray(config.accepted_goods) ? config.accepted_goods as string[] : [];
  const profiles = (config.goods_profiles || {}) as Record<string,Record<string,string>>;
  const save = useMutation({
    mutationFn: () => (editing
      ? erpApi(api).updateCarrier(editing.id, form)
      : erpApi(api).createCarrier(form)),
    onSuccess: () => {
      invalidate(); setShowForm(false); setEditing(null);
      toast.ok(editing ? "已更新承运商" : "已新增承运商");
    },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "保存失败"),
  });
  const toggleActive = useMutation({
    mutationFn: (c: CarrierRow) => erpApi(api).updateCarrier(c.id, { is_active: !c.is_active }),
    onSuccess: () => invalidate(),
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "操作失败"),
  });
  const remove = useMutation({
    mutationFn: (id: string) => erpApi(api).deleteCarrier(id),
    onSuccess: () => { invalidate(); toast.ok("已删除承运商"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "删除失败"),
  });
  const syncTrack17 = useMutation({
    mutationFn: () => erpApi(api).syncTrack17Carriers(selectedProviderCodes),
    onSuccess: (result) => {
      invalidate(); setShowTrack17(false);
      toast.ok(`已同步 ${result.total} 家（新增 ${result.created}，更新 ${result.updated}）`);
    },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "17TRACK 同步失败"),
  });

  const openNew = () => {
    setEditing(null);
    setForm({ is_active: true, type: "express", api_type: "manual", sort_order: 0 });
    setShowForm(true);
  };
  const openEdit = (c: CarrierRow) => {
    setEditing(c); setForm({ ...c }); setShowForm(true);
  };
  const openTrack17 = () => {
    const imported = list.map((c) => c.provider_code)
      .filter((code): code is number => typeof code === "number" && code > 0)
      .slice(0, 50);
    setSelectedProviderCodes(imported);
    setShowTrack17(true);
  };
  const toggleProvider = (providerCode: number) => {
    setSelectedProviderCodes((current) => {
      if (current.includes(providerCode)) return current.filter((code) => code !== providerCode);
      if (current.length >= 50) {
        toast.err("最多选择 50 家运输商");
        return current;
      }
      return [...current, providerCode];
    });
  };
  const selectVisible = () => {
    setSelectedProviderCodes((current) => {
      const next = [...current];
      for (const carrier of catalogRows) {
        if (!next.includes(carrier.provider_code) && next.length < 50) next.push(carrier.provider_code);
      }
      return next;
    });
  };

  return (
    <div className="space-y-4">
      <PageHeader title="物流承运商" desc="管理多家物流商 / 渠道，打单时按订单分派不同物流商发货" />

      <>
        <Card title="云途连接状态" desc="沙盒 OAuth 凭据由 shop-erp 服务端注入；此处只显示可用性，不展示任何 secret。"
          actions={<Button variant="ghost" onClick={() => availability.refetch()}>刷新状态</Button>}>
          <div className="grid gap-3 md:grid-cols-3">
            <div className="rounded-lg border border-border bg-surface p-3">
              <p className="text-xs text-dim">连接</p>
              <p className="mt-1 font-medium">{yunReadiness.isLoading ? "探测中…" : yunReadiness.data?.ok ? "已连接" : yunexpress ? "未就绪" : "未添加承运商"}</p>
              <p className="mt-1 text-xs text-dim">{yunReadiness.data?.status || yunexpress?.reason || "请新增一个 api_type=云途的承运商记录"}</p>
            </div>
            <div className="rounded-lg border border-border bg-surface p-3">
              <p className="text-xs text-dim">自动下单</p>
              <p className="mt-1 font-medium">{yunexpress?.eligible && yunexpress.auto_book ? "可启用" : "不可启用"}</p>
              <p className="mt-1 text-xs text-dim">需启用承运商、绑定服务产品并通过目的国检查</p>
            </div>
            <div className="rounded-lg border border-border bg-surface p-3">
              <p className="text-xs text-dim">服务产品</p>
              <p className="mt-1 font-medium">{yunProducts.isLoading ? "读取中…" : `${yunProducts.data?.products?.length ?? 0} 个`}</p>
              <div className="mt-2 flex items-center gap-2">
                <Button variant="ghost" disabled={yunProducts.isFetching} onClick={() => yunProducts.refetch()}>
                  {yunProducts.isFetching ? "同步中…" : "同步产品"}
                </Button>
                {yunProducts.data?.synced_at && <span className="text-xs text-dim">{new Date(yunProducts.data.synced_at).toLocaleString()}</span>}
              </div>
            </div>
          </div>
          {(yunProducts.data?.products?.length ?? 0) > 0 && (
            <div className="mt-3 flex flex-wrap gap-2 text-xs text-dim">
              {yunProducts.data!.products.slice(0, 12).map((product) => (
                <span key={product.code} className="rounded-full border border-border px-2 py-1">
                  {product.name || product.code}{product.code && product.name ? ` · ${product.code}` : ""}{product.bound === false ? " · 未绑定" : ""}
                </span>
              ))}
            </div>
          )}
        </Card>
      </>

      <Card title="承运商列表" desc={`共 ${list.length} 家`}>
        <div className="mb-3 flex flex-wrap gap-2">
          <Button onClick={openNew}>新增承运商</Button>
          <Button variant="ghost" onClick={openTrack17}>从 17TRACK 导入</Button>
        </div>
        <Table<CarrierRow>
          rowKey={(c) => c.id}
          cols={[
            { key: "name", label: "名称", render: (c) => <span className="font-medium">{c.name}</span> },
            { key: "code", label: "业务码", render: (c) => <span className="text-dim">{c.provider_code ? `17TRACK ${c.provider_code}` : (c.code || "—")}</span> },
            { key: "type", label: "类型", render: (c) => typeLabel(c.type) },
            { key: "api", label: "对接", render: (c) => apiLabel(c.api_type) },
            { key: "tracking", label: "运单查询", render: (c) => c.tracking_url
              ? <a className="text-accent" href={c.tracking_url.replace("{tracking}", "SAMPLE")} target="_blank" rel="noreferrer">链接</a>
              : <span className="text-dim">—</span> },
            { key: "active", label: "状态", render: (c) => c.is_active
              ? <Badge tone="accent">启用</Badge>
              : <Badge tone="neutral">停用</Badge> },
            { key: "op", label: "操作", render: (c) => (
              <div className="flex flex-wrap gap-2">
                <Button variant="ghost" onClick={() => toggleActive.mutate(c)}>{c.is_active ? "停用" : "启用"}</Button>
                <Button variant="ghost" onClick={() => openEdit(c)}>编辑</Button>
                <Button variant="ghost" onClick={() => { if (confirm(`确认删除承运商「${c.name}」？`)) remove.mutate(c.id); }}>删除</Button>
              </div>
            ) },
          ]}
          rows={list}
          loading={isLoading}
          onRetry={() => refetch()}
          empty="暂无承运商，点击「新增承运商」添加第一家"
        />
      </Card>

      <Modal open={showForm} onClose={() => setShowForm(false)} title={editing ? "编辑承运商" : "新增承运商"}>
        <div className="space-y-3">
          <Field label="名称 *">
            <input className="w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
              value={form.name ?? ""} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="如 云途物流" />
          </Field>
          <Field label="业务码（留空自动生成，如 YUNTU）">
            <input className="w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
              value={form.code ?? ""} onChange={(e) => setForm({ ...form, code: e.target.value })} placeholder="YUNTU" />
          </Field>
          <div className="flex gap-3">
            <Field label="类型" className="flex-1">
              <select className="w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
                value={form.type ?? "express"} onChange={(e) => setForm({ ...form, type: e.target.value })}>
                {TYPES.map((t) => <option key={t.v} value={t.v}>{t.l}</option>)}
              </select>
            </Field>
            <Field label="对接方式" className="flex-1">
              <select className="w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
                value={form.api_type ?? "manual"} onChange={(e) => setForm({ ...form, api_type: e.target.value })}>
                {APIS.map((t) => <option key={t.v} value={t.v} disabled={t.v === "17track" && form.api_type !== "17track"}>{t.l}</option>)}
              </select>
            </Field>
          </div>
          <Field label="运单查询 URL（用 {tracking} 占位）">
            <input className="w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
              value={form.tracking_url ?? ""} onChange={(e) => setForm({ ...form, tracking_url: e.target.value })} placeholder="https://track.xxx.com/{tracking}" />
          </Field>
          <fieldset className="rounded-lg border border-border p-3"><legend>承运范围与特殊货物</legend><p className="text-xs text-muted">只填写承运商已确认可收的货物和目的地。运输申报码使用承运商批准的值。</p>
            <Field label="服务国家（两位国家码，逗号分隔）"><input className="w-full rounded border border-border p-2" value={(config.countries || []).join(', ')} onChange={e=>updateConfig({countries:e.target.value.toUpperCase().split(/[,，\s]+/).filter(Boolean)})}/></Field>
            {['battery','liquid'].map(flag=><label key={flag} className="mr-4 inline-flex gap-2"><input type="checkbox" checked={goods.includes(flag)} onChange={e=>updateConfig({accepted_goods:e.target.checked?[...goods,flag]:goods.filter(x=>x!==flag)})}/>{flag==='battery'?'含电池':'液体'}</label>)}
            {['yuntu','yunexpress'].includes(form.api_type || '') && ['battery','liquid','battery+liquid'].filter(key=>key.split('+').every(flag=>goods.includes(flag))).map(key=><div key={key} className="my-2 grid grid-cols-2 gap-2"><p className="col-span-2 text-sm">{key==='battery'?'电池':key==='liquid'?'液体':'同时含电池和液体'}</p>{['sensitive_type','dangerous_goods_type'].map(field=><Field key={field} label={field==='sensitive_type'?'敏感货类型代码':'危险品类型代码'}><input className="w-full rounded border border-border p-2" value={profiles[key]?.[field] || ''} onChange={e=>updateConfig({goods_profiles:{...profiles,[key]:{...profiles[key],[field]:e.target.value}}})}/></Field>)}</div>)}
          </fieldset>
          <Field label="排序（越小越靠前）">
            <input type="number" className="w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
              value={form.sort_order ?? 0} onChange={(e) => setForm({ ...form, sort_order: Number(e.target.value) })} />
          </Field>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={!!form.is_active} onChange={(e) => setForm({ ...form, is_active: e.target.checked })} />
            启用（停用后打单不展示该承运商）
          </label>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setShowForm(false)}>取消</Button>
          <Button disabled={!form.name || save.isPending} onClick={() => save.mutate()}>
            {editing ? "保存" : "创建"}
          </Button>
        </div>
      </Modal>

      <Modal open={showTrack17} onClose={() => setShowTrack17(false)} title="从 17TRACK 官方目录导入" width="max-w-2xl">
        <div className="space-y-4">
          <div className="rounded-lg border border-border bg-surface px-4 py-3 text-sm text-dim">
            17TRACK 没有开放读取账号“常用运输商”的接口。请在官方目录中搜索并勾选相同运输商；同步后会保存官方运输商代码，发货与轨迹查询会按该代码调用 17TRACK。
          </div>
          <div className="grid gap-2 sm:grid-cols-[1fr_120px]">
            <input className="rounded-md border border-border bg-panel px-3 py-2 text-sm outline-none focus:border-accent"
              value={catalogSearch} onChange={(e) => setCatalogSearch(e.target.value)} placeholder="搜索名称或运输商代码，如 139Express" />
            <input className="rounded-md border border-border bg-panel px-3 py-2 text-sm uppercase outline-none focus:border-accent"
              value={catalogCountry} maxLength={2} onChange={(e) => setCatalogCountry(e.target.value.toUpperCase().replace(/[^A-Z]/g, ""))} placeholder="国家，如 CN" />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span className="text-dim">已选 {selectedProviderCodes.length} / 50 家</span>
            <div className="flex gap-2">
              <Button variant="ghost" disabled={catalogRows.length === 0} onClick={selectVisible}>选择当前结果</Button>
              <Button variant="ghost" disabled={selectedProviderCodes.length === 0} onClick={() => setSelectedProviderCodes([])}>清空</Button>
            </div>
          </div>
          <div className="max-h-[420px] overflow-y-auto rounded-lg border border-border">
            {catalogQuery.isLoading ? (
              <p className="p-5 text-sm text-dim">正在读取 17TRACK 官方目录…</p>
            ) : catalogQuery.isError ? (
              <div className="space-y-3 p-5 text-sm"><p className="text-err">目录加载失败，请检查服务网络后重试。</p><Button variant="ghost" onClick={() => catalogQuery.refetch()}>重试</Button></div>
            ) : catalogRows.length === 0 ? (
              <p className="p-5 text-sm text-dim">没有匹配的运输商</p>
            ) : catalogRows.map((carrier) => (
              <label key={carrier.provider_code} className="flex cursor-pointer items-center gap-3 border-b border-border/60 px-4 py-3 last:border-b-0 hover:bg-surface">
                <input type="checkbox" checked={selectedProviderCodes.includes(carrier.provider_code)} onChange={() => toggleProvider(carrier.provider_code)} />
                <span className="min-w-0 flex-1">
                  <span className="block font-medium">{carrier.name}</span>
                  {carrier.name_en !== carrier.name && <span className="block truncate text-xs text-dim">{carrier.name_en}</span>}
                </span>
                <span className="shrink-0 text-xs text-dim">{carrier.country_iso || "全球"} · {carrier.provider_code}</span>
              </label>
            ))}
          </div>
          {catalogQuery.data && catalogQuery.data.total > catalogRows.length && (
            <p className="text-xs text-dim">匹配 {catalogQuery.data.total} 家，当前显示前 {catalogRows.length} 家；请继续输入名称缩小范围。</p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setShowTrack17(false)}>取消</Button>
            <Button disabled={selectedProviderCodes.length === 0 || syncTrack17.isPending} onClick={() => syncTrack17.mutate()}>
              {syncTrack17.isPending ? "同步中…" : `同步已选 ${selectedProviderCodes.length} 家`}
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}

function Field({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return (
    <label className={`block ${className ?? ""}`}>
      <span className="mb-1 block text-xs text-dim">{label}</span>
      {children}
    </label>
  );
}
