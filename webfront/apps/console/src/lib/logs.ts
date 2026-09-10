export interface LogEntry { ts: number; level: string; logger: string; message: string }
export const LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"];
export function filterLogs(logs: LogEntry[], level: string, query: string, source: string, minutes: number, now: number) {
  const needle = query.trim().toLocaleLowerCase();
  return logs.filter(log => (!minutes || Number.isFinite(log.ts) && log.ts >= now - minutes * 60 && log.ts <= now)
    && (level === "ALL" || log.level === level) && (!source || log.logger === source)
    && (!needle || `${log.message} ${log.logger}`.toLocaleLowerCase().includes(needle)))
    .sort((a, b) => b.ts - a.ts);
}
export function summarizeLogs(logs: LogEntry[], minutes: number, now: number) {
  const levels = new Map<string, number>();
  const sources = new Map<string, number>();
  for (const log of logs) { levels.set(log.level, (levels.get(log.level) ?? 0) + 1); sources.set(log.logger, (sources.get(log.logger) ?? 0) + 1); }
  const times = logs.map(log => log.ts).filter(ts => Number.isFinite(ts) && ts <= now);
  const end = now;
  const start = minutes ? end - minutes * 60 : Math.min(...times, end - 60);
  const width = Math.max(end - start, 1) / 20;
  const buckets = Array.from({ length: 20 }, (_, i) => ({ start: start + i * width, end: start + (i + 1) * width, total: 0, errors: 0 }));
  for (const log of logs) {
    if (!Number.isFinite(log.ts) || log.ts < start || log.ts > end) continue;
    const bucket = buckets[Math.min(19, Math.floor((log.ts - start) / width))];
    bucket.total++; if (["ERROR", "CRITICAL"].includes(log.level)) bucket.errors++;
  }
  return { levels: [...levels], sources: [...sources].sort((a, b) => b[1] - a[1]), buckets, start, end,
    errors: (levels.get("ERROR") ?? 0) + (levels.get("CRITICAL") ?? 0), warnings: levels.get("WARNING") ?? 0 };
}
