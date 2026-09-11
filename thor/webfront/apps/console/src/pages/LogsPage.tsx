import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button, Card, Spinner, useAuth } from "@thor/shared";
import { QueryError } from "../components/QueryError";
import { filterLogs, summarizeLogs, LOG_LEVELS, type LogEntry } from "../lib/logs";

interface LogsResponse { logs: LogEntry[]; scope: string; durable: boolean; retention: string }
const COLOR: Record<string, string> = { DEBUG: "#64748b", INFO: "#007aff", WARNING: "#b45309", ERROR: "#dc2626", CRITICAL: "#9333ea" };
const time = (ts: number) => Number.isFinite(ts) ? new Date(ts * 1000).toLocaleTimeString() : "时间未知";
const field = "rounded-lg border border-border bg-panel px-3 py-2 text-sm outline-none focus:border-accent focus:ring-2 focus:ring-accent/20";

export function LogsPage() {
  const { api } = useAuth();
  const detailRef = useRef<HTMLDivElement>(null);
  const detailTrigger = useRef<HTMLElement | null>(null);
  const [level, setLevel] = useState("ALL");
  const [query, setQuery] = useState("");
  const [source, setSource] = useState("");
  const [minutes, setMinutes] = useState(15);
  const [live, setLive] = useState(true);
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<LogEntry | null>(null);
  useEffect(() => {
    if (!selected) return;
    detailTrigger.current = document.activeElement as HTMLElement;
    detailRef.current?.querySelector<HTMLButtonElement>("button")?.focus();
    return () => detailTrigger.current?.focus();
  }, [selected]);
  const result = useQuery({ queryKey: ["platform-logs", "snapshot"], queryFn: () => api.get<LogsResponse>("/v1/platform/logs", { limit: 1000 }), refetchInterval: live ? 5000 : false, refetchOnWindowFocus: false });
  const logs = result.data?.logs ?? [];
  const now = (result.dataUpdatedAt || Date.now()) / 1000;
  const visible = useMemo(() => filterLogs(logs, level, query, source, minutes, now), [logs, level, query, source, minutes, now]);
  const summary = useMemo(() => summarizeLogs(visible, minutes, now), [visible, minutes, now]);
  const sources = useMemo(() => [...new Set(logs.map(log => log.logger))].sort(), [logs]);
  const max = Math.max(...summary.buckets.map(bucket => bucket.total), 1);
  const totalPages = Math.max(1, Math.ceil(visible.length / 50));
  const currentPage = Math.min(page, totalPages);
  const rows = visible.slice((currentPage - 1) * 50, currentPage * 50);
  const change = (fn: () => void) => { fn(); setPage(1); };
  const clear = () => change(() => { setLevel("ALL"); setQuery(""); setSource(""); setMinutes(0); });
  const unknown = !result.data || result.isError;
  const metric = (value: number) => unknown ? "—" : value.toLocaleString();
  const exportLogs = () => {
    const blob = new Blob([visible.map(log => JSON.stringify(log)).join("\n")], { type: "application/x-ndjson" });
    const url = URL.createObjectURL(blob); const link = document.createElement("a"); link.href = url; link.download = `platform-logs-${new Date().toISOString().replace(/[:.]/g, "-")}.jsonl`; link.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return <div className="mx-auto min-w-[1000px] max-w-[1600px] space-y-5 p-6">
    <div className="flex items-start justify-between gap-5"><div><h1 className="text-2xl font-semibold">平台日志</h1><p className="mt-1 text-sm text-dim">查看日志变化、定位错误与追踪来源</p></div><div className="flex items-center gap-3"><span className="text-xs text-dim" role="status">{result.isFetching ? "正在刷新…" : result.isError ? "刷新失败" : result.dataUpdatedAt ? `更新于 ${time(now)}` : "等待数据"}</span><Button variant="ghost" aria-pressed={live} onClick={() => setLive(!live)}>{live ? "暂停自动刷新" : "开启自动刷新"}</Button><Button disabled={result.isFetching} onClick={() => result.refetch()}>刷新</Button></div></div>
    <div className="flex items-center justify-between gap-4 rounded-xl border border-border bg-panel px-4 py-3 text-xs text-dim"><p><b className="text-text">Platform API · 进程内缓冲</b>　最多读取最近 1,000 条，重启后清空；图表仅统计已读取的样本，不代表全量日志或服务可用性。</p><Link className="shrink-0 text-accent" to="/ops">查看商城运维 →</Link></div>
    {result.isError && <QueryError error={result.error} onRetry={() => result.refetch()} label="日志刷新失败，以下保留上次快照；统计不可作为当前状态" />}
    <Card><div className="flex flex-wrap items-center gap-3"><input aria-label="搜索日志" type="search" value={query} onChange={event => change(() => setQuery(event.target.value))} placeholder="搜索消息或来源，输入即筛选" className={`${field} min-w-64 flex-1`} /><select aria-label="日志时间范围" value={minutes} onChange={event => change(() => setMinutes(Number(event.target.value)))} className={field}><option value={15}>最近 15 分钟</option><option value={60}>最近 1 小时</option><option value={0}>全部已读取日志</option></select><select aria-label="日志来源" value={source} onChange={event => change(() => setSource(event.target.value))} className={`${field} max-w-64`}><option value="">全部来源</option>{sources.map(item => <option key={item}>{item}</option>)}</select><Button variant="ghost" onClick={clear}>重置筛选</Button></div><div className="mt-4 flex items-center justify-between border-t border-border pt-3"><div className="flex gap-2" role="group" aria-label="日志级别">{["ALL", ...LOG_LEVELS].map(item => <button key={item} aria-pressed={level === item} onClick={() => change(() => setLevel(item))} className={`rounded-lg border px-3 py-1.5 text-xs ${level === item ? "border-accent bg-accent text-white" : "border-border text-dim hover:bg-bg"}`}>{item === "ALL" ? "全部级别" : item}</button>)}</div><span className="text-xs text-dim">{live ? "每 5 秒刷新" : "已暂停定时刷新"} · 筛选在已读取样本内生效</span></div></Card>
    <div className="grid grid-cols-4 gap-4">{[["匹配日志", metric(visible.length), `已读取 ${logs.length} 条`], ["错误 / 严重", metric(summary.errors), "ERROR + CRITICAL"], ["警告", metric(summary.warnings), "WARNING"], ["日志来源", metric(summary.sources.length), "当前筛选下的 logger 数"]].map(([label, value, note]) => <Card key={label}><p className="text-xs text-dim">{label}</p><p className="my-2 text-3xl font-semibold tabular-nums">{value}</p><p className="text-xs text-dim">{note}</p></Card>)}</div>
    <div className="grid grid-cols-[2fr_1fr_1fr] gap-4">
      <Card title="日志时间分布" desc="当前筛选样本 · 蓝色为其他级别，红色为错误/严重">
        {visible.length ? <><svg role="img" aria-label="日志时间分布，具体数量可展开下方时间统计" viewBox="0 0 560 160" className="mt-2 w-full"><line x1="4" x2="556" y1="132" y2="132" stroke="#d1d5db" />{summary.buckets.map((bucket, i) => { const h = bucket.total / max * 110, eh = bucket.errors / max * 110; return <g key={i}><title>{time(bucket.start)}–{time(bucket.end)}：{bucket.total} 条，其中错误 {bucket.errors} 条</title><rect x={i * 27.6 + 5} y={132 - h} width="19" height={h} rx="2" fill="#007aff" /><rect x={i * 27.6 + 5} y={132 - eh} width="19" height={eh} fill="#dc2626" /></g>; })}<text x="4" y="152" fontSize="11" fill="#64748b">{time(summary.start)}</text><text x="552" y="152" textAnchor="end" fontSize="11" fill="#64748b">{time(summary.end)}</text><text x="4" y="12" fontSize="11" fill="#64748b">峰值 {max} 条 / 区间</text></svg><details className="mt-2 text-xs text-dim"><summary className="cursor-pointer">查看时间统计</summary><div className="mt-2 max-h-40 overflow-auto"><table className="w-full text-left"><thead><tr><th>区间起点</th><th>总数</th><th>错误</th></tr></thead><tbody>{summary.buckets.map((bucket, i) => <tr key={i}><td>{time(bucket.start)}</td><td>{bucket.total}</td><td>{bucket.errors}</td></tr>)}</tbody></table></div></details></> : <p className="py-12 text-center text-sm text-dim">{unknown ? "等待可用日志数据" : "当前范围暂无时间分布"}</p>}
      </Card>
      <Card title="级别分布" desc="与列表使用相同筛选条件"><div className="mt-4 space-y-3">{summary.levels.length ? summary.levels.map(([name, count]) => <button key={name} onClick={() => change(() => setLevel(name))} className="block w-full text-left" title={`筛选 ${name}`}><span className="flex justify-between text-xs"><span>{name}</span><span>{count} · {Math.round(count / visible.length * 100)}%</span></span><span className="mt-1 block h-2 overflow-hidden rounded-full bg-bg"><span className="block h-full rounded-full" style={{ width: `${count / visible.length * 100}%`, background: COLOR[name] ?? "#64748b" }} /></span></button>) : <p className="py-9 text-center text-sm text-dim">暂无级别数据</p>}</div></Card>
      <Card title="主要日志来源" desc="按匹配数量排序 · 前 5 个"><div className="mt-3 space-y-2">{summary.sources.length ? summary.sources.slice(0, 5).map(([name, count]) => <button key={name} onClick={() => change(() => setSource(name))} className="flex w-full items-center justify-between gap-3 rounded-lg bg-bg px-3 py-2 text-left text-xs hover:text-accent"><span title={name} className="truncate font-mono">{name || "未命名来源"}</span><b>{count}</b></button>) : <p className="py-10 text-center text-sm text-dim">暂无来源数据</p>}</div></Card>
    </div>
    <Card title="日志明细" desc={`新日志在前 · ${visible.length} 条匹配${result.isError ? " · 上次快照" : ""}`} actions={<Button variant="ghost" disabled={!visible.length} onClick={exportLogs}>导出筛选结果</Button>}>
      {result.isLoading ? <div className="flex justify-center py-12"><Spinner /></div> : !visible.length ? <div className="py-9 text-center"><h2 className="text-sm font-medium">{result.isError ? "日志暂不可用" : logs.length ? "没有匹配的日志" : "当前进程尚未返回日志"}</h2><p className="mt-2 text-xs text-dim">{logs.length ? "尝试清除关键词、来源或扩大时间范围。" : "进程可能刚启动，或尚未产生被记录的日志；这不代表服务健康。"}</p>{!!logs.length && <button onClick={clear} className="mt-3 text-sm text-accent">查看全部已读取日志</button>}</div> : <div className="overflow-x-auto"><table className="w-full table-fixed text-left text-xs"><thead className="border-b border-border text-dim"><tr><th className="w-40 py-3">时间</th><th className="w-24">级别</th><th className="w-48">来源</th><th>消息</th><th className="w-16">详情</th></tr></thead><tbody>{rows.map((log, index) => <tr key={`${log.ts}-${index}`} className="border-b border-border/60 align-top hover:bg-bg"><td className="py-3 pr-3 tabular-nums text-dim">{Number.isFinite(log.ts) ? new Date(log.ts * 1000).toLocaleString() : "时间未知"}</td><td className="py-3 font-semibold" style={{ color: COLOR[log.level] }}>{log.level}</td><td className="break-all py-3 pr-3 font-mono text-dim">{log.logger}</td><td className="py-3 pr-4"><p className="line-clamp-2 whitespace-pre-wrap break-all font-mono leading-5">{log.message}</p></td><td className="py-3"><button className="text-accent underline" onClick={() => { setSelected(log); setLive(false); }}>展开</button></td></tr>)}</tbody></table></div>}
      {visible.length > 50 && <div className="mt-4 flex items-center justify-end gap-3 text-xs text-dim"><Button variant="ghost" disabled={currentPage === 1} onClick={() => { setPage(currentPage - 1); setLive(false); }}>上一页</Button><span>{currentPage} / {totalPages} · 每页 50 条</span><Button variant="ghost" disabled={currentPage === totalPages} onClick={() => { setPage(currentPage + 1); setLive(false); }}>下一页</Button></div>}
    </Card>
    {selected && <div ref={detailRef} onKeyDown={event => {
      if (event.key === "Escape") setSelected(null);
      if (event.key === "Tab") { const controls = detailRef.current?.querySelectorAll<HTMLElement>("button, [tabindex=\"0\"]"); if (controls?.length) { const first = controls[0], last = controls[controls.length - 1]; if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); } else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); } } }
    }} role="dialog" aria-modal="true" aria-label="日志详情" style={{ marginTop: 0 }} className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 p-8" onClick={() => setSelected(null)}><div className="w-full max-w-4xl rounded-2xl border border-border bg-panel p-6 shadow-xl" onClick={event => event.stopPropagation()}><div className="flex items-center justify-between"><h2 className="text-lg font-semibold">日志详情</h2><Button variant="ghost" onClick={() => setSelected(null)}>关闭详情</Button></div><p className="my-4 break-all text-xs text-dim">{new Date(selected.ts * 1000).toLocaleString()} · {selected.level} · {selected.logger}</p><pre tabIndex={0} className="max-h-[60vh] overflow-auto whitespace-pre-wrap break-all rounded-xl bg-bg p-4 text-xs leading-6">{selected.message}</pre><p className="mt-3 text-xs text-dim">打开详情已暂停定时刷新；关闭后可在页首重新开启。</p></div></div>}
  </div>;
}
