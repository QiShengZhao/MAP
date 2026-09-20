import { useQuery } from "@tanstack/react-query";
import { Button, Card, Spinner, useAuth } from "@thor/shared";
import { CapacityChart, MetricBars, ResourceTrend } from "./OpsCharts";
import { QueryError } from "../components/QueryError";

interface ServerHealth {
  hostname: string;
  cpu_count: number;
  load_avg: { "1m": number; "5m": number; "15m": number } | null;
  memory: {
    MemTotal: number;
    MemAvailable: number;
    SwapTotal: number;
    SwapFree: number;
  } | null;
  cpu_percent: number | null;
  disk: { total: number; used: number; free: number } | null;
  uptime_seconds: number | null;
}

interface CommerceHealth {
  services: Array<{
    name: string;
    ok: boolean;
    status_code: number | null;
    latency_ms: number | null;
    detail: string;
  }>;
  unhealthy: number;
  healthy: number;
  status: string;
}

interface DataHealth {
  store_status: string;
  counts: Record<string, number>;
  alerts: Array<{ table: string; severity: string; message: string }>;
  ok: boolean;
}

function gb(bytes?: number | null): string {
  return bytes != null ? `${(bytes / 1024 / 1024 / 1024).toFixed(1)} GB` : "—";
}

function uptime(seconds?: number | null): string {
  if (seconds == null) return "—";
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  return d > 0 ? `${d}d ${h}h` : `${h}h ${m}m`;
}

export function OpsPage() {
  const { api } = useAuth();
  const server = useQuery({
    queryKey: ["ops", "server"],
    queryFn: () => api.get<ServerHealth>("/v1/platform/server-health"),
    refetchInterval: 15000,
  });
  const commerce = useQuery({
    queryKey: ["ops", "commerce-health"],
    queryFn: () => api.get<CommerceHealth>("/v1/platform/commerce-health"),
    refetchInterval: 15000,
  });
  const data = useQuery({
    queryKey: ["ops", "data"],
    queryFn: () => api.get<DataHealth>("/v1/platform/data-health"),
    refetchInterval: 30000,
  });

  const s = server.data;
  const memUsed = s?.memory
    ? s.memory.MemTotal - s.memory.MemAvailable
    : 0;
  const memPct = s?.memory?.MemTotal
    ? Math.round((memUsed / s.memory.MemTotal) * 100)
    : null;
  const diskPct = s?.disk?.total
    ? Math.round((s.disk.used / s.disk.total) * 100)
    : null;

  const services = commerce.data?.services ?? [];
  const alerts = data.data?.alerts ?? [];
  const fetching = server.isFetching || commerce.isFetching || data.isFetching;
  const updated = Math.min(server.dataUpdatedAt, commerce.dataUpdatedAt, data.dataUpdatedAt);
  const incomplete = server.isError || commerce.isError || data.isError;
  const pending = server.isPending || commerce.isPending || data.isPending;
  const critical = alerts.some((a) => a.severity === "critical") || services.some((p) => !p.ok);
  const pressure = [s?.cpu_percent, memPct, diskPct].some((n) => n != null && n >= 80);
  const attention = alerts.length > 0 || pressure || data.data?.ok === false;
  const summary = incomplete ? "监测数据不完整" : pending ? "正在检查" : critical ? "需要立即处理" : attention ? "有待关注项" : "各项检查正常";
  const tone = incomplete || pending ? "bg-surface text-dim" : critical ? "bg-red-50 text-red-700" : attention ? "bg-amber-50 text-amber-800" : "bg-emerald-50 text-emerald-700";

  return (
    <div className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="text-2xl font-semibold tracking-tight">商城运维</h2>
            <span className={`rounded-full px-3 py-1 text-xs font-medium ${tone}`}>{summary}</span>
          </div>
          <p className="mt-2 text-sm text-dim">服务可用性、资源使用与 Catalog 数据健康</p>
        </div>
        <div className="flex items-center gap-3">
          <div className="text-right text-xs leading-5 text-dim">
            <p>服务 / 资源 15 秒 · 数据 30 秒刷新</p>
            <p>{updated ? `最近完整更新 ${new Date(updated).toLocaleTimeString("zh-CN", { hour12: false })}` : "等待完整监测数据"}</p>
          </div>
          <Button variant="ghost" disabled={fetching} onClick={() => { void server.refetch(); void commerce.refetch(); void data.refetch(); }}>
            {fetching ? "刷新中…" : "刷新"}
          </Button>
        </div>
      </header>

      <section aria-label="数据健康" className={`rounded-xl border p-4 sm:p-5 ${data.isError ? "border-amber-200 bg-amber-50" : alerts.length ? critical ? "border-red-200 bg-red-50" : "border-amber-200 bg-amber-50" : "border-border bg-panel"}`}>
        <div className="mb-2 flex items-center gap-2">
          <h3 className="text-sm font-semibold">数据健康</h3>
          {alerts.length > 0 && <span className="rounded-full bg-white px-2 py-0.5 text-xs text-red-700">{alerts.length} 项告警</span>}
        </div>
        {data.isLoading ? <Spinner /> : data.isError ? (
          <QueryError error={data.error} onRetry={() => data.refetch()} label="Catalog 数据健康加载失败" />
        ) : alerts.length ? (
          <div className="space-y-2">
            {alerts.map((a, index) => <div key={`${a.table}-${index}`} className="flex items-start gap-3 text-sm">
              <span className={`shrink-0 rounded px-2 py-0.5 text-xs font-semibold ${a.severity === "critical" ? "bg-red-100 text-red-800" : "bg-amber-100 text-amber-800"}`}>{a.severity === "critical" ? "严重" : a.severity === "warning" ? "警告" : a.severity}</span>
              <div className="min-w-0"><p className="break-words leading-6">{a.message}</p><p className="mt-1 text-xs text-dim">检查项：{a.table}</p></div>
            </div>)}
          </div>
        ) : <p className="text-sm text-dim">{data.isSuccess && data.data.ok ? "本次数据检查未发现异常" : "数据健康状态尚未确认"}</p>}
      </section>

      {server.isError && <QueryError error={server.error} onRetry={() => server.refetch()} label="API 容器状态加载失败；已有数值为上次采样" />}
      <section aria-label="资源使用" className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <ResourceCard label="CPU 使用率" value={s?.cpu_percent} detail={`${s?.cpu_count ?? "—"} 核 · 当前采样`} />
        <ResourceCard label="内存使用率" value={memPct} detail={`已用 ${s?.memory ? gb(memUsed) : "—"} / ${gb(s?.memory?.MemTotal)}`} />
        <ResourceCard label="磁盘使用率" value={diskPct} detail={`已用 ${gb(s?.disk?.used)} / ${gb(s?.disk?.total)}`} />
        <Card>
          <p className="text-xs font-medium text-dim">运行时长</p>
          <p className="tnum my-3 text-3xl font-semibold tracking-tight">{uptime(s?.uptime_seconds)}</p>
          <p className="text-xs text-dim">Platform API 容器</p>
          <div className="mt-4 border-t border-border pt-3 text-xs text-dim">系统 /proc/uptime · 非容器启动时长</div>
        </Card>
      </section>

      <div className="grid items-start gap-5 xl:grid-cols-3">
        <div className="min-w-0 xl:col-span-2"><ResourceTrend at={server.dataUpdatedAt} cpu={s?.cpu_percent} memory={memPct} disk={diskPct} /></div>
        <Card><h3 className="text-sm font-semibold">资源容量分布</h3><p className="mb-4 mt-1 text-xs text-dim">已用 / 可用 / 总量 · 当前采样</p><div className="space-y-3">
          <CapacityChart label="内存" total={s?.memory?.MemTotal} used={s?.memory ? memUsed : undefined} free={s?.memory?.MemAvailable} />
          <CapacityChart label="磁盘 /" total={s?.disk?.total} used={s?.disk?.used} free={s?.disk?.free} />
        </div><p className="mt-3 text-xs leading-5 text-dim">内存已用 = 总量 − 可用；磁盘可用量由系统返回，可能包含保留空间差异。</p></Card>
      </div>

      <div className="grid items-start gap-5 lg:grid-cols-2">
        <MetricBars title="服务探针耗时对比" description={commerce.isError ? "采集失败；以下为上次成功结果，请重试服务检查。" : "按本次健康探针耗时排序，非业务请求延迟；红色表示检查失败。"} unit=" ms" rows={[...services].sort((a, b) => (b.latency_ms ?? -1) - (a.latency_ms ?? -1)).map(p => ({ label: p.name, value: p.latency_ms, warning: !p.ok }))} />
        <MetricBars title="Catalog 数据规模" description={data.isError ? "采集失败；以下为上次成功结果。" : "各项独立计数，存在包含关系，不能相加；启用商品不等同于全部可下单。"} color="#7c3aed" rows={data.data ? [
          { label: "商品总数", value: data.data.counts.products ?? null },
          { label: "启用商品", value: data.data.counts.active_products ?? null },
          { label: "启用 SKU", value: data.data.counts.active_skus ?? null },
          { label: "启用分类", value: data.data.counts.categories ?? null },
        ] : []} />
      </div>

      <div className="grid items-start gap-5 lg:grid-cols-3">
        <section className="overflow-hidden rounded-xl border border-border bg-panel lg:col-span-2" aria-label="商城服务">
          <div className="flex items-center justify-between border-b border-border px-5 py-4">
            <h3 className="text-sm font-semibold">商城服务</h3>
            <span className="text-xs text-dim">{commerce.isError ? "状态未确认" : commerce.data ? `${services.filter((p) => p.ok).length} / ${services.length} 正常` : "检查中…"}</span>
          </div>
          {commerce.isLoading ? <div className="p-5"><Spinner /></div> : commerce.isError ? (
            <div className="p-5"><QueryError error={commerce.error} onRetry={() => commerce.refetch()} label="商城服务状态加载失败" /></div>
          ) : services.length ? <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="bg-surface text-xs text-dim"><tr><th className="px-5 py-3 font-medium">服务名称</th><th className="px-3 py-3 font-medium">状态</th><th className="px-3 py-3 font-medium">HTTP</th><th className="px-5 py-3 text-right font-medium">探针耗时</th></tr></thead>
              <tbody className="divide-y divide-border">{services.map((p) => <tr key={p.name} className="hover:bg-surface/60">
                <td className="px-5 py-4"><p className="font-medium">{p.name}</p>{!p.ok && <p className="mt-1 max-w-xs break-words text-xs text-red-700">{p.detail || "健康检查未通过"}</p>}</td>
                <td className="px-3 py-4"><span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-1 text-xs font-medium ${p.ok ? "bg-emerald-50 text-emerald-700" : "bg-red-50 text-red-700"}`}><span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full ${p.ok ? "bg-emerald-600" : "bg-red-600"}`} />{p.ok ? "正常" : "异常"}</span></td>
                <td className="tnum px-3 py-4 text-xs text-dim">{p.status_code ?? "—"}</td>
                <td className="tnum whitespace-nowrap px-5 py-4 text-right">{p.latency_ms != null ? <>{p.latency_ms.toFixed(1)} <span className="text-xs text-dim">ms</span></> : <span className="text-dim">—</span>}</td>
              </tr>)}</tbody>
            </table>
          </div> : <p className="p-5 text-sm text-dim">暂无服务检查结果</p>}
        </section>

        <Card>
          <h3 className="text-sm font-semibold">Platform API 容器</h3>
          <p className="mb-5 mt-1 text-xs text-dim">运行环境与系统负载</p>
          {server.isLoading ? <Spinner /> : <dl className="space-y-4 text-sm">
            <div><dt className="text-xs text-dim">容器主机名</dt><dd className="mt-1 break-all font-mono">{s?.hostname ?? "—"}</dd></div>
            <div className="flex justify-between gap-3 border-t border-border pt-4"><dt className="text-dim">CPU 核数</dt><dd className="tnum font-medium">{s?.cpu_count ?? "—"}</dd></div>
            <div className="border-t border-border pt-4"><dt className="mb-3 text-xs text-dim">系统平均负载</dt><dd className="grid grid-cols-3 gap-2">{(["1m", "5m", "15m"] as const).map((period) => <div key={period} className="rounded-lg bg-surface p-2 text-center"><p className="tnum font-semibold">{s?.load_avg?.[period] ?? "—"}</p><p className="mt-1 text-xs text-dim">{period}</p></div>)}</dd></div>
            <div className="border-t border-border pt-4"><dt className="text-xs text-dim">Swap 可用 / 总量</dt><dd className="tnum mt-1">{s?.memory?.SwapTotal === 0 ? "未配置 Swap" : `${gb(s?.memory?.SwapFree)} / ${gb(s?.memory?.SwapTotal)}`}</dd></div>
          </dl>}
        </Card>
      </div>
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-semibold">数据质量检查明细</h3><span className="text-xs text-dim">{data.isError ? "采集失败 · 上次结果" : data.data ? `Catalog 状态：${data.data.store_status}` : "等待数据"}</span></div>
        <div className="mt-4 grid gap-3 sm:grid-cols-3">{[
          { key: "missing_category", label: "缺少分类", detail: "启用商品尚未关联分类，影响分类导航。" },
          { key: "missing_image", label: "缺少主图", detail: "启用商品主图为空，影响商品展示。" },
          { key: "low_stock", label: "达到安全库存线", detail: "包含商品或 SKU 记录，需要核查库存。" },
        ].map(item => {
          const count = data.data?.counts[item.key];
          return <div key={item.key} className={`rounded-lg border p-4 ${count != null && count > 0 ? "border-amber-200 bg-amber-50" : "border-border bg-surface/50"}`}><p className="text-xs text-dim">{item.label}</p><p className="tnum my-2 text-2xl font-semibold">{count ?? "—"}<span className="ml-2 text-xs font-normal text-dim">条</span></p><p className="text-xs leading-5 text-dim">{item.detail}</p></div>;
        })}</div>
      </Card>
      <p className="text-xs leading-5 text-dim">资源提示阈值：≥ 80% 偏高，≥ 90% 高负载。资源取自 Platform API 可见的系统 /proc 与根文件系统，不代表各商城服务容器的独立配额。健康探针通过不等于下单链路验证通过。</p>
    </div>
  );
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
