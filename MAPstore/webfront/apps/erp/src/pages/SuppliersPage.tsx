import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ErpSupplier } from "../api";
import { Badge, Field, Modal, PageHeader, Pagination, Table, inputCls, selectCls, useToast } from "../components/ui";

interface Form { name: string; contact_person: string; phone: string; email: string; country: string; source_channel: string; external_id: string; payment_terms: string; rating: number; note: string; active: boolean }
const empty: Form = { name: "", contact_person: "", phone: "", email: "", country: "", source_channel: "manual", external_id: "", payment_terms: "Net30", rating: 0, note: "", active: true };

export function SuppliersPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<ErpSupplier | null>(null);
  const [form, setForm] = useState<Form>(empty);
  const [keyword, setKeyword] = useState("");
  const [page, setPage] = useState(1);

  const { data, isLoading } = useQuery({
    queryKey: ["erp", "suppliers", keyword, page],
    queryFn: () => erpApi(api).suppliers({ keyword: keyword || undefined, page, page_size: 20 }),
  });
  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "suppliers"] });
  const err = (e: unknown, fb: string) => toast.err(e instanceof ApiClientError ? e.message : fb);

  const create = useMutation({
    mutationFn: (b: Form) => erpApi(api).createSupplier({ ...b }),
    onSuccess: () => { invalidate(); toast.ok("供应商已创建"); setOpen(false); setForm(empty); },
    onError: (e) => err(e, "创建失败"),
  });
  const update = useMutation({
    mutationFn: (b: Form) => erpApi(api).updateSupplier(editing!.id, { ...b }),
    onSuccess: () => { invalidate(); toast.ok("供应商已更新"); setOpen(false); setEditing(null); setForm(empty); },
    onError: (e) => err(e, "保存失败"),
  });

  const openEdit = (s: ErpSupplier) => {
    setEditing(s);
    setForm({ name: s.name, contact_person: s.contact_person, phone: s.phone, email: s.email, country: s.country, source_channel: s.source_channel, external_id: s.external_id, payment_terms: s.payment_terms, rating: s.rating, note: s.note, active: s.active });
    setOpen(true);
  };

  return (
    <div className="space-y-4">
      <PageHeader title="供应商" desc="采购单的供货来源 · 账期 / 评级 / 联系信息 / 启停"
        actions={<Button onClick={() => { setEditing(null); setForm(empty); setOpen(true); }}>＋ 新建供应商</Button>} />
      <div className="flex flex-wrap items-end gap-3 rounded-xl border border-border bg-panel p-3">
        <Field label="搜索供应商" className="mb-0 min-w-[240px]">
          <input className={inputCls} value={keyword} placeholder="按名称搜索…"
            onChange={(e) => { setKeyword(e.target.value); setPage(1); }} />
        </Field>
        {keyword && <Button variant="ghost" onClick={() => { setKeyword(""); setPage(1); }}>清除</Button>}
      </div>
      <Table<ErpSupplier>
        rowKey={(s) => s.id}
        cols={[
          { key: "name", label: "供应商", render: (s) => <span className="font-medium">{s.name}</span> },
          { key: "contact", label: "联系人", render: (s) => <span className="text-dim">{s.contact_person || "—"}</span> },
          { key: "phone", label: "电话", render: (s) => s.phone || "—" },
          { key: "country", label: "国家", render: (s) => s.country || "—" },
          { key: "source", label: "供应源", render: (s) => <span>{s.source_channel}{s.external_id ? ` · ${s.external_id}` : ""}</span> },
          { key: "terms", label: "账期", render: (s) => <Badge tone="neutral">{s.payment_terms}</Badge> },
          { key: "rating", label: "评级", render: (s) => <span className="text-yellow-500">{"★".repeat(s.rating)}{"☆".repeat(5 - s.rating)}</span> },
          { key: "active", label: "状态", render: (s) => <Badge tone={s.active ? "accent" : "err"}>{s.active ? "合作中" : "已停用"}</Badge> },
          { key: "op", label: "操作", render: (s) => (
            <Button variant="ghost" onClick={() => openEdit(s)}>编辑</Button>) },
        ]}
        rows={data?.suppliers ?? []}
        loading={isLoading}
        empty="暂无供应商，点击右上角新建"
      />
      <Pagination page={page} pageSize={20} total={data?.total ?? 0} onPage={setPage} />

      <Modal open={open} onClose={() => { setOpen(false); setEditing(null); setForm(empty); }}
        title={editing ? `编辑供应商 · ${editing.name}` : "新建供应商"}>
        <div className="grid grid-cols-2 gap-x-3">
          <Field label="名称 *"><input className={inputCls} value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
          <Field label="联系人"><input className={inputCls} value={form.contact_person}
            onChange={(e) => setForm({ ...form, contact_person: e.target.value })} /></Field>
          <Field label="电话"><input className={inputCls} value={form.phone}
            onChange={(e) => setForm({ ...form, phone: e.target.value })} /></Field>
          <Field label="邮箱"><input className={inputCls} value={form.email}
            onChange={(e) => setForm({ ...form, email: e.target.value })} /></Field>
          <Field label="国家"><input className={inputCls} value={form.country} placeholder="CN / DE / JP…"
            onChange={(e) => setForm({ ...form, country: e.target.value })} /></Field>
          <Field label="供应源"><select className={selectCls} value={form.source_channel}
            onChange={(e) => setForm({ ...form, source_channel: e.target.value })}>
            {[["manual", "手工"], ["1688", "1688"], ["alibaba", "Alibaba"], ["factory", "工厂"], ["wholesaler", "批发商"]].map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></Field>
          <Field label="外部卖家 ID"><input className={inputCls} value={form.external_id}
            onChange={(e) => setForm({ ...form, external_id: e.target.value })} /></Field>
          <Field label="账期"><select className={selectCls} value={form.payment_terms}
            onChange={(e) => setForm({ ...form, payment_terms: e.target.value })}>
            {["Net30", "Net60", "预付", "货到付款"].map((t) => <option key={t}>{t}</option>)}
          </select></Field>
          <Field label="评级（0-5）"><input type="number" min={0} max={5} className={inputCls} value={form.rating}
            onChange={(e) => setForm({ ...form, rating: Number(e.target.value) })} /></Field>
          <Field label="状态"><select className={selectCls} value={form.active ? "1" : "0"}
            onChange={(e) => setForm({ ...form, active: e.target.value === "1" })}>
            <option value="1">合作中</option><option value="0">停用</option>
          </select></Field>
          <Field label="备注" className="col-span-2"><input className={inputCls} value={form.note}
            onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => { setOpen(false); setEditing(null); setForm(empty); }}>取消</Button>
          <Button disabled={!form.name.trim()}
            onClick={() => (editing ? update : create).mutate(form)}>
            {editing ? "保存" : "创建"}
          </Button>
        </div>
      </Modal>
    </div>
  );
}
