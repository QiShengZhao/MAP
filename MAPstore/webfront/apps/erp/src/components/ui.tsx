// ERP 通用 UI 组件体系：Card / PageHeader / Stat / Badge / Table(状态化) /
// Modal / Toast / Loading / Empty / ErrorBox —— 统一产品级交互，消除"架子感"。
import { cloneElement, isValidElement, useId, createContext, useCallback, useContext, useEffect, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { Button, StatusPanel } from "@shop/shared";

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
            className={`pointer-events-auto rounded-xl border px-4 py-3 text-sm shadow-lg backdrop-blur-xl ${
              i.kind === "ok"
                ? "border-ok/25 bg-white/85 text-ok"
                : "border-err/25 bg-white/85 text-err"}`}>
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
    <section className={`rounded-xl border border-border bg-panel shadow-sm ${className}`}>
      {(title || actions) && (
        <header className="flex items-center justify-between px-5 py-4">
          <div>
            <h2 className="text-sm font-semibold">{title}</h2>
            {desc && <p className="mt-0.5 text-xs text-dim">{desc}</p>}
          </div>
          {actions && <div className="flex gap-2">{actions}</div>}
        </header>
      )}
      <div className={`px-5 pb-5 pt-1 ${bodyClass}`}>{children}</div>
    </section>
  );
}

export function PageHeader({ title, desc, actions }: {
  title: ReactNode; desc?: ReactNode; actions?: ReactNode;
}) {
  // Workspaces own navigation; page headers stay in the content flow.
  return (
    <div className="mb-5 flex items-start justify-between gap-5 border-b border-border/70 pb-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        {desc && <p className="mt-0.5 text-sm text-dim">{desc}</p>}
      </div>
      {actions && <div className="flex w-full flex-wrap gap-2 sm:w-auto">{actions}</div>}
    </div>
  );
}

export function Stat({ label, value, sub, to, trend }: {
  label: string; value: ReactNode; sub?: ReactNode; to?: string; trend?: number;
}) {
  const inner = (
    <>
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs text-dim">{label}</p>
        {typeof trend === "number" && trend !== 0 && (
          <span className={`tnum flex items-center gap-0.5 text-xs font-medium ${trend > 0 ? "text-ok" : "text-err"}`}>
            <svg width="9" height="9" viewBox="0 0 9 9" fill="none" aria-hidden>
              {trend > 0
                ? <path d="M4.5 1L8 6H1L4.5 1Z" fill="currentColor" />
                : <path d="M4.5 8L1 3H8L4.5 8Z" fill="currentColor" />}
            </svg>
            {Math.abs(trend)}%
          </span>
        )}
      </div>
      <p className="tnum mt-1.5 text-[26px] font-semibold leading-tight tracking-tight">{value}</p>
      {sub && <p className="mt-1 text-[11px] text-dim">{sub}</p>}
    </>
  );
  const cls = "block rounded-xl border border-border bg-panel p-4 transition hover:border-accent/50 hover:shadow-sm";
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
  const bad = ["failed", "booking_failed", "cancelled"];
  if (ok.includes(s)) return "accent";
  if (bad.includes(s)) return "err";
  if (["pending", "processing", "partial", "booking_partial", "issued", "draft", "printed"].includes(s)) return "warn";
  return "neutral";
}

export function Loading({ label = "加载中…" }: { label?: string }) {
  return <StatusPanel status="loading" title={label} />;
}

export function Empty({ label = "暂无数据" }: { label?: string }) {
  return <StatusPanel status="empty" title={label} />;
}

export function ErrorBox({ msg, onRetry }: { msg: string; onRetry?: () => void }) {
  return <StatusPanel status="error" description={msg} action={onRetry && <Button variant="ghost" onClick={onRetry}>重试</Button>} />;
}

/* ---------------- 状态化表格 ---------------- */
export interface Col<T> {
  key: string;
  label: ReactNode;
  render?: (row: T, index: number) => ReactNode;
  width?: string;
  className?: string;
  /** 操作列：默认隐藏，悬停该行时淡出（减少视觉噪点） */
  action?: boolean;
}

export function Table<T>({ cols, rows, loading, error, empty, onRetry, rowKey, onRowClick }: {
  cols: Col<T>[];
  rows: T[];
  loading?: boolean;
  error?: string | null;
  empty?: string;
  onRetry?: () => void;
  rowKey: (r: T, index: number) => string;
  onRowClick?: (row: T, index: number) => void;
}) {
  return (
    // 横向滚动条已全局隐藏，窄屏自适应；触控板仍可横滑
    <div className="overflow-x-auto rounded-xl border border-border bg-panel shadow-sm">
      {loading ? (
        <Loading />
      ) : error ? (
        <ErrorBox msg={error} onRetry={onRetry} />
      ) : rows.length === 0 ? (
        <Empty label={empty} />
      ) : (
        <table className="w-full text-sm">
          <thead>
            <tr>
              {cols.map((c) => (
                <th key={c.key} className={`px-4 py-3 text-left first:rounded-tl-xl last:rounded-tr-xl ${c.width ? `w-[${c.width}]` : ""} ${c.className ?? ""}`}>
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, idx) => (
              <tr key={rowKey(r, idx)} onClick={onRowClick ? () => onRowClick(r, idx) : undefined}
                className={`border-t border-border/60 ${onRowClick ? "cursor-pointer transition-colors hover:bg-surface" : ""}`}>
                {cols.map((c) => (
                  <td key={c.key} className={`px-4 py-3 align-middle ${c.className ?? ""}`}>
                    {c.action ? (
                      <span className="row-actions">{c.render ? c.render(r, idx) : String((r as Record<string, unknown>)[c.key] ?? "—")}</span>
                    ) : c.render ? (
                      c.render(r, idx)
                    ) : (
                      String((r as Record<string, unknown>)[c.key] ?? "—")
                    )}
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

/* ---------------- Slide-over 弹窗（右侧推出 + 毛玻璃） ---------------- */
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
    <div className="fixed inset-0 z-30 animate-fade-in bg-black/40" onClick={onClose}>
      <div className={`absolute inset-y-0 right-0 flex w-full max-h-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl ${width}`}
        onClick={(e) => e.stopPropagation()}>
        <header className="flex shrink-0 items-center justify-between px-6 py-4">
          <h2 className="text-base font-semibold tracking-tight">{title}</h2>
          <button onClick={onClose} className="flex h-7 w-7 items-center justify-center rounded-full text-dim transition-colors hover:bg-surface hover:text-text">✕</button>
        </header>
        <div className="flex-1 overflow-y-auto px-6 pb-6">{children}</div>
      </div>
    </div>
  );
}

/* ---------------- 表单辅助 ---------------- */
// 极浅灰全边框 + iOS 聚焦外发光
export const inputCls = "w-full rounded-lg border border-border bg-white px-3 py-2 text-sm text-text outline-none transition-shadow placeholder:text-dim/70 focus:border-accent focus:shadow-focus";
export const selectCls = "rounded-lg border border-border bg-white px-2 py-2 text-sm text-text outline-none transition-shadow focus:border-accent focus:shadow-focus";

export function Field({ label, children, className = "mb-3" }: {
  label: string; children: ReactNode; className?: string;
}) {
  const generatedId = useId();
  const control = isValidElement<{id?:string}>(children) && typeof children.type === "string" && ["input", "select", "textarea"].includes(children.type) ? children : null;
  const id = control?.props.id || generatedId;
  return (
    <div className={className}>
      <label htmlFor={control ? id : undefined} className="mb-1 block text-xs text-dim">{label}</label>
      {control ? cloneElement(control, {id}) : children}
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
