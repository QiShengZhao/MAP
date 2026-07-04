import { useQuery } from "@tanstack/react-query";
import { useAuth, type Artifact } from "@map/shared";

function Section({ title, dot, children }: { title: string; dot: string; children: React.ReactNode }) {
  return (
    <section className="border-b border-border px-3 py-3">
      <h3 className="mb-2 flex items-center gap-1.5 text-xs uppercase tracking-wide text-dim">
        <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
        {title}
      </h3>
      {children}
    </section>
  );
}

export function SidePanel({ runId }: { runId: string | null }) {
  const { user } = useAuth();

  const budget = useQuery({ queryKey: ["budget"], queryFn: () => user.budget(), refetchInterval: 15_000 });
  const artifacts = useQuery({
    queryKey: ["artifacts", runId],
    queryFn: () => user.listArtifacts(runId ? { run_id: runId } : undefined),
    refetchInterval: runId ? 8_000 : false,
  });
  const approvals = useQuery({
    queryKey: ["approvals"],
    queryFn: () => user.listApprovals(),
    refetchInterval: 10_000,
  });

  async function download(a: Artifact) {
    const { url } = await user.artifactDownload(a.id);
    window.open(url, "_blank");
  }

  return (
    <aside className="w-[300px] shrink-0 overflow-y-auto border-l border-border bg-panel">
      <Section title="用量与预算" dot="bg-accent">
        {budget.data ? (
          <div className="space-y-1 text-sm">
            <div className="flex justify-between">
              <span className="text-dim">已用</span>
              <span>${(budget.data.used_usd ?? 0).toFixed(3)}</span>
            </div>
            {budget.data.limit_usd != null && (
              <div className="flex justify-between">
                <span className="text-dim">上限</span>
                <span>${budget.data.limit_usd.toFixed(2)}</span>
              </div>
            )}
            {budget.data.limit_usd != null && (
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface">
                <div
                  className="h-full bg-accent"
                  style={{
                    width: `${Math.min(100, ((budget.data.used_usd ?? 0) / (budget.data.limit_usd || 1)) * 100)}%`,
                  }}
                />
              </div>
            )}
          </div>
        ) : (
          <p className="text-xs text-dim">暂无数据</p>
        )}
      </Section>

      <Section title="产物" dot="bg-purple">
        {artifacts.data?.length ? (
          <ul className="space-y-1">
            {artifacts.data.map((a) => (
              <li key={a.id}>
                <button
                  onClick={() => download(a)}
                  className="w-full truncate rounded-md px-2 py-1 text-left text-sm text-accent hover:bg-surface"
                >
                  ↓ {a.name}
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-dim">暂无产物</p>
        )}
      </Section>

      <Section title="待审批" dot="bg-warn">
        {approvals.data?.length ? (
          <ul className="space-y-2">
            {approvals.data.map((a) => (
              <li key={a.id} className="rounded-md border border-border p-2 text-xs">
                <div className="text-warn">{a.tool}</div>
                <div className="mt-1 text-dim">审批由管理员在后台处理</div>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-dim">无待审批项</p>
        )}
      </Section>
    </aside>
  );
}
