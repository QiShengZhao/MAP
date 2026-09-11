import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Card, EmptyState, Spinner, useAuth } from "@thor/shared";

export function PlaybooksPage() {
  const { admin } = useAuth();
  const versionsQ = useQuery({
    queryKey: ["rsi-playbooks"],
    queryFn: () => admin.rsiPlaybooks({ limit: 200 }),
  });
  const jobsQ = useQuery({
    queryKey: ["rsi-jobs-for-playbooks"],
    queryFn: () => admin.rsiJobs({ limit: 200 }),
  });
  const pending = useMemo(
    () => (jobsQ.data?.jobs ?? []).flatMap((job) =>
      job.candidates
        .filter((candidate) => !candidate.applied && candidate.status !== "failed")
        .map((candidate) => ({ ...candidate, job }))),
    [jobsQ.data],
  );
  const versions = versionsQ.data?.playbooks ?? [];
  const [selectedId, setSelectedId] = useState<string>();
  const selected = versions.find((row) => row.id === selectedId) ?? versions[0];
  const previous = selected && versions
    .filter((row) => row.playbook_id === selected.playbook_id && row.version < selected.version)
    .sort((a, b) => b.version - a.version)[0];
  const diff = selected ? diffSnapshots(previous?.content_snapshot, selected.content_snapshot) : [];

  return (
    <div className="mx-auto max-w-7xl overflow-y-auto p-6">
      <div className="mb-6">
        <h2 className="text-lg font-semibold">Playbooks</h2>
        <p className="mt-1 text-sm text-dim">
          剧本版本、版本变更摘要与优化提案审批队列。页面只读，审批仍由后端 gate 与审计链完成。
        </p>
      </div>

      <div className="grid gap-4 lg:grid-cols-[1.35fr_1fr]">
        <Card className="overflow-hidden p-0">
          <div className="border-b border-border px-4 py-3 font-medium">版本历史</div>
          {versionsQ.isLoading ? <div className="p-6"><Spinner /></div> :
            versions.length ? (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead><tr>
                    <th className="px-4 py-3 text-left">playbook</th>
                    <th className="px-4 py-3 text-left">版本</th>
                    <th className="px-4 py-3 text-left">变更原因</th>
                    <th className="px-4 py-3 text-left">创建人</th>
                    <th className="px-4 py-3 text-left">时间</th>
                  </tr></thead>
                  <tbody>
                    {versions.map((row) => (
                      <tr key={row.id}
                        className={`cursor-pointer border-t border-border ${selected?.id === row.id ? "bg-surface" : ""}`}
                        onClick={() => setSelectedId(row.id)}>
                        <td className="px-4 py-3 font-medium text-accent">{row.playbook_id}</td>
                        <td className="px-4 py-3 tnum">v{row.version}</td>
                        <td className="max-w-[240px] px-4 py-3 text-dim">{row.change_reason || "—"}</td>
                        <td className="px-4 py-3 text-dim">{row.created_by || "—"}</td>
                        <td className="px-4 py-3 text-dim">{formatDate(row.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <EmptyState title="暂无剧本版本" hint="后端 playbooks Authority 有数据后会显示在这里。" />}
        </Card>

        <Card className="overflow-hidden p-0">
          <div className="border-b border-border px-4 py-3 font-medium">
            版本 diff {selected ? `${selected.playbook_id} v${previous?.version ?? "—"} → v${selected.version}` : ""}
          </div>
          {selected ? diff.length ? (
            <div className="divide-y divide-border">
              {diff.map((change) => (
                <div key={change.path} className="px-4 py-3 text-xs">
                  <div className="font-medium text-accent">{change.path}</div>
                  <div className="mt-1 grid gap-1 sm:grid-cols-2">
                    <pre className="overflow-x-auto rounded bg-err/5 p-2 text-err">- {formatValue(change.before)}</pre>
                    <pre className="overflow-x-auto rounded bg-ok/5 p-2 text-ok">+ {formatValue(change.after)}</pre>
                  </div>
                </div>
              ))}
            </div>
          ) : <EmptyState title="没有可比较的字段变化" hint="当前版本没有前一个版本，或快照内容相同。" /> :
            <EmptyState title="选择一个版本" hint="版本 diff 来自 playbooks Authority 的相邻 content_snapshot。" />}
        </Card>

        <Card className="overflow-hidden p-0">
          <div className="border-b border-border px-4 py-3 font-medium">提案审批队列</div>
          {jobsQ.isLoading ? <div className="p-6"><Spinner /></div> : pending.length ? (
            <div className="divide-y divide-border">
              {pending.map(({ job, ...candidate }) => (
                <div key={`${job.id}:${candidate.id}`} className="px-4 py-3">
                  <div className="flex items-center justify-between gap-3">
                    <span className="truncate font-medium">{candidate.target}</span>
                    <span className="rounded-full border border-warn px-2 py-0.5 text-[11px] text-warn">待人审</span>
                  </div>
                  <div className="mt-1 text-xs text-dim">
                    {candidate.change_type} · {candidate.rsi_level} · job {job.id}
                  </div>
                  <div className="mt-1 text-xs text-dim">状态：{candidate.status}</div>
                  <a className="mt-2 inline-block text-xs text-accent underline" href="/eval">
                    打开 Eval Gate 审批入口 →
                  </a>
                </div>
              ))}
            </div>
          ) : <EmptyState title="暂无待审批提案" hint="未从 OptimizationJob 返回待审批候选。" />}
        </Card>
      </div>
    </div>
  );
}

function formatDate(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleString("zh-CN");
}

type DiffRow = { path: string; before: unknown; after: unknown };

function diffSnapshots(before: Record<string, unknown> | undefined,
                      after: Record<string, unknown>): DiffRow[] {
  const rows: DiffRow[] = [];
  const keys = new Set([...Object.keys(before ?? {}), ...Object.keys(after)]);
  for (const key of [...keys].sort()) {
    const previous = before?.[key];
    const current = after[key];
    if (JSON.stringify(previous) !== JSON.stringify(current)) {
      rows.push({ path: key, before: previous, after: current });
    }
  }
  return rows;
}

function formatValue(value: unknown) {
  return value === undefined ? "<missing>" : JSON.stringify(value, null, 2);
}
