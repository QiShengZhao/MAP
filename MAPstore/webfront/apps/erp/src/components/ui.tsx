// ERP 通用 UI 组件体系：Card / PageHeader / Stat / Badge / Table(状态化) /
// Modal / Toast / Loading / Empty / ErrorBox —— 统一产品级交互，消除"架子感"。
import { cloneElement, isValidElement, useId, useRef, createContext, useCallback, useContext, useLayoutEffect, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";
import { X } from "lucide-react";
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
  const notices = (
    <div className="pointer-events-none fixed right-4 top-4 z-50 flex w-80 flex-col gap-2">
      {items.map((i) => (
        <div key={i.id} role={i.kind === "err" ? "alert" : "status"}
          className={`pointer-events-auto rounded-xl border px-4 py-3 text-sm shadow-lg backdrop-blur-xl ${
            i.kind === "ok"
              ? "border-ok/25 bg-white/85 text-ok"
              : "border-err/25 bg-white/85 text-err"}`}>
          {i.text}
        </div>
      ))}
    </div>
  );
  // Native dialogs render above the document, including notifications.
  const drawer = items.length ? document.querySelector("dialog[open]") : null;
  return (
    <ToastCtx.Provider value={{ ok: (t) => push("ok", t), err: (t) => push("err", t) }}>
      {children}
      {drawer ? createPortal(notices, drawer) : notices}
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
        <header className="flex items-center justify-between gap-3 px-5 py-4">
          <div>
            {title && <h2 className="text-[15px] font-semibold">{title}</h2>}
            {desc && <p className="mt-0.5 text-xs text-dim">{desc}</p>}
          </div>
          {actions && <div className="flex flex-wrap items-center justify-end gap-2">{actions}</div>}
        </header>
      )}
      <div className={bodyClass || (title || actions ? "px-5 pb-5 pt-1" : "p-5")}>{children}</div>
    </section>
  );
}

export function PageHeader({ title, desc, actions }: {
  title: ReactNode; desc?: ReactNode; actions?: ReactNode;
}) {
  // Workspaces own navigation; page headers stay in the content flow.
  return (
    <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 className="text-[22px] font-semibold leading-8 tracking-tight">{title}</h1>
        {desc && <p className="mt-1 text-[13px] text-dim">{desc}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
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
  return to ? <Link to={to} className={cls}>{inner}</Link> : <div className={cls}>{inner}</div>;
}

export function Badge({ tone = "neutral", children }: {
  tone?: "accent" | "err" | "warn" | "neutral"; children: ReactNode;
}) {
  const map = {
    accent: "bg-blue-50 text-blue-700",
    err: "bg-rose-50 text-err",
    warn: "bg-amber-50 text-amber-800",
    neutral: "bg-surface text-dim",
  };
  return <span className={`inline-block rounded-md px-2 py-0.5 text-xs font-medium ${map[tone]}`}>{children}</span>;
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
  return <StatusPanel status="empty" title={label} description="" />;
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
  /** 操作列保持可见，避免依赖鼠标悬停。 */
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
    <div className="overflow-x-auto rounded-xl border border-border bg-panel shadow-sm">
      {loading ? (
        <Loading />
      ) : error ? (
        <ErrorBox msg={error} onRetry={onRetry} />
      ) : rows.length === 0 ? (
        <Empty label={empty} />
      ) : (
        <table className="w-full text-[13px]">
          <thead>
            <tr>
              {cols.map((c) => (
                <th key={c.key} scope="col" style={{ width: c.width }} className={`px-2 py-3 text-left xl:px-4 ${c.className ?? ""}`}>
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
                  <td key={c.key} className={`px-2 py-3 align-middle xl:px-4 ${c.className ?? ""}`}>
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
          <button key={n} aria-current={n === page ? "page" : undefined} onClick={() => go(n)}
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

/* ---------------- 右侧对话框 ---------------- */
export function Modal({ open, onClose, title, children, width = "max-w-lg" }: {
  open: boolean; onClose: () => void; title: ReactNode; children: ReactNode; width?: string;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useId();
  useLayoutEffect(() => {
    const node = dialog.current;
    if (!open || !node) return;
    const opener = document.activeElement;
    node.showModal();
    return () => {
      node.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus({ preventScroll: true });
    };
  }, [open]);
  if (!open) return null;
  return (
    <dialog ref={dialog} aria-labelledby={heading} onCancel={event => { event.preventDefault(); onClose(); }}
      className="fixed inset-0 m-0 h-full max-h-none w-full max-w-none animate-fade-in bg-transparent text-text backdrop:bg-slate-950/35"
      onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
      <div className={`absolute inset-y-0 right-0 flex w-full max-h-full animate-slide-in-right flex-col rounded-l-2xl border-l border-border bg-panel shadow-2xl ${width}`}>
        <header className="flex shrink-0 items-center justify-between gap-2 border-b border-border px-6 py-4">
          <h2 id={heading} className="text-base font-semibold tracking-tight">{title}</h2>
          <button type="button" aria-label="关闭" onClick={onClose} className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-dim transition-colors hover:bg-surface hover:text-text"><X size={18} aria-hidden="true" /></button>
        </header>
        <div className="flex-1 overflow-y-auto px-6 py-5">{children}</div>
      </div>
    </dialog>
  );
}

/* ---------------- 表单辅助 ---------------- */
export const inputCls = "w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-text outline-none transition-shadow placeholder:text-slate-500 focus:border-accent focus:shadow-focus";
export const selectCls = "rounded-lg border border-slate-300 bg-white px-2 py-2 text-sm text-text outline-none transition-shadow focus:border-accent focus:shadow-focus";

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
