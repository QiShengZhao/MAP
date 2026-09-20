import { useEffect, useRef, useState } from "react";
import { Card } from "@thor/shared";

type Sample = { at: number; cpu: number | null; memory: number | null; disk: number | null };
const series = [
  { key: "cpu", label: "CPU", color: "#2563eb" },
  { key: "memory", label: "内存", color: "#7c3aed" },
  { key: "disk", label: "磁盘", color: "#d97706" },
] as const;
const time = (at: number) => new Date(at).toLocaleTimeString("zh-CN", { hour12: false });
const finite = (value: number | null | undefined): value is number => value != null && Number.isFinite(value);

export function ResourceTrend({ at, cpu, memory, disk }: { at: number; cpu?: number | null; memory: number | null; disk: number | null }) {
  const [samples, setSamples] = useState<Sample[]>([]);
  const [minutes, setMinutes] = useState(15);
  const chart = useRef<SVGSVGElement>(null);
  const [width, setWidth] = useState(760);
  useEffect(() => {
    if (!chart.current) return;
    const observer = new ResizeObserver(entries => setWidth(Math.max(260, entries[0].contentRect.width)));
    observer.observe(chart.current);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (!at) return;
    setSamples(previous => previous.some(p => p.at === at) ? previous : [...previous.filter(p => p.at >= at - 3600000), { at, cpu: finite(cpu) ? cpu : null, memory, disk }].slice(-240));
  }, [at, cpu, memory, disk]);
  const end = samples.at(-1)?.at ?? at;
  const start = end - minutes * 60000;
  const visible = samples.filter(p => p.at >= start);
  const x = (at: number) => 44 + (at - start) / (minutes * 60000) * (width - 72);
  const y = (value: number) => 190 - Math.max(0, Math.min(100, value)) * 1.6;
  return <Card>
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><h3 className="text-sm font-semibold">资源使用趋势</h3><p className="mt-1 text-xs text-dim">本页打开后采集 · 15 秒刷新 · {visible.length} 个采样点</p></div>
      <div className="flex gap-1 rounded-lg bg-surface p-1" aria-label="趋势时间范围">{[5, 15, 60].map(n => <button key={n} aria-pressed={minutes === n} onClick={() => setMinutes(n)} className={`rounded-md px-3 py-1.5 text-xs ${minutes === n ? "bg-panel font-semibold shadow-sm" : "text-dim"}`}>{n === 60 ? "1 小时" : `${n} 分钟`}</button>)}</div>
    </div>
    <div className="mt-4 flex flex-wrap gap-5 text-xs">{series.map(s => <span key={s.key} className="flex items-center gap-2"><span className="h-2 w-2 rounded-full" style={{ background: s.color }} />{s.label}</span>)}<span className="text-dim">虚线：80% 关注 / 90% 高负载</span></div>
    <svg ref={chart} viewBox={`0 0 ${width} 230`} role="img" aria-label={`最近 ${minutes} 分钟资源使用率，${visible.length} 个实际采样点`} className="mt-3 w-full">
      {[0, 25, 50, 75, 100].map(n => <g key={n}><line x1="44" x2={width - 28} y1={y(n)} y2={y(n)} stroke="currentColor" opacity=".09" /><text x="35" y={y(n) + 4} textAnchor="end" fontSize="10" fill="currentColor" opacity=".6">{n}%</text></g>)}
      {[80, 90].map(n => <line key={n} x1="44" x2={width - 28} y1={y(n)} y2={y(n)} stroke={n === 90 ? "#ef4444" : "#d97706"} strokeDasharray="4 5" opacity=".35" />)}
      {series.map(s => <g key={s.key}>{visible.map((p, i) => {
        const value = p[s.key]; const prev = visible[i - 1];
        if (!finite(value)) return null;
        return <g key={p.at}>{prev && finite(prev[s.key]) && p.at - prev.at <= 45000 && <line x1={x(prev.at)} y1={y(prev[s.key]!)} x2={x(p.at)} y2={y(value)} stroke={s.color} strokeWidth="2" />}<circle cx={x(p.at)} cy={y(value)} r="3" fill={s.color}><title>{time(p.at)} · {s.label} {value.toFixed(1)}%</title></circle></g>;
      })}</g>)}
      {end > 0 && [0, .5, 1].map(f => <text key={f} x={44 + (width - 72) * f} y="216" textAnchor={f === 0 ? "start" : f === 1 ? "end" : "middle"} fontSize="10" fill="currentColor" opacity=".6">{time(start + minutes * 60000 * f)}</text>)}
    </svg>
    <div className="grid grid-cols-3 gap-3 border-t border-border pt-3">{series.map(s => {
      const values = visible.map(p => p[s.key]).filter(finite);
      return <div key={s.key}><p className="text-xs text-dim">{s.label} · 均值 / 峰值</p><p className="tnum mt-1 text-sm font-medium">{values.length ? `${(values.reduce((a, b) => a + b, 0) / values.length).toFixed(1)}% / ${Math.max(...values).toFixed(1)}%` : "—"}</p></div>;
    })}</div>
    <p className="mt-3 text-xs leading-5 text-dim">{visible.length < 2 ? "正在积累采样，至少两个点后显示连线。" : "悬停采样点查看时间与数值；超过 45 秒的采样间隔断开显示。"}切换页面或刷新后重置，不代表服务器历史监控。</p>
  </Card>;
}

export function MetricBars({ title, description, rows, unit = "", color = "#2563eb" }: { title: string; description: string; rows: { label: string; value: number | null; warning?: boolean }[]; unit?: string; color?: string }) {
  const max = Math.max(1, ...rows.map(r => finite(r.value) ? r.value : 0));
  return <Card><h3 className="text-sm font-semibold">{title}</h3><p className="mb-5 mt-1 text-xs leading-5 text-dim">{description}</p>
    <div className="space-y-4">{rows.length ? rows.map(r => <div key={r.label}><div className="mb-2 flex justify-between gap-3 text-xs"><span className="break-all">{r.label}</span><span className="tnum shrink-0 font-medium">{finite(r.value) ? `${r.value.toLocaleString("zh-CN", { maximumFractionDigits: 1 })}${unit}` : "未采集"}</span></div><div className="h-2 rounded-full bg-surface"><div className="h-full rounded-full" style={{ width: `${finite(r.value) ? Math.max(0, r.value) / max * 100 : 0}%`, background: r.warning ? "#dc2626" : color }} /></div></div>) : <p className="text-sm text-dim">等待监测数据</p>}</div>
  </Card>;
}

export function CapacityChart({ label, total, used, free }: { label: string; total?: number; used?: number; free?: number }) {
  const known = finite(total) && total > 0 && finite(used);
  const pct = known ? Math.max(0, Math.min(100, used / total * 100)) : 0;
  const color = pct >= 90 ? "#dc2626" : pct >= 80 ? "#d97706" : "#2563eb";
  const size = (n?: number) => finite(n) ? `${(n / 1073741824).toFixed(2)} GB` : "—";
  return <div className="flex flex-wrap items-center gap-4 rounded-xl bg-surface/60 p-4">
    <svg viewBox="0 0 100 100" className="h-24 w-24 shrink-0" role="img" aria-label={`${label}已用 ${known ? `${pct.toFixed(1)}%` : "未知"}`}><circle cx="50" cy="50" r="40" fill="none" stroke="currentColor" opacity=".08" strokeWidth="9" />{known && <circle cx="50" cy="50" r="40" fill="none" stroke={color} strokeWidth="9" strokeDasharray={`${pct * 2.51327} 251.327`} transform="rotate(-90 50 50)" strokeLinecap="round" />}<text x="50" y="54" textAnchor="middle" fontSize="18" fontWeight="600" fill="currentColor">{known ? `${pct.toFixed(0)}%` : "—"}</text></svg>
    <div className="min-w-0 flex-1"><h4 className="text-sm font-medium">{label}</h4><dl className="mt-2 space-y-1 text-xs"><div className="flex justify-between gap-4"><dt className="text-dim">已用</dt><dd className="tnum">{size(used)}</dd></div><div className="flex justify-between gap-4"><dt className="text-dim">可用</dt><dd className="tnum">{size(free)}</dd></div><div className="flex justify-between gap-4"><dt className="text-dim">总量</dt><dd className="tnum">{size(total)}</dd></div></dl></div>
  </div>;
}
