import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { storefrontEditorApi, type ErpClient, type StorefrontRelease } from "./api";

const at = (value: string | null | undefined) => value ? new Date(value).toLocaleString() : "时间未记录";
const actor = (id: string | null, type: "user" | "system") => type === "system" ? "系统排程" : id || "操作人未记录";

export function StorefrontReleaseDiffPanel({ api, pageId, releases, publishedRevision }: {
  api: ErpClient; pageId: string; releases: StorefrontRelease[]; publishedRevision: number | null;
}) {
  const [revision, setRevision] = useState<number | null>(null);
  const [baseRevision, setBaseRevision] = useState<number | undefined>();
  const preferredBaseRevision = publishedRevision !== null && publishedRevision !== releases[0]?.revision ? publishedRevision : undefined;
  useEffect(() => { setRevision(releases[0]?.revision ?? null); setBaseRevision(preferredBaseRevision); }, [pageId, releases[0]?.revision, preferredBaseRevision]);
  const diff = useQuery({
    queryKey: ["erp", "storefront-release-diff", pageId, revision, baseRevision],
    queryFn: () => storefrontEditorApi.releaseDiff(api, pageId, revision!, baseRevision),
    enabled: !!pageId && revision !== null,
    retry: false,
  });
  const log = useQuery({ queryKey: ["erp", "storefront-publication-log", pageId], queryFn: () => storefrontEditorApi.publicationLog(api, pageId), enabled: !!pageId, retry: false });
  if (!releases.length) return <section className="space-y-2 rounded-xl border border-border bg-panel p-4" aria-label="版本差异与发布日志"><h2 className="font-semibold">版本差异与发布日志</h2><p className="text-sm text-dim">首次发布后会在这里显示不可变版本的内容差异和操作记录。</p></section>;
  return <section className="space-y-4 rounded-xl border border-border bg-panel p-4" aria-label="版本差异与发布日志">
    <div><h2 className="font-semibold">版本差异与发布日志</h2><p className="mt-1 text-sm text-dim">差异仅比较已冻结的发布版本；草稿不会作为比较来源。当前线上版本：{publishedRevision ?? "尚未发布"}。</p></div>
    <div className="grid gap-2 xl:grid-cols-2"><label className="text-sm">目标版本<select aria-label="目标版本" className="mt-1 w-full rounded border border-border bg-canvas p-2" value={revision ?? ""} onChange={(event) => { const next = Number(event.target.value); setRevision(next); setBaseRevision(publishedRevision !== null && publishedRevision !== next ? publishedRevision : undefined); }}>{releases.map((release) => <option key={release.revision} value={release.revision}>版本 {release.revision}{release.revision === publishedRevision ? " · 当前线上" : ""} · {release.kind || "publish"} · {release.published_by || "操作人未记录"}</option>)}</select></label><label className="text-sm">比较基线<select aria-label="比较基线" className="mt-1 w-full rounded border border-border bg-canvas p-2" value={baseRevision ?? ""} onChange={(event) => setBaseRevision(event.target.value ? Number(event.target.value) : undefined)}><option value="">上一不可变版本（默认）</option>{releases.filter((release) => release.revision !== revision).map((release) => <option key={release.revision} value={release.revision}>版本 {release.revision}{release.revision === publishedRevision ? " · 当前线上" : ""}</option>)}</select></label></div>
    {diff.isLoading && <p role="status" className="text-sm text-dim">正在计算版本差异…</p>}
    {diff.isError && <p role="alert" className="text-sm text-err">无法读取版本差异。请刷新后重试。</p>}
    {diff.data && <div className="space-y-3 rounded-lg bg-surface p-3 text-sm"><p>版本 {diff.data.release.revision} 由 <span className="font-medium">{diff.data.release.published_by || "操作人未记录"}</span> 于 {at(diff.data.release.published_at)} 创建；比较基线为版本 {diff.data.base_release.revision}。</p><div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-dim"><span>新增模块 {diff.data.summary.modules_added}</span><span>移除模块 {diff.data.summary.modules_removed}</span><span>修改模块 {diff.data.summary.modules_changed}</span><span>调整顺序 {diff.data.summary.modules_reordered}</span>{diff.data.summary.template_changed && <span>模板已变更</span>}</div>{diff.data.changes.length ? <ul className="space-y-1 border-t border-border pt-2">{diff.data.changes.map((change, index) => <li key={`${change.kind}-${change.module_id || "template"}-${change.field || index}`}>{change.message}{change.before !== undefined && <span className="text-dim">：{change.before} → {change.after}</span>}</li>)}</ul> : <p className="border-t border-border pt-2 text-dim">两个不可变版本的布局内容相同。</p>}</div>}
    <div className="border-t border-border pt-3"><h3 className="font-medium">发布日志</h3>{log.isLoading && <p role="status" className="mt-2 text-sm text-dim">正在读取发布日志…</p>}{log.isError && <p role="alert" className="mt-2 text-sm text-err">无法读取发布日志。请刷新后重试。</p>}{log.data?.events.length === 0 && <p className="mt-2 text-sm text-dim">暂无发布事件。</p>}<ul className="mt-2 space-y-2 text-sm">{log.data?.events.map((event, index) => <li key={`${event.event_type}-${event.schedule_id || event.release_revision || index}`} className="rounded border border-border p-2"><p>{event.message}</p><p className="mt-1 text-xs text-dim">{at(event.occurred_at)} · {event.actor_type === "system" ? "执行方：系统排程" : `操作人：${actor(event.actor_id, event.actor_type)}`}</p></li>)}</ul></div>
  </section>;
}
