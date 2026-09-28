import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, Spinner } from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import { commerceManagementApi } from "../commerceManagementApi";
import { QueryError } from "../components/QueryError";

export function CommerceUsersPage() {
  const { api, isPlatformAdmin } = useCommerceAuth();
  const owner = commerceManagementApi(api);
  const qc = useQueryClient();
  const [error, setError] = useState("");
  const users = useQuery({ queryKey: ["commerce-users"], queryFn: () => owner.users(), enabled: isPlatformAdmin });
  const audit = useQuery({ queryKey: ["commerce-identity-audit"], queryFn: () => owner.identityAudit(), enabled: isPlatformAdmin });
  const onSuccess = () => { setError(""); void qc.invalidateQueries({ queryKey: ["commerce-users"] }); void qc.invalidateQueries({ queryKey: ["commerce-identity-audit"] }); };
  const onError = (failure: unknown) => setError(failure instanceof ApiClientError ? failure.message : "操作失败，请重试");
  const grant = useMutation({ mutationFn: ({ id, value }: { id: string; value: boolean }) => owner.setCommerceAdmin(id, value), onSuccess, onError });
  const disable = useMutation({ mutationFn: ({ id, value }: { id: string; value: boolean }) => owner.setDisabled(id, value), onSuccess, onError });
  if (!isPlatformAdmin) return <p role="alert" className="p-6">仅 Commerce 管理员可管理 Commerce 用户。</p>;
  return <div className="space-y-4 p-6">
    <header className="flex justify-between gap-4"><div><h2 className="text-lg font-semibold">Commerce 用户</h2><p className="mt-1 text-sm text-dim">仅管理 Commerce 身份；管理员与店铺经营账号分离。最多加载 500 个账号。</p></div><Button variant="ghost" disabled={users.isFetching} onClick={() => users.refetch()}>刷新</Button></header>
    {error && <p role="alert" className="text-sm text-err">{error}</p>}
    {users.isLoading ? <Spinner /> : users.isError ? <QueryError error={users.error} onRetry={() => users.refetch()} label="Commerce 用户加载失败" />
      : <table className="w-full text-left text-sm"><thead><tr><th className="py-3">账号</th><th>Commerce 管理员</th><th>状态</th><th>Commerce 租户</th><th>操作</th></tr></thead><tbody>
        {users.data?.map(user => <tr key={user.id} className="border-t border-border"><td className="py-3">{user.email || user.display_name || user.id}</td>
          <td><label className="flex items-center gap-2"><input type="checkbox" aria-label={`${user.email || user.id} Commerce 管理员`} checked={user.is_commerce_admin} disabled={grant.isPending || user.disabled} onChange={event => { if (window.confirm(`${event.target.checked ? "授予" : "撤销"}该账号的 Commerce 管理权限？`)) grant.mutate({ id: user.id, value: event.target.checked }); }} />{user.is_commerce_admin ? "已授权" : "未授权"}</label></td>
          <td>{user.disabled ? "已禁用" : "正常"}</td><td>{user.tenants.map(tenant => `${tenant.name || tenant.id} · ${tenant.role}`).join(", ") || "—"}</td>
          <td><Button variant="ghost" disabled={disable.isPending} onClick={() => { if (window.confirm(`${user.disabled ? "启用" : "禁用"}该 Commerce 账号？`)) disable.mutate({ id: user.id, value: !user.disabled }); }}>{user.disabled ? "启用" : "禁用"}</Button></td>
        </tr>)}{users.data?.length === 0 && <tr><td colSpan={5} className="py-8 text-center text-dim">暂无 Commerce 用户</td></tr>}
      </tbody></table>}
    <section aria-label="Commerce 身份审计" className="rounded-lg border border-border p-4"><h3 className="mb-3 font-semibold">Commerce 身份管理审计 · 最近 200 条</h3>
      {audit.isLoading ? <Spinner /> : audit.isError ? <QueryError error={audit.error} onRetry={() => audit.refetch()} label="身份审计加载失败" /> : <ul className="divide-y divide-border">{audit.data?.map(event => <li key={event.id} className="py-3 text-sm"><p>{new Date(event.created_at).toLocaleString()} · {event.action} · {event.actor_user_id}</p><p className="mt-1 text-xs text-dim">资源：{event.resource_id} · 租户：{event.actor_tenant_id}</p><details><summary className="cursor-pointer text-accent">操作详情</summary><pre className="overflow-auto text-xs">{JSON.stringify(event.details, null, 2)}</pre></details></li>)}</ul>}
    </section>
  </div>;
}
