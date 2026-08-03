import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  EmptyState,
  Spinner,
  useAuth,
  type Role,
} from "@map/shared";

const ROLES: Role[] = ["owner", "admin", "member"];

export function MembersPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");

  const { data, isLoading } = useQuery({
    queryKey: ["members"],
    queryFn: () => admin.listMembers(),
  });

  const setRole = useMutation({
    mutationFn: ({ memberId, role }: { memberId: string; role: Role }) =>
      admin.setMemberRole(memberId, role),
    onSuccess: () => {
      setErr("");
      qc.invalidateQueries({ queryKey: ["members"] });
    },
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "更新失败"),
  });

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-6">
      <h2 className="mb-4 text-lg font-semibold">成员</h2>

      {err && <p className="mb-3 text-sm text-err">{err}</p>}

      {isLoading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : data?.length ? (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-3 py-2 text-left font-normal">邮箱</th>
                <th className="px-3 py-2 text-left font-normal">角色</th>
              </tr>
            </thead>
            <tbody>
              {data.map((m) => (
                <tr key={m.user_id} className="border-t border-border">
                  <td className="px-3 py-2">{m.email}</td>
                  <td className="px-3 py-2">
                    {m.role === "owner" ? (
                      <span className="text-dim">所有者（owner）</span>
                    ) : (
                      <select
                        value={m.role}
                        disabled={setRole.isPending}
                        onChange={(e) =>
                          setRole.mutate({ memberId: m.user_id, role: e.target.value as Role })
                        }
                        className="rounded-md border border-border bg-panel px-2 py-1 text-sm text-text outline-none focus:border-accent"
                      >
                        {ROLES.map((r) => (
                          <option key={r} value={r}>
                            {r}
                          </option>
                        ))}
                      </select>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="还没有成员" />
      )}
    </div>
  );
}
