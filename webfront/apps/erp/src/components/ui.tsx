// ERP 通用 UI 组件体系：Card / PageHeader / Stat / Badge / Table(状态化) /
// Modal / Toast / Loading / Empty / ErrorBox —— 统一产品级交互，消除"架子感"。
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { Button } from "@map/shared";

/* ---------------- Toast ---------------- */
interface ToastItem { id: number; kind: "ok" | "err"; text: string }
const ToastCtx = createContext<{ ok: (t: string) => void; err: (t: string) => void }>({ ok: () => {}, err: () => {} });
export const useToast = () => useContext(ToastCtx);

let _tid = 0;
export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const push = useCallback((kind: "ok" | "err", text: string) => {
    const id = ++_tid;
    setItems((p) => [...p, { id, kind, text }]);
    setTimeout(() => setItems((p) => p.filter((i) => i.id !== id)), 3200);
  }, []);
  return (
    <ToastCtx.Provider value={{ ok: (t) => push("ok", t), err: (t) => push("err", t) }}>
      {children}
      <div className="pointer-events-none fixed right-4 top-4 z-50 flex w-80 flex-col gap-2">
        {items.map((i) => (
          <div key={i.id}
            className={`pointer-events-auto rounded-lg border px-4 py-3 text-sm shadow-lg ${
              i.kind === "ok"
                ? "border-accent/40 bg-panel text-accent"
                : "border-err/40 bg-panel text-err"}`}>
            {i.text}
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

/* ---------------- 基础块 ---------------- */
export function Card({ title, desc, actions, children, className = "", bodyClass = "" }: {
  title?: ReactNode; desc?: ReactNode; actions?: ReactNode; children: ReactNode;
  className?: string; bodyClass?: string;
}) {
  return (
    <section className={`rounded-xl border border-border bg-panel ${className}`}>
      {(title || actions) && (
        <header className="flex items-center justify-between border-b border-border px-5 py-3">
          <div>
            <h2 className="text-sm font-semibold">{title}</h2>
            {desc && <p className="mt-0.5 text-xs text-dim">{desc}</p>}
          </div>
          {actions && <div className="flex gap-2">{actions}</div>}
        </header>
      )}
      <div className={`p-5 ${bodyClass}`}>{children}</div>
    </section>
  );
}

export function PageHeader({ title, desc, actions }: {
  title: ReactNode; desc?: ReactNode; actions?: ReactNode;
}) {
  return (
    <div className="mb-5 flex items-end justify-between">
      <div>
        <h1 className="text-xl font-semibold">{title}</h1>
        {desc && <p className="mt-1 text-sm text-dim">{desc}</p>}
      </div>
      {actions && <div className="flex gap-2">{actions}</div>}
    </div>
  );
}

export function Stat({ label, value, sub, to }: {
  label: string; value: ReactNode; sub?: ReactNode; to?: string;
}) {
  const inner = (
    <>
      <p className="text-xs text-dim">{label}</p>
      <p className="mt-1 text-2xl font-semibold">{value}</p>
      {sub && <p className="mt-1 text-xs text-dim">{sub}</p>}
    </>
  );
  const cls = "block rounded-xl border border-border bg-panel p-5 transition hover:border-accent";
  return to ? <a href={to} className={cls}>{inner}</a> : <div className={cls}>{inner}</div>;
}

export function Badge({ tone = "neutral", children }: {
  tone?: "accent" | "err" | "warn" | "neutral"; children: ReactNode;
}) {
  const map = {
    accent: "bg-accent/15 text-accent",
    err: "bg-err/15 text-err",
    warn: "bg-yellow-500/15 text-yellow-500",
    neutral: "bg-surface text-dim",
  };
  return <span className={`rounded-full px-2 py-0.5 text-xs ${map[tone]}`}>{children}</span>;
}

export function statusTone(s: string): "accent" | "err" | "warn" | "neutral" {
  const ok = ["succeeded", "success", "received", "shipped", "delivered", "paid", "active"];
  const bad = ["failed", "cancelled", "cancelled"];
  if (ok.includes(s)) return "accent";
  if (bad.includes(s)) return "err";
  if (["pending", "processing", "partial", "issued", "draft", "printed"].includes(s)) return "warn";
  return "neutral";
}

export function Loading({ label = "加载中…" }: { label?: string }) {
  return (
    <div className="flex items-center justify-center gap-3 py-12 text-sm text-dim">
      <span className="h-4 w-4 animate-spin rounded-full border-2 border-dim border-t-transparent" />
      {label}
    </div>
  );
}

export function Empty({ label = "暂无数据" }: { label?: string }) {
  return <div className="py-12 text-center text-sm text-dim">{label}</div>;
}

export function ErrorBox({ msg, onRetry }: { msg: string; onRetry?: () => void }) {
  return (
    <div className="flex items-center justify-center gap-3 py-12 text-sm text-err">
      <span>⚠ {msg}</span>
      {onRetry && <Button variant="ghost" onClick={onRetry}>重试</Button>}
    </div>
  );
}

/* ---------------- 状态化表格 ---------------- */
export interface Col<T> {
  key: string;
  label: ReactNode;
  render?: (row: T) => ReactNode;
  width?: string;
  className?: string;
}

export function Table<T>({ cols, rows, loading, error, empty, onRetry, rowKey }: {
  cols: Col<T>[];
  rows: T[];
  loading?: boolean;
  error?: string | null;
  empty?: string;
  onRetry?: () => void;
  rowKey: (r: T) => string;
}) {
  return (
    <div className="overflow-x-auto rounded-xl border border-border bg-panel">
      {loading ? (
        <Loading />
      ) : error ? (
        <ErrorBox msg={error} onRetry={onRetry} />
      ) : rows.length === 0 ? (
        <Empty label={empty} />
      ) : (
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border text-left text-xs text-dim">
              {cols.map((c) => (
                <th key={c.key} className={`px-4 py-3 ${c.width ? `w-[${c.width}]` : ""} ${c.className ?? ""}`}>
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={rowKey(r)} className="border-b border-border last:border-0 hover:bg-surface/50">
                {cols.map((c) => (
                  <td key={c.key} className={`px-4 py-2.5 ${c.className ?? ""}`}>
                    {c.render ? c.render(r) : String((r as Record<string, unknown>)[c.key] ?? "—")}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

/* ---------------- 分页 ---------------- */
export function Pagination({ page, pageSize, total, onPage }: {
  page: number; pageSize: number; total: number; onPage: (p: number) => void;
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  if (pages <= 1) return null;
  const go = (p: number) => onPage(Math.min(pages, Math.max(1, p)));
  const lo = Math.max(1, page - 2);
  const hi = Math.min(pages, page + 2);
  const nums: number[] = [];
  for (let i = lo; i <= hi; i++) nums.push(i);
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 pt-3 text-sm text-dim">
      <span>共 {total} 条 · 第 {page}/{pages} 页</span>
      <div className="flex items-center gap-1">
        <Button variant="ghost" disabled={page <= 1} onClick={() => go(page - 1)}>上一页</Button>
        {lo > 1 && <button className="min-w-[32px] rounded px-2 py-1 hover:bg-surface" onClick={() => go(1)}>1</button>}
        {lo > 2 && <span className="px-1">…</span>}
        {nums.map((n) => (
          <button key={n} onClick={() => go(n)}
            className={`min-w-[32px] rounded px-2 py-1 ${n === page ? "bg-accent text-white" : "hover:bg-surface"}`}>{n}</button>
        ))}
        {hi < pages - 1 && <span className="px-1">…</span>}
        {hi < pages && <button className="min-w-[32px] rounded px-2 py-1 hover:bg-surface" onClick={() => go(pages)}>{pages}</button>}
        <Button variant="ghost" disabled={page >= pages} onClick={() => go(page + 1)}>下一页</Button>
      </div>
    </div>
  );
}

export interface PageState { page: number; pageSize: number }
export const INIT_PAGE: PageState = { page: 1, pageSize: 20 };

/* ---------------- Modal ---------------- */
export function Modal({ open, onClose, title, children, width = "max-w-lg" }: {
  open: boolean; onClose: () => void; title: ReactNode; children: ReactNode; width?: string;
}) {
  useEffect(() => {
    if (!open) return;
    const h = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-30 grid place-items-center bg-black/50 p-6" onClick={onClose}>
      <div className={`w-full ${width} max-h-[86vh] overflow-y-auto rounded-xl border border-border bg-panel`}
        onClick={(e) => e.stopPropagation()}>
        <header className="flex items-center justify-between border-b border-border px-5 py-3">
          <h2 className="text-base font-semibold">{title}</h2>
          <button onClick={onClose} className="rounded p-1 text-dim hover:text-text">✕</button>
        </header>
        <div className="p-5">{children}</div>
      </div>
    </div>
  );
}

/* ---------------- 表单辅助 ---------------- */
export const inputCls = "w-full rounded-md border border-border bg-surface px-3 py-2 text-sm outline-none focus:border-accent";
export const selectCls = "rounded-md border border-border bg-surface px-2 py-2 text-sm outline-none focus:border-accent";

export function Field({ label, children, className = "mb-3" }: {
  label: string; children: ReactNode; className?: string;
}) {
  return (
    <div className={className}>
      <label className="mb-1 block text-xs text-dim">{label}</label>
      {children}
    </div>
  );
}

export function fmtMoney(cents: number | undefined | null, currency = "USD") {
  try {
    return new Intl.NumberFormat("zh-CN", { style: "currency", currency }).format((cents ?? 0) / 100);
  } catch {
    return `${currency} ${((cents ?? 0) / 100).toFixed(2)}`;
  }
}

export function fmtTime(iso: string | undefined | null) {
  if (!iso) return "—";
  try { return new Date(iso).toLocaleString(); } catch { return "—"; }
}

export const style = {} as Record<string, CSSProperties>;
