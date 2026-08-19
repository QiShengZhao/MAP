import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type CarrierRow } from "../api";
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

  const { data, isLoading, refetch } = useQuery({
    queryKey: ["erp", "carriers"],
    queryFn: () => erpApi(api).carriers(),
  });
  const list = (data?.carriers ?? []) as CarrierRow[];

  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "carriers"] });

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

  const openNew = () => {
    setEditing(null);
    setForm({ is_active: true, type: "express", api_type: "manual", sort_order: 0 });
    setShowForm(true);
  };
  const openEdit = (c: CarrierRow) => {
    setEditing(c); setForm({ ...c }); setShowForm(true);
  };

  return (
    <div className="space-y-4">
      <PageHeader title="物流承运商" desc="管理多家物流商 / 渠道，打单时按订单分派不同物流商发货" />

      <Card title="承运商列表" desc={`共 ${list.length} 家`}>
        <div className="mb-3">
          <Button onClick={openNew}>新增承运商</Button>
        </div>
        <Table<CarrierRow>
          rowKey={(c) => c.id}
          cols={[
            { key: "name", label: "名称", render: (c) => <span className="font-medium">{c.name}</span> },
            { key: "code", label: "业务码", render: (c) => <span className="text-dim">{c.code || "—"}</span> },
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
                {APIS.map((t) => <option key={t.v} value={t.v}>{t.l}</option>)}
              </select>
            </Field>
          </div>
          <Field label="运单查询 URL（用 {tracking} 占位）">
            <input className="w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
              value={form.tracking_url ?? ""} onChange={(e) => setForm({ ...form, tracking_url: e.target.value })} placeholder="https://track.xxx.com/{tracking}" />
          </Field>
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
