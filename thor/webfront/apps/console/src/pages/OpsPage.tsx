import { useQuery } from "@tanstack/react-query";
import { Button, Card, Spinner, useAuth } from "@thor/shared";
import { CapacityChart, ResourceTrend } from "./OpsCharts";
import { QueryError } from "../components/QueryError";

interface ServerHealth {
  scope: string; hostname: string; cpu_count: number;
  load_avg: { "1m": number; "5m": number; "15m": number } | null;
  memory: { MemTotal: number; MemAvailable: number; SwapTotal: number; SwapFree: number } | null;
  cpu_percent: number | null; disk: { total: number; used: number; free: number } | null;
  uptime_seconds: number | null;
}
interface PipelineHealth {
  pipelines: Array<{ name: string; last_beat_at: number | null; age_seconds: number | null; stale: boolean; disabled: boolean; ok: boolean }>;
  unhealthy: number; disabled: number; healthy: number; status: string;
}
function gb(bytes?: number | null) { return bytes != null ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : "—"; }
function uptime(seconds?: number | null) {
  if (seconds == null) return "—";
  const days = Math.floor(seconds / 86400), hours = Math.floor((seconds % 86400) / 3600), minutes = Math.floor((seconds % 3600) / 60);
  return days > 0 ? `${days}d ${hours}h` : `${hours}h ${minutes}m`;
}
export function OpsPage() {
  const { api } = useAuth();
  const server = useQuery({ queryKey: ["ops", "server"], queryFn: () => api.get<ServerHealth>("/v1/platform/server-health"), refetchInterval: 15000 });
  const pipelines = useQuery({ queryKey: ["ops", "pipelines"], queryFn: () => api.get<PipelineHealth>("/v1/platform/observability/pipelines"), refetchInterval: 30000 });
  const s = server.data;
  const memUsed = s?.memory ? s.memory.MemTotal - s.memory.MemAvailable : undefined;
  const memPct = s?.memory?.MemTotal && memUsed != null ? Math.round(memUsed / s.memory.MemTotal * 100) : null;
  const diskPct = s?.disk?.total ? Math.round(s.disk.used / s.disk.total * 100) : null;
  const fetching = server.isFetching || pipelines.isFetching;
  const incomplete = server.isError || pipelines.isError;
  const pending = server.isPending || pipelines.isPending;
  const updated = Math.min(server.dataUpdatedAt, pipelines.dataUpdatedAt);
  const pressure = [s?.cpu_percent, memPct, diskPct].some(value => value != null && value >= 80);
  const critical = pipelines.data != null && pipelines.data.unhealthy > 0;
  const summary = incomplete ? "监测数据不完整" : pending ? "正在检查" : critical ? "管道需要处理" : pressure ? "资源偏高" : "本次检查未发现异常";
  return <div className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
    <header className="flex items-center justify-between gap-4">
      <div><h2 className="text-2xl font-semibold">Thor 平台运维</h2><p className="mt-2 text-sm text-dim">API 容器资源与 Thor 异步管道心跳</p><p role="status" className="mt-2 text-sm">{summary}</p></div>
      <div className="flex items-center gap-3"><div className="text-right text-xs text-dim"><p>资源 15 秒 · 管道 30 秒刷新</p><p>{updated ? `最近完整更新 ${new Date(updated).toLocaleTimeString()}` : "等待完整监测数据"}</p></div>
        <Button variant="ghost" disabled={fetching} onClick={() => { void server.refetch(); void pipelines.refetch(); }}>{fetching ? "刷新中…" : "刷新"}</Button></div>
    </header>
    {server.isError && <QueryError error={server.error} onRetry={() => server.refetch()} label="API 容器状态加载失败；已有数值为上次采样" />}
    <section aria-label="资源使用" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      <ResourceCard label="CPU 使用率" value={s?.cpu_percent} detail={`${s?.cpu_count ?? "—"} 核 · 当前采样`} />
      <ResourceCard label="内存使用率" value={memPct} detail={`已用 ${gb(memUsed)} / ${gb(s?.memory?.MemTotal)}`} />
      <ResourceCard label="磁盘使用率" value={diskPct} detail={`已用 ${gb(s?.disk?.used)} / ${gb(s?.disk?.total)}`} />
      <Card><p className="text-xs text-dim">运行时长</p><p className="tnum my-3 text-3xl font-semibold">{uptime(s?.uptime_seconds)}</p><p className="text-xs text-dim">系统 /proc/uptime · 非容器启动时长</p></Card>
    </section>
    <div className="grid items-start gap-5 xl:grid-cols-3">
      <div className="min-w-0 xl:col-span-2"><ResourceTrend at={server.dataUpdatedAt} cpu={s?.cpu_percent} memory={memPct} disk={diskPct} /></div>
      <Card><h3 className="mb-4 text-sm font-semibold">资源容量分布</h3><div className="space-y-3">
        <CapacityChart label="内存" total={s?.memory?.MemTotal} used={memUsed} free={s?.memory?.MemAvailable} />
        <CapacityChart label="磁盘 /" total={s?.disk?.total} used={s?.disk?.used} free={s?.disk?.free} />
      </div></Card>
    </div>
    <section aria-label="Thor 管道心跳" className="rounded-xl border border-border bg-panel p-5">
      <h3 className="mb-3 text-sm font-semibold">Thor 管道心跳</h3>
      {pipelines.isLoading ? <Spinner /> : pipelines.isError ? <QueryError error={pipelines.error} onRetry={() => pipelines.refetch()} label="Thor 管道心跳加载失败" />
        : <><p className="mb-3 text-xs text-dim">正常 {pipelines.data?.healthy ?? "—"} · 失联 {pipelines.data?.unhealthy ?? "—"} · 已关闭 {pipelines.data?.disabled ?? "—"}</p>
          <table className="w-full text-left text-sm"><thead><tr><th className="py-2">管道</th><th>状态</th><th>最近心跳 / 距今</th></tr></thead><tbody>
            {pipelines.data?.pipelines.map(pipe => <tr key={pipe.name} className="border-t border-border"><td className="py-3">{pipe.name}</td>
              <td className={pipe.disabled ? "text-dim" : pipe.stale ? "text-err" : "text-ok"}>{pipe.disabled ? "已关闭" : pipe.stale ? "失联" : "正常"}</td>
              <td>{pipe.last_beat_at == null ? "未收到心跳" : new Date(pipe.last_beat_at * 1000).toLocaleString()} / {pipe.age_seconds == null ? "—" : `${pipe.age_seconds} 秒`}</td></tr>)}
            {pipelines.data?.pipelines.length === 0 && <tr><td colSpan={3} className="py-6 text-center text-dim">暂无管道检查结果</td></tr>}
          </tbody></table></>}
    </section>
    <Card><h3 className="text-sm font-semibold">Platform API 容器</h3>
      <p className="mt-2 break-all font-mono text-sm">{s?.hostname ?? "—"}</p>
      <p className="mt-2 text-sm">系统平均负载：{(["1m", "5m", "15m"] as const).map(period => `${period}: ${s?.load_avg?.[period] ?? "—"}`).join(" · ")}</p>
      <p className="mt-2 text-xs text-dim">Swap 可用 / 总量：{s?.memory?.SwapTotal === 0 ? "未配置 Swap" : `${gb(s?.memory?.SwapFree)} / ${gb(s?.memory?.SwapTotal)}`}</p>
    </Card>
    <p className="text-xs text-dim">资源取自 Platform API 可见系统，不代表其他服务的独立配额。已关闭管道不计为故障；心跳正常不等于业务链路验收通过。</p>
  </div>;
}

function ResourceCard({ label, value, detail }: { label: string; value?: number | null; detail: string }) {
  const known = value != null && Number.isFinite(value);
  const high = known && value >= 90;
  const elevated = known && value >= 80;
  const color = high ? "bg-red-500" : elevated ? "bg-amber-500" : "bg-accent";
  return <Card>
    <div className="flex items-center justify-between gap-2">
      <p className="text-xs font-medium text-dim">{label}</p>
      <span className={`rounded px-1.5 py-0.5 text-[11px] ${high ? "bg-red-50 text-red-700" : elevated ? "bg-amber-50 text-amber-800" : "text-dim"}`}>{!known ? "待采样" : high ? "高负载" : elevated ? "偏高" : "正常"}</span>
    </div>
    <p className="tnum my-3 text-3xl font-semibold tracking-tight">{known ? <>{value}<span className="ml-0.5 text-lg text-dim">%</span></> : "—"}</p>
    <p className="text-xs text-dim">{detail}</p>
    <div role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={known ? Math.max(0, Math.min(100, value)) : undefined} aria-valuetext={known ? `${value}%` : "暂无数据"} className="mb-2 mt-5 h-1.5 overflow-hidden rounded-full bg-surface">
      <div className={`h-full rounded-full ${color}`} style={{ width: `${known ? Math.max(0, Math.min(100, value)) : 0}%` }} />
    </div>
  </Card>;
}
