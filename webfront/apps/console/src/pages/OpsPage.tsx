import { useQuery } from "@tanstack/react-query";
import { Card, Spinner, useAuth } from "@map/shared";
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
  return bytes ? `${(bytes / 1024 / 1024 / 1024).toFixed(1)} GB` : "—";
}

function uptime(seconds?: number | null): string {
  if (!seconds) return "—";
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

  return (
    <div className="mx-auto max-w-6xl space-y-4 p-6">
      <div>
        <h2 className="text-lg font-semibold">商城运维</h2>
        <p className="text-sm text-dim">商城服务、Catalog 数据与 Platform API 容器状态</p>
      </div>

      {server.isError && <QueryError error={server.error} onRetry={() => server.refetch()} label="API 容器状态加载失败" />}

      <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
        <Card>
          <p className="text-xs text-dim">CPU 使用率</p>
          <p className="tnum mt-1 text-2xl font-semibold">
            {s?.cpu_percent != null ? `${s.cpu_percent}%` : "—"}
          </p>
        </Card>
        <Card>
          <p className="text-xs text-dim">内存</p>
          <p className="tnum mt-1 text-2xl font-semibold">
            {memPct != null ? `${memPct}%` : "—"}
          </p>
          <p className="text-xs text-dim">
            {gb(s?.memory?.MemAvailable)} / {gb(s?.memory?.MemTotal)}
          </p>
        </Card>
        <Card>
          <p className="text-xs text-dim">磁盘</p>
          <p className="tnum mt-1 text-2xl font-semibold">
            {diskPct != null ? `${diskPct}%` : "—"}
          </p>
          <p className="text-xs text-dim">
            {gb(s?.disk?.used)} / {gb(s?.disk?.total)}
          </p>
        </Card>
        <Card>
          <p className="text-xs text-dim">运行时长</p>
          <p className="tnum mt-1 text-2xl font-semibold">
            {uptime(s?.uptime_seconds)}
          </p>
        </Card>
      </div>

      <Card>
        <h3 className="mb-3 text-sm font-semibold">Platform API 容器</h3>
        {server.isLoading ? (
          <Spinner />
        ) : (
          <div className="grid grid-cols-2 gap-3 text-sm md:grid-cols-4">
            <div>
              <p className="text-xs text-dim">容器主机名</p>
              <p className="font-medium">{s?.hostname ?? "—"}</p>
            </div>
            <div>
              <p className="text-xs text-dim">CPU 核数</p>
              <p className="font-medium">{s?.cpu_count ?? "—"}</p>
            </div>
            <div>
              <p className="text-xs text-dim">负载 1m / 5m / 15m</p>
              <p className="font-medium">
                {s?.load_avg
                  ? `${s.load_avg["1m"]} / ${s.load_avg["5m"]} / ${s.load_avg["15m"]}`
                  : "—"}
              </p>
            </div>
            <div>
              <p className="text-xs text-dim">Swap 可用 / 总量</p>
              <p className="font-medium">
                {gb(s?.memory?.SwapFree)} / {gb(s?.memory?.SwapTotal)}
              </p>
            </div>
          </div>
        )}
      </Card>

      <Card>
        <h3 className="mb-3 text-sm font-semibold">商城服务</h3>
        {commerce.isLoading ? (
          <Spinner />
        ) : commerce.isError ? (
          <QueryError error={commerce.error} onRetry={() => commerce.refetch()} label="商城服务状态加载失败" />
        ) : (
          <div className="space-y-2">
            {commerce.data?.services.map((p) => (
              <div key={p.name} className="flex items-center justify-between text-sm">
                <span className="font-medium">{p.name}</span>
                <span className={p.ok ? "text-ok" : "text-err"}>
                  {p.ok ? `正常${p.latency_ms != null ? ` · ${p.latency_ms}ms` : ""}` : p.detail}
                </span>
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card>
        <h3 className="mb-3 text-sm font-semibold">数据健康</h3>
        {data.isLoading ? (
          <Spinner />
        ) : data.isError ? (
          <QueryError error={data.error} onRetry={() => data.refetch()} label="Catalog 数据健康加载失败" />
        ) : (
          <div className="space-y-2 text-sm">
            {data.data?.alerts.length ? (
              data.data.alerts.map((a) => (
                <p key={`${a.table}-${a.severity}`} className="text-dim">
                  <span className={a.severity === "critical" ? "text-err" : "text-warn"}>[{a.severity}]</span>{" "}
                  {a.message}
                </p>
              ))
            ) : data.isSuccess && data.data.ok ? (
              <p className="text-dim">无异常告警</p>
            ) : (
              <p className="text-warn">数据健康状态尚未确认</p>
            )}
          </div>
        )}
      </Card>
    </div>
  );
}
