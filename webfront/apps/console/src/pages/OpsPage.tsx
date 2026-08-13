import { useQuery } from "@tanstack/react-query";
import { Card, Spinner, useAuth } from "@map/shared";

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
}

interface PipelineStatus {
  pipelines: Array<{
    name: string;
    ok: boolean;
    stale: boolean;
    last_beat_at: number | null;
    age_seconds: number | null;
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

function gb(bytes?: number): string {
  return bytes ? `${(bytes / 1024 / 1024 / 1024).toFixed(1)} GB` : "—";
}

export function OpsPage() {
  const { api } = useAuth();
  const server = useQuery({
    queryKey: ["ops", "server"],
    queryFn: () => api.get<ServerHealth>("/v1/platform/server-health"),
  });
  const pipelines = useQuery({
    queryKey: ["ops", "pipelines"],
    queryFn: () => api.get<PipelineStatus>("/v1/platform/observability/pipelines"),
  });
  const data = useQuery({
    queryKey: ["ops", "data"],
    queryFn: () => api.get<DataHealth>("/v1/platform/data-health"),
  });

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-6">
      <h2 className="text-lg font-semibold">平台运维</h2>

      <Card>
        <h3 className="mb-3 text-sm font-semibold">服务器</h3>
        {server.isLoading ? (
          <Spinner />
        ) : (
          <div className="grid grid-cols-2 gap-3 text-sm md:grid-cols-4">
            <div>
              <p className="text-xs text-dim">主机</p>
              <p className="font-medium">{server.data?.hostname ?? "—"}</p>
            </div>
            <div>
              <p className="text-xs text-dim">CPU 核数</p>
              <p className="font-medium">{server.data?.cpu_count ?? "—"}</p>
            </div>
            <div>
              <p className="text-xs text-dim">负载 1m / 5m / 15m</p>
              <p className="font-medium">
                {server.data?.load_avg
                  ? `${server.data.load_avg["1m"]} / ${server.data.load_avg["5m"]} / ${server.data.load_avg["15m"]}`
                  : "—"}
              </p>
            </div>
            <div>
              <p className="text-xs text-dim">内存 可用 / 总量</p>
              <p className="font-medium">
                {gb(server.data?.memory?.MemAvailable)} / {gb(server.data?.memory?.MemTotal)}
              </p>
            </div>
          </div>
        )}
      </Card>

      <Card>
        <h3 className="mb-3 text-sm font-semibold">管道心跳</h3>
        {pipelines.isLoading ? (
          <Spinner />
        ) : (
          <div className="space-y-2">
            {pipelines.data?.pipelines.map((p) => (
              <div key={p.name} className="flex items-center justify-between text-sm">
                <span className="font-medium">{p.name}</span>
                <span className={p.ok ? "text-ok" : "text-err"}>
                  {p.ok ? "正常" : p.age_seconds ? `失联 ${Math.round(p.age_seconds)}s` : "失联"}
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
        ) : (
          <div className="space-y-2 text-sm">
            {data.data?.alerts.length ? (
              data.data.alerts.map((a) => (
                <p key={`${a.table}-${a.severity}`} className="text-dim">
                  <span className={a.severity === "critical" ? "text-err" : "text-warn"}>[{a.severity}]</span>{" "}
                  {a.message}
                </p>
              ))
            ) : (
              <p className="text-dim">无异常告警</p>
            )}
          </div>
        )}
      </Card>
    </div>
  );
}
