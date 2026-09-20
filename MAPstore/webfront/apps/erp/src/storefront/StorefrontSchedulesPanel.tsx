import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { storefrontEditorApi, type ErpClient, type ScheduleStatus } from "./api";

const labels: Record<ScheduleStatus, string> = {
  scheduled: "等待执行", executed: "已执行", conflict: "未执行：状态冲突", cancelled: "已取消",
};
const time = (value: string | null) => value ? new Date(value).toLocaleString() : "";

export function StorefrontSchedulesPanel({ api, pageId, refreshKey = 0 }: {
  api: ErpClient; pageId: string; refreshKey?: string | number;
}) {
  const client = useQueryClient();
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState<ScheduleStatus | "">("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  useEffect(() => { setOffset(0); setError(""); setNotice(""); }, [pageId]);
  const query = useQuery({
    queryKey: ["erp", "storefront-schedules", pageId, status, offset, refreshKey],
    queryFn: () => storefrontEditorApi.schedules(api, pageId, { status, offset, limit: 10 }),
    enabled: !!pageId, retry: false, refetchInterval: 15000,
  });
  const cancel = useMutation({
    mutationFn: ({ page, id }: { page: string; id: string }) => storefrontEditorApi.cancelSchedule(api, page, id),
    onSuccess: async (result, variables) => {
      await client.invalidateQueries({ queryKey: ["erp", "storefront-schedules", variables.page] });
      await client.invalidateQueries({ queryKey: ["erp", "storefront-publication-log", variables.page] });
      if (variables.page === pageId) {
        setError(""); setNotice(`已取消 ${result.cancelled_schedule_ids.length} 项任务，当前发布页面保持不变。`);
      }
    },
    onError: async (reason, variables) => {
      if (variables.page === pageId) setError(reason instanceof Error ? reason.message : "取消失败，请刷新任务状态。");
      await client.invalidateQueries({ queryKey: ["erp", "storefront-schedules", variables.page] });
    },
  });
  if (!pageId) return null;
  return <section aria-label="发布排期" className="space-y-3 rounded-xl border p-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="font-semibold">发布排期</h2>
      <div className="flex gap-2">
        <select aria-label="筛选排期状态" className="rounded border p-2" value={status}
          onChange={(event) => { setStatus(event.target.value as ScheduleStatus | ""); setOffset(0); }}>
          <option value="">全部状态</option>
          {Object.entries(labels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        <Button type="button" disabled={query.isFetching} onClick={() => void query.refetch()}>刷新</Button>
      </div>
    </div>
    <p className="text-sm text-slate-600">取消只停止待执行任务，不撤销已发布内容。取消活动发布会同时取消明确关联的结束恢复任务。</p>
    {notice && <p role="status">{notice}</p>}
    {(error || query.error) && <p role="alert" className="text-red-700">{error || (query.error instanceof Error ? query.error.message : "加载排期失败")}</p>}
    {query.isLoading && <p role="status">正在加载排期…</p>}
    {query.data?.schedules.length === 0 && <p>此筛选下暂无排期。</p>}
    <ul className="space-y-3">
      {query.data?.schedules.map((row) => <li key={row.schedule_id} className="rounded border p-3 space-y-2">
        <div className="flex flex-wrap justify-between gap-2">
          <strong>{row.relationship === "restore" ? "结束恢复" : "发布"} · 版本 {row.release_revision}</strong>
          <span>{labels[row.status]}</span>
        </div>
        <p className="text-sm">计划时间：{time(row.publish_at)} · 执行前要求当前版本为 {row.expected_published_revision}</p>
        {row.relationship === "unlinked" && <p className="text-sm">独立或历史未关联任务；不会自动关联其他恢复任务。</p>}
        {row.parent_schedule_id && <p className="text-sm break-all">关联发布任务：{row.parent_schedule_id}</p>}
        {!!row.restore_schedule_ids.length && <p className="text-sm">关联恢复任务 {row.restore_schedule_ids.length} 项</p>}
        {row.conflict_reason && <p role="status" className="text-sm text-amber-800">{row.conflict_reason}</p>}
        {row.executed_at && <p className="text-sm">处理时间：{time(row.executed_at)}；后续人工发布可能已替换此版本。</p>}
        {row.cancelled_at && <p className="text-sm break-all">取消时间：{time(row.cancelled_at)} · 操作人：{row.cancelled_by}</p>}
        <p className="text-xs text-slate-500 break-all">创建时间：{time(row.created_at)} · 创建人：{row.created_by}</p>
        {row.can_cancel && <Button type="button" disabled={cancel.isPending} onClick={() => {
          if (window.confirm(row.restore_schedule_ids.length ? "取消此发布排期及关联的结束恢复？当前发布内容不会改变。" : "取消此排期？当前发布内容不会改变。")) {
            setError(""); setNotice(""); cancel.mutate({ page: pageId, id: row.schedule_id });
          }
        }}>取消排期</Button>}
      </li>)}
    </ul>
    <div className="flex items-center gap-3 text-sm">
      <Button type="button" disabled={offset === 0 || query.isFetching} onClick={() => setOffset(Math.max(0, offset - 10))}>上一页</Button>
      <span>共 {query.data?.total ?? 0} 项</span>
      <Button type="button" disabled={!query.data || offset + 10 >= query.data.total || query.isFetching} onClick={() => setOffset(offset + 10)}>下一页</Button>
    </div>
  </section>;
}
