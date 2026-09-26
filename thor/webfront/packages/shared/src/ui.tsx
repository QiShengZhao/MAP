import type { ButtonHTMLAttributes, CSSProperties, ReactNode } from "react";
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
        "map-focus-ring transition disabled:opacity-40 disabled:pointer-events-none",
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
  waiting_children: "text-warn border-warn",
  paused: "text-purple border-purple",
  completed: "text-ok border-ok",
  failed: "text-err border-err",
  cancelled: "text-dim border-border",
};

const STATUS_LABEL: Record<RunStatus, string> = {
  queued: "排队中",
  running: "运行中",
  awaiting_approval: "待审批",
  waiting_children: "等待子任务",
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

export function Card({ children, className, title, desc, actions }: { children: ReactNode; className?: string; title?: ReactNode; desc?: ReactNode; actions?: ReactNode }) {
  return (
    <div className={cn("rounded-lg border border-border bg-panel p-4", className)}>
      {(title || desc || actions) && <header className="mb-3 flex items-start justify-between gap-3"><div>{title && <h2 className="text-sm font-semibold">{title}</h2>}{desc && <p className="mt-0.5 text-xs text-dim">{desc}</p>}</div>{actions && <div className="flex gap-2">{actions}</div>}</header>}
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
      role="status"
    />
  );
}

export function EmptyState({ title, hint, children }: { title: string; hint?: string; children?: ReactNode }) {
  return <StatusPanel status="empty" title={title} description={hint ?? ""} action={children} />;
}

/**
 * 共享数据状态语义。业务端只传 authority 返回的状态，不在组件内猜测或造数。
 * `partial`, `stale`, and `offline` are intentionally first-class states so a
 * degraded response cannot be rendered as a successful empty result.
 */
export type FoundationStatus = "empty" | "loading" | "error" | "forbidden" | "partial" | "stale" | "offline";

const FOUNDATION_STATUS_COPY: Record<FoundationStatus, { title: string; description: string }> = {
  empty: { title: "暂无数据", description: "当前范围没有可显示的记录。" },
  loading: { title: "加载中", description: "正在读取最新数据。" },
  error: { title: "暂时无法加载", description: "数据服务返回错误，请稍后重试。" },
  forbidden: { title: "没有访问权限", description: "当前账号无权查看此内容。" },
  partial: { title: "部分数据可用", description: "部分来源暂不可用，以下内容可能不完整。" },
  stale: { title: "数据可能已过期", description: "这是最近一次成功读取的结果。" },
  offline: { title: "当前处于离线状态", description: "网络恢复后将自动重试，不会伪造新数据。" },
};

export function StatusPanel({ status, title, description, action, className, style, testId }: {
  status: FoundationStatus;
  title?: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  className?: string;
  style?: CSSProperties;
  testId?: string;
}) {
  const copy = FOUNDATION_STATUS_COPY[status];
  const assertive = status === "error" || status === "forbidden";
  const foundationsEnabled = useFeatureFlag(FOUNDATION_FLAG);
  return <section className={cn(foundationsEnabled ? "map-status-panel" : "map-status-panel map-status-panel--legacy", className)} data-foundations={foundationsEnabled ? "enabled" : "legacy"} data-status={status} data-testid={testId} role={assertive ? "alert" : "status"} aria-live={assertive ? "assertive" : "polite"} style={style}>
    {status === "loading" ? <span className="map-status-panel__spinner" aria-hidden="true" /> : <span aria-hidden="true">{status === "empty" ? "◇" : status === "forbidden" ? "⊘" : status === "offline" ? "⌁" : status === "error" ? "!" : status === "partial" ? "◐" : "◷"}</span>}
    <div className="map-status-panel__title">{title ?? copy.title}</div>
    <div className="map-status-panel__description">{description ?? copy.description}</div>
    {action && <div className="map-status-panel__action">{action}</div>}
  </section>;
}

export const FOUNDATION_FLAG = "MAP_PHASE4A_FOUNDATIONS";
export function isFeatureEnabled(name: string, env: Record<string, unknown> = (import.meta as ImportMeta & { env?: Record<string, unknown> }).env ?? {}) {
  const value = env[`VITE_${name}`] ?? env[name];
  return value === true || value === "1" || value === "true";
}
export function useFeatureFlag(name: string, fallback = false) {
  return isFeatureEnabled(name) || fallback;
}
export const featureFlag = { name: FOUNDATION_FLAG, defaultEnabled: false, rollback: "Set VITE_MAP_PHASE4A_FOUNDATIONS=false and redeploy." } as const;
