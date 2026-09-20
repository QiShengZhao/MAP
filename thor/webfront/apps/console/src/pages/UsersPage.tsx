import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, Card, Spinner, useAuth } from "@thor/shared";

interface UserRow {
  id: string;
  email: string;
  phone: string;
  display_name: string;
  is_platform_admin: boolean;
  disabled: boolean;
  disabled_at: string | null;
  tenants: Array<{ id: string; role: string; name: string }>;
  created_at: string;
}

export function UsersPage() {
  const { api } = useAuth();
  const qc = useQueryClient();

  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["platform-users"],
    queryFn: () => api.get<UserRow[]>("/v1/platform/users"),
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["platform-users"] });
  }
  function onErr(e: unknown) {
    console.error(e);
  }

  const togglePlatform = useMutation({
    mutationFn: ({ id, value }: { id: string; value: boolean }) =>
      api.put<{ ok: boolean }>(`/v1/platform/users/${id}/platform-admin`, {
        grant: value,
      }),
    onSuccess: invalidate,
    onError: onErr,
  });

  const toggleDisabled = useMutation({
    mutationFn: ({ id, value }: { id: string; value: boolean }) =>
      value
        ? api.post<{ ok: boolean }>(`/v1/platform/users/${id}/disable`, {})
        : api.post<{ ok: boolean }>(`/v1/platform/users/${id}/enable`, {}),
    onSuccess: invalidate,
    onError: onErr,
  });

  const users = data ?? [];

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-6">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold">用户管理</h2>
        <Button variant="ghost" onClick={() => refetch()}>刷新</Button>
      </div>

      {error instanceof ApiClientError && (
        <p className="text-sm text-err">{error.message}</p>
      )}

      <Card>
        {isLoading ? (
          <div className="flex justify-center py-10"><Spinner /></div>
        ) : (
          <div className="overflow-hidden rounded-lg border border-border">
            <table className="w-full text-sm">
              <thead className="bg-panel text-dim">
                <tr>
                  <th className="px-4 py-3 text-left">用户</th>
                  <th className="px-4 py-3 text-left">平台账号</th>
                  <th className="px-4 py-3 text-left">状态</th>
                  <th className="px-4 py-3 text-left">租户</th>
                  <th className="px-4 py-3 text-left">注册时间</th>
                  <th className="px-4 py-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {users.map((u) => (
                  <tr key={u.id} className="border-t border-border">
                    <td className="px-4 py-3">
                      <p className="font-medium">{u.display_name || "—"}</p>
                      <p className="text-xs text-dim">{u.email || u.phone}</p>
                    </td>
                    <td className="px-4 py-3">
                      <label className="inline-flex items-center gap-2">
                        <input
                          type="checkbox"
                          checked={u.is_platform_admin}
                          disabled={togglePlatform.isPending}
                          onChange={(e) =>
                            togglePlatform.mutate({ id: u.id, value: e.target.checked })
                          }
                        />
                        <span className={u.is_platform_admin ? "text-accent" : "text-dim"}>
                          {u.is_platform_admin ? "已授权" : "普通"}
                        </span>
                      </label>
                    </td>
                    <td className="px-4 py-3">
                      <span className={u.disabled ? "text-err" : "text-ok"}>
                        {u.disabled ? "已禁用" : "正常"}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-dim">
                      {u.tenants.map((t) => t.name || t.role).join(", ") || "—"}
                    </td>
                    <td className="px-4 py-3 text-dim">
                      {u.created_at ? new Date(u.created_at).toLocaleString() : "—"}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <Button
                        variant="ghost"
                        onClick={() => toggleDisabled.mutate({ id: u.id, value: !u.disabled })}
                        disabled={toggleDisabled.isPending}
                      >
                        {u.disabled ? "启用" : "禁用"}
                      </Button>
                    </td>
                  </tr>
                ))}
                {users.length === 0 && (
                  <tr><td colSpan={6} className="px-4 py-8 text-center text-dim">暂无用户</td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
