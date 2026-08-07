import type { ButtonHTMLAttributes, ReactNode } from "react";
import type { RunStatus } from "./types";

/** className 拼接工具（过滤假值）。 */
export function cn(...parts: Array<string | false | null | undefined>): string {
  return parts.filter(Boolean).join(" ");
}

const VARIANTS = {
  primary: "bg-accent text-white hover:brightness-110",
  ghost: "bg-transparent text-dim border border-border hover:bg-surface hover:text-text",
  danger: "bg-err text-white hover:brightness-110",
  subtle: "bg-surface text-text hover:brightness-125",
} as const;

export function Button({
  variant = "primary",
  className,
  children,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: keyof typeof VARIANTS;
}) {
  return (
    <button
      className={cn(
        "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm font-medium",
        "transition disabled:opacity-40 disabled:pointer-events-none",
        VARIANTS[variant],
        className,
      )}
      {...rest}
    >
      {children}
    </button>
  );
}

const STATUS_COLOR: Record<RunStatus, string> = {
  queued: "text-bluegrey border-bluegrey",
  running: "text-accent border-accent",
  awaiting_approval: "text-warn border-warn",
  paused: "text-purple border-purple",
  completed: "text-ok border-ok",
  failed: "text-err border-err",
  cancelled: "text-dim border-border",
};

const STATUS_LABEL: Record<RunStatus, string> = {
  queued: "排队中",
  running: "运行中",
  awaiting_approval: "待审批",
  paused: "已暂停",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

export function StatusBadge({ status }: { status: RunStatus }) {
  return (
    <span
      className={cn(
        "inline-block rounded-full border px-2 py-0.5 text-[11px]",
        STATUS_COLOR[status] ?? "text-dim border-border",
      )}
    >
      {STATUS_LABEL[status] ?? status}
    </span>
  );
}

export function Card({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cn("rounded-lg border border-border bg-panel p-4", className)}>
      {children}
    </div>
  );
}

export function Spinner({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        "inline-block h-4 w-4 animate-spin rounded-full border-2 border-border border-t-accent",
        className,
      )}
      aria-label="加载中"
    />
  );
}

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 py-16 text-center text-dim">
      <div className="text-3xl opacity-60">✦</div>
      <p className="text-sm text-text">{title}</p>
      {hint && <p className="text-xs">{hint}</p>}
    </div>
  );
}
