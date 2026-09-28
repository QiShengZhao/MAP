// 商家店铺管理：入驻审核 / 抽成 / 冻结解冻（Shopify 式多商家）
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  EmptyState,
  Spinner,
  type AdminShop,
} from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import { commerceManagementApi, type CommerceUser, type SelfStore } from "../commerceManagementApi";
import { QueryError } from "../components/QueryError";

const STATUS: Record<string, { l: string; cls: string }> = {
  apply: { l: "待审核", cls: "bg-yellow-500/15 text-yellow-500" },
  approved: { l: "已通过", cls: "bg-accent/15 text-accent" },
  active: { l: "营业中", cls: "bg-ok/15 text-ok" },
  suspended: { l: "已冻结", cls: "bg-err/15 text-err" },
  rejected: { l: "已拒绝", cls: "bg-err/15 text-err" },
};

export function ShopsPage() {
  const { api, isPlatformAdmin } = useCommerceAuth();
  const admin = commerceManagementApi(api);
  const qc = useQueryClient();
  const [status, setStatus] = useState("");
  const [keyword, setKeyword] = useState("");
  const [page, setPage] = useState(1);
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<AdminShop | null>(null);
  const [rate, setRate] = useState("");
  const [creating, setCreating] = useState(false);
  const [createForm, setCreateForm] = useState({ name: "", slug: "", operator_user_id: "" });
  const [operatorsFor, setOperatorsFor] = useState<SelfStore | null>(null);
  const [notice, setNotice] = useState("");
  const [auditFor, setAuditFor] = useState<AdminShop | null>(null);

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["commerce-admin-shops", status, keyword, page],
    queryFn: () => admin.listShops({ status: status || undefined, keyword: keyword || undefined, page, page_size: 50 }),
    enabled: isPlatformAdmin,
  });
  const shops = data?.shops ?? [];
  const selfStores = useQuery({ queryKey: ["commerce-self-stores"], queryFn: () => admin.selfStores(), enabled: isPlatformAdmin });
  const shopAudit = useQuery({ queryKey: ["commerce-shop-audit", auditFor?.tenant_id], queryFn: () => admin.shopAudit(auditFor!.tenant_id), enabled: isPlatformAdmin && !!auditFor });
  const usersQuery = useQuery({
    queryKey: ["commerce-users"],
    queryFn: () => admin.users(),
    enabled: isPlatformAdmin && (creating || !!operatorsFor),
  });
  const operatorCandidates = (usersQuery.data ?? []).filter((user: CommerceUser) => !user.is_commerce_admin && !user.disabled);

  const invalidate = () => { void qc.invalidateQueries({ queryKey: ["commerce-admin-shops"] }); void qc.invalidateQueries({ queryKey: ["commerce-shop-audit"] }); };

  // 四个店铺状态操作共用的成功/失败处理
  const act = () => ({
    onSuccess: () => { setErr(""); invalidate(); },
    onError: (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败"),
  });

  const approve = useMutation({ mutationFn: (s: AdminShop) => admin.moderateShop(s, "approve"), ...act() });
  const reject = useMutation({ mutationFn: (s: AdminShop) => admin.moderateShop(s, "reject"), ...act() });
  const suspend = useMutation({ mutationFn: (s: AdminShop) => admin.moderateShop(s, "suspend"), ...act() });
  const resume = useMutation({ mutationFn: (s: AdminShop) => admin.moderateShop(s, "resume"), ...act() });
  const saveRate = useMutation({
    mutationFn: () => admin.updateShop(editing!, { commission_rate_bps: Math.round(Number(rate) * 100) }),
    onSuccess: () => { setErr(""); setEditing(null); invalidate(); },
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "保存失败"),
  });
  const registerSelfStore = useMutation({
    mutationFn: (tenantId: string) => admin.ensureSelfShop(tenantId),
    onMutate: () => { setErr(""); setNotice("身份租户已保留，正在登记 Catalog 自营店铺…"); },
    onSuccess: () => { setErr(""); setNotice("Catalog 已确认自营店铺开通。请使用专用经营账号进入 ERP，平台管理账号不提供经营或装修入口。"); invalidate(); },
    onError: (e) => { setErr(e instanceof ApiClientError ? e.message : "自营店铺登记失败"); setNotice("未能确认本次 Catalog 登记结果。身份租户和授权已保留，可重试登记店铺。"); },
  });
  const createSelfStore = useMutation({
    mutationFn: () => admin.createSelfStore({ ...createForm, name: createForm.name.trim() }),
    onSuccess: (created) => {
      setErr(""); setCreating(false);
      setCreateForm({ name: "", slug: "", operator_user_id: "" });
      qc.invalidateQueries({ queryKey: ["commerce-users"] }); qc.invalidateQueries({ queryKey: ["commerce-self-stores"] });
      qc.invalidateQueries({ queryKey: ["commerce-identity-audit"] });
      registerSelfStore.mutate(created.tenant_id);
    },
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "创建自营商城失败"),
  });
  const changeOperator = useMutation({
    mutationFn: ({ userId, grant }: { userId: string; grant: boolean }) => admin.setSelfOperator(operatorsFor!.id, userId, grant),
    onSuccess: () => { setErr(""); qc.invalidateQueries({ queryKey: ["commerce-users"] }); qc.invalidateQueries({ queryKey: ["commerce-identity-audit"] }); },
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "自营账号授权失败"),
  });

  const openRate = (s: AdminShop) => {
    setEditing(s);
    setRate(String(s.commission_rate_bps / 100));
  };

  if (!isPlatformAdmin) return <p role="alert" className="p-6">仅 Commerce 管理员可管理全平台店铺。</p>;
  const moderationPending = approve.isPending || reject.isPending || suspend.isPending || resume.isPending;

  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <div className="mb-4 flex items-start justify-between gap-4"><div><h2 className="mb-1 text-lg font-semibold">商家与自营商城</h2>
      <p className="text-sm text-dim">入驻审核、平台抽成、自营商城与经营账号授权</p></div><Button disabled={createSelfStore.isPending || registerSelfStore.isPending} onClick={() => { setErr(""); setCreating(true); }}>新建自营商城</Button></div>

      {err && <p role="alert" className="mb-3 text-sm text-err">{err}</p>}
      {notice && <p role="status" className="mb-3 text-sm text-dim">{notice}</p>}
      <section aria-label="自营租户经营账号" className="mb-4 rounded-lg border border-border p-4">
        <h3 className="font-semibold">自营租户与经营账号</h3>
        <p className="mt-1 text-xs text-dim">身份授权不等于 Catalog 店铺已开通。列表最多 500 个自营租户。</p>
        {selfStores.isLoading ? <Spinner /> : selfStores.isError ? <QueryError error={selfStores.error} onRetry={() => selfStores.refetch()} label="自营租户加载失败" /> : <ul>{selfStores.data?.map(store => <li key={store.id} className="flex items-center justify-between gap-4 border-b border-border py-2 text-sm"><span>{store.name} · {store.slug}</span><div className="flex gap-2"><Button variant="ghost" disabled={registerSelfStore.isPending} onClick={() => registerSelfStore.mutate(store.id)}>登记店铺</Button><Button variant="ghost" onClick={() => { setErr(""); setOperatorsFor(store); }}>经营账号</Button></div></li>)}</ul>}
      </section>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <select
          aria-label="店铺状态"
          className="rounded-md border border-border bg-panel px-2 py-1.5 text-sm outline-none focus:border-accent"
          value={status}
          onChange={(e) => { setStatus(e.target.value); setPage(1); }}
        >
          <option value="">全部状态</option>
          <option value="apply">待审核</option>
          <option value="approved">已通过</option>
          <option value="active">营业中</option>
          <option value="suspended">已冻结</option>
          <option value="rejected">已拒绝</option>
        </select>
        <input
          aria-label="搜索店铺名或 slug"
          maxLength={128}
          className="min-w-[220px] rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
          placeholder="店铺名 / slug"
          value={keyword}
          onChange={(e) => { setKeyword(e.target.value); setPage(1); }}
        />
        <Button variant="ghost" onClick={() => refetch()}>刷新</Button>
      </div>
      <div className="mb-3 flex items-center gap-3 text-xs text-dim"><p>共 {data?.total ?? "—"} 家店铺 · 第 {data?.page ?? page} 页</p><Button variant="ghost" disabled={isLoading || isError || page <= 1} onClick={() => setPage(value => value - 1)}>上一页</Button><Button variant="ghost" disabled={isLoading || isError || !data || data.page * data.page_size >= data.total} onClick={() => setPage(value => value + 1)}>下一页</Button></div>

      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : isError ? (
        <QueryError error={error} onRetry={() => refetch()} label="店铺数据加载失败" />
      ) : shops.length === 0 ? (
        <EmptyState title="暂无店铺" hint="商家提交入驻申请后会出现在这里" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">店铺</th>
                <th className="px-4 py-3 text-left">租户</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">经营类型</th>
                <th className="px-4 py-3 text-left">抽成</th>
                <th className="px-4 py-3 text-left">申请时间</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {shops.map((s) => {
                const st = STATUS[s.status] ?? STATUS.apply;
                return (
                  <tr key={s.tenant_id} className="border-t border-border/60">
                    <td className="px-4 py-3">
                      <div className="font-medium">{s.store_name}</div>
                      <div className="text-xs text-dim">/{s.store_slug}</div>
                      <div className="text-xs text-dim">{s.contact_email || "—"}</div>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-dim">{s.tenant_id.slice(0, 8)}…</td>
                    <td className="px-4 py-3">
                      <span className={`rounded-full px-2 py-0.5 text-xs ${st.cls}`}>{st.l}</span>
                    </td>
                    <td className="px-4 py-3"><span className={s.commerce_kind === "self_operated" ? "text-accent" : "text-dim"}>{s.commerce_kind === "self_operated" ? "平台自营" : "普通商户"}</span></td>
                    <td className="px-4 py-3">
                      <button className="text-accent underline-offset-2 hover:underline" onClick={() => openRate(s)}>
                        {(s.commission_rate_bps / 100).toFixed(2)}%
                      </button>
                    </td>
                    <td className="px-4 py-3 text-xs text-dim">{new Date(s.created_at).toLocaleDateString()}</td>
                    <td className="px-4 py-3">
                      <span className="row-actions">
                        <div className="flex flex-wrap gap-2">
                        {s.commerce_kind !== "self_operated" && (s.status === "apply" || s.status === "approved") && (
                          <button disabled={moderationPending} className="text-accent hover:underline disabled:opacity-50" onClick={() => approve.mutate(s)}>通过开店</button>
                        )}
                        {s.commerce_kind !== "self_operated" && (s.status === "apply" || s.status === "approved") && (
                          <button disabled={moderationPending} className="text-err hover:underline disabled:opacity-50" onClick={() => { if (confirm(`拒绝入驻「${s.store_name}」？`)) reject.mutate(s); }}>拒绝</button>
                        )}
                        {s.status === "active" && s.commerce_kind !== "self_operated" && (
                          <button disabled={moderationPending} className="text-err hover:underline disabled:opacity-50" onClick={() => { if (confirm(`冻结店铺「${s.store_name}」？商品将前台不可见`)) suspend.mutate(s); }}>冻结</button>
                        )}
                        {s.status === "suspended" && s.commerce_kind !== "self_operated" && (
                          <button disabled={moderationPending} className="text-ok hover:underline disabled:opacity-50" onClick={() => resume.mutate(s)}>解冻</button>
                        )}
                        {s.store_slug === "platform" && <span className="text-xs text-dim">平台自营</span>}
                        <button className="text-accent hover:underline" onClick={() => setAuditFor(s)}>店铺审计</button>
                      </div>
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {creating && (
        <div className="fixed inset-0 z-30 bg-black/40" onClick={() => setCreating(false)}>
          <div role="dialog" aria-modal="true" aria-labelledby="create-self-store-title" className="absolute inset-y-0 right-0 flex w-full max-w-md flex-col border-l border-border bg-panel shadow-2xl" onClick={(event) => event.stopPropagation()}>
            <header className="flex items-center justify-between border-b border-border px-6 py-4"><div><h3 id="create-self-store-title" className="font-semibold">新建自营商城</h3><p className="mt-1 text-xs text-dim">先创建 Commerce 身份租户与首位经营账号，再登记 Catalog 自营店铺。</p></div><button aria-label="关闭" onClick={() => setCreating(false)}>×</button></header>
            <div className="space-y-4 overflow-y-auto p-6">
              <label className="block text-sm"><span className="mb-1 block text-dim">商城名称</span><input autoFocus maxLength={128} className="w-full rounded-md border border-border bg-bg px-3 py-2" value={createForm.name} onChange={event => setCreateForm({ ...createForm, name: event.target.value })}/></label>
              <label className="block text-sm"><span className="mb-1 block text-dim">商城标识</span><input maxLength={64} className="w-full rounded-md border border-border bg-bg px-3 py-2 font-mono" placeholder="例如 map-outlet" value={createForm.slug} onChange={event => setCreateForm({ ...createForm, slug: event.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "") })}/><span className="mt-1 block text-xs text-dim">3–64 位小写字母、数字或连字符，首尾必须是字母或数字。创建后作为租户和店铺标识。</span></label>
              <label className="block text-sm"><span className="mb-1 block text-dim">首位经营账号</span><select className="w-full rounded-md border border-border bg-bg px-3 py-2" value={createForm.operator_user_id} onChange={event => setCreateForm({ ...createForm, operator_user_id: event.target.value })}><option value="">请选择非平台管理员账号</option>{operatorCandidates.map(user => <option key={user.id} value={user.id}>{user.email || user.display_name || user.id}</option>)}</select></label>
              {usersQuery.isError && <QueryError error={usersQuery.error} onRetry={() => usersQuery.refetch()} label="账号列表加载失败" />}
              {err && <p role="alert" className="text-sm text-err">{err}</p>}
              <div className="flex justify-end gap-2 pt-2"><Button variant="ghost" onClick={() => setCreating(false)}>取消</Button><Button disabled={createSelfStore.isPending || createForm.name.trim().length < 2 || !/^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$/.test(createForm.slug) || !createForm.operator_user_id} onClick={() => createSelfStore.mutate()}>{createSelfStore.isPending ? "创建中…" : "创建商城"}</Button></div>
            </div>
          </div>
        </div>
      )}

      {operatorsFor && (
        <div className="fixed inset-0 z-30 bg-black/40" onClick={() => setOperatorsFor(null)}>
          <div role="dialog" aria-modal="true" aria-labelledby="self-operators-title" className="absolute inset-y-0 right-0 flex w-full max-w-md flex-col border-l border-border bg-panel shadow-2xl" onClick={(event) => event.stopPropagation()}>
            <header className="flex items-center justify-between border-b border-border px-6 py-4"><div><h3 id="self-operators-title" className="font-semibold">经营账号 · {operatorsFor.name}</h3><p className="mt-1 text-xs text-dim">授权后，该账号可在 ERP 中切换到这家自营租户。</p></div><button aria-label="关闭" onClick={() => setOperatorsFor(null)}>×</button></header>
            <div className="min-h-0 flex-1 overflow-y-auto p-6">
              {err && <p role="alert" className="mb-3 text-sm text-err">{err}</p>}
              {usersQuery.isLoading ? <div className="flex justify-center py-8"><Spinner/></div> : usersQuery.isError ? <QueryError error={usersQuery.error} onRetry={() => usersQuery.refetch()} label="账号列表加载失败"/> : <ul className="divide-y divide-border">{operatorCandidates.map(user => {
                const member = user.tenants.find(tenant => tenant.id === operatorsFor.id);
                return <li key={user.id} className="flex items-center justify-between gap-3 py-3"><div className="min-w-0"><p className="truncate text-sm font-medium">{user.email || user.display_name || user.id}</p><p className="mt-1 text-xs text-dim">{member ? `已授权 · ${member.role}` : "未授权"}</p></div><Button variant="ghost" disabled={changeOperator.isPending} onClick={() => changeOperator.mutate({ userId: user.id, grant: !member })}>{member ? "移除" : "授权"}</Button></li>;
              })}{!operatorCandidates.length && <li className="py-6 text-center text-sm text-dim">没有可授权的经营账号</li>}</ul>}
            </div>
          </div>
        </div>
      )}

      {editing && (
        <div className="fixed inset-0 z-30 animate-fade-in bg-black/40" onClick={() => setEditing(null)}>
          <div role="dialog" aria-modal="true" aria-label="平台抽成" className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-sm" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">平台抽成 · {editing.store_name}</h3>
              <button onClick={() => setEditing(null)} className="flex h-7 w-7 items-center justify-center rounded-full text-dim transition-colors hover:bg-surface hover:text-text" title="关闭">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <p className="mb-3 text-xs text-dim">按订单实付金额收取的佣金比例</p>
              {err && <p role="alert" className="mb-3 text-sm text-err">{err}</p>}
              <div className="flex items-center gap-2">
                <input
                  className="w-full rounded-md border border-border bg-white px-3 py-1.5 text-sm outline-none focus:border-accent"
                  aria-label="平台抽成百分比" type="number" min="0" max="100" step="0.01" value={rate}
                  onChange={(e) => setRate(e.target.value)}
                />
                <span className="text-sm text-dim">%</span>
              </div>
              <div className="mt-4 flex justify-end gap-2">
                <Button variant="ghost" onClick={() => setEditing(null)}>取消</Button>
                <Button disabled={saveRate.isPending || !rate.trim() || !Number.isFinite(Number(rate)) || Number(rate) < 0 || Number(rate) > 100 || (editing.commerce_kind === "self_operated" && Number(rate) !== 0)} onClick={() => saveRate.mutate()}>保存</Button>
              </div>
            </div>
          </div>
        </div>
      )}
      {auditFor && <section aria-label="店铺审计" className="mt-4 rounded-lg border border-border p-4">
        <div className="flex items-center justify-between"><h3 className="font-semibold">店铺审计 · {auditFor.store_name}</h3><Button variant="ghost" onClick={() => setAuditFor(null)}>关闭审计</Button></div>
        {shopAudit.isLoading ? <Spinner /> : shopAudit.isError ? <QueryError error={shopAudit.error} onRetry={() => shopAudit.refetch()} label="店铺审计加载失败" /> : <ul className="divide-y divide-border">{shopAudit.data?.events.map(event => <li key={event.id} className="py-3 text-sm"><p>{new Date(event.created_at).toLocaleString()} · {event.action} · {event.actor_kind}: {event.actor_id}</p><details className="mt-2"><summary className="cursor-pointer text-accent">变更详情</summary><pre className="mt-2 overflow-auto text-xs">{JSON.stringify({ before: event.before, after: event.after }, null, 2)}</pre></details></li>)}</ul>}
      </section>}
    </div>
  );
}
