import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button, Card, Spinner, useAuth } from "@map/shared";
import { QueryError } from "../components/QueryError";

interface LogEntry {
  ts: number;
  level: string;
  logger: string;
  message: string;
}

interface LogsResponse {
  logs: LogEntry[];
  scope: string;
  durable: boolean;
  retention: string;
}

const LEVELS = ["ALL", "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"];

const LEVEL_COLOR: Record<string, string> = {
  DEBUG: "text-dim",
  INFO: "text-ok",
  WARNING: "text-warn",
  ERROR: "text-err",
  CRITICAL: "text-err",
};

export function LogsPage() {
  const { api } = useAuth();
  const [level, setLevel] = useState("ALL");
  const [query, setQuery] = useState("");
  const [submitted, setSubmitted] = useState("");

  const { data, isLoading, isError, error, refetch, isFetching } = useQuery({
    queryKey: ["platform-logs", level, submitted],
    queryFn: () =>
      api.get<LogsResponse>("/v1/platform/logs", {
        level: level === "ALL" ? undefined : level,
        query: submitted || undefined,
        limit: 300,
      }),
    refetchInterval: 5000,
  });

  return (
    <div className="mx-auto max-w-6xl space-y-4 p-6">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold">日志管理</h2>
        <div className="flex items-center gap-2 text-xs text-dim">
          {isFetching && <span>刷新中…</span>}
          <Button variant="ghost" onClick={() => refetch()}>刷新</Button>
        </div>
      </div>

      <p className="text-xs text-warn">当前仅显示 Platform API 进程日志，进程重启后清空；商城各服务可用性请以“商城运维”为准。</p>

      <Card>
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex gap-1">
            {LEVELS.map((l) => (
              <button
                key={l}
                onClick={() => setLevel(l)}
                className={`rounded-full px-3 py-1 text-xs ${
                  level === l
                    ? "bg-accent text-white"
                    : "border border-border text-dim hover:text-text"
                }`}
              >
                {l}
              </button>
            ))}
          </div>
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && setSubmitted(query.trim())}
            placeholder="搜索日志关键词 / logger"
            className="ml-auto w-64 rounded-md border border-border bg-bg px-3 py-1.5 text-sm outline-none focus:border-accent"
          />
          <Button variant="ghost" onClick={() => setSubmitted(query.trim())}>搜索</Button>
        </div>
      </Card>

      <Card>
        {isLoading ? (
          <div className="flex justify-center py-10"><Spinner /></div>
        ) : isError ? (
          <QueryError error={error} onRetry={() => refetch()} label="日志加载失败" />
        ) : (
          <div className="max-h-[65vh] overflow-y-auto font-mono text-xs leading-6">
            {(data?.logs ?? []).map((log, i) => (
              <div key={i} className="border-b border-border/40 px-2 py-1">
                <span className="text-dim">{new Date(log.ts * 1000).toLocaleString()}</span>{" "}
                <span className={`font-semibold ${LEVEL_COLOR[log.level] ?? "text-dim"}`}>
                  {log.level}
                </span>{" "}
                <span className="text-accent">{log.logger}</span>{" "}
                <span>{log.message}</span>
              </div>
            ))}
            {(data?.logs ?? []).length === 0 && (
              <p className="py-8 text-center text-dim">暂无日志</p>
            )}
          </div>
        )}
      </Card>
    </div>
  );
}
