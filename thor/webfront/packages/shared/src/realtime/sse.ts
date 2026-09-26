import type { ApiClient } from "../api/client";
import type { RunEvent, RunEventType } from "../types";

export const RUN_EVENT_TYPES: RunEventType[] = [
  "run.started",
  "run.paused",
  "run.resumed",
  "run.completed",
  "run.failed",
  "run.cancelled",
  "run.budget_exceeded",
  "model.delta",
  "tool.call",
  "tool.result",
  "tool.blocked",
  "agent.handoff",
  "agent.delegation.created",
  "agent.delegation.waiting",
  "agent.delegation.resumed",
  "agent.delegation.result",
  "approval.required",
  "artifact.created",
];

const TERMINAL: RunEventType[] = [
  "run.completed",
  "run.failed",
  "run.cancelled",
];

export interface RunStreamHandlers {
  onEvent: (e: RunEvent) => void;
  onError?: (err: Event) => void;
  onClose?: () => void;
}

/**
 * 订阅某个 run 的 SSE 实时流。
 * token 走 query（EventSource 不能设 header）。终止事件后自动关闭。
 * 返回关闭函数。
 */
export function subscribeRun(
  api: ApiClient,
  runId: string,
  handlers: RunStreamHandlers,
  lastEventId?: number,
): () => void {
  const token = api.accessToken();
  const url = api.url(`/v1/runs/${runId}/stream`, {
    token,
    // 服务端也支持 Last-Event-ID header；query 作为初次拉取兜底。
    ...(lastEventId !== undefined ? { after_seq: lastEventId } : {}),
  });
  const es = new EventSource(url);
  let closed = false;

  const close = () => {
    if (closed) return;
    closed = true;
    es.close();
    handlers.onClose?.();
  };

  const dispatch = (type: RunEventType) => (ev: MessageEvent) => {
    let data: unknown = ev.data;
    try {
      data = JSON.parse(ev.data);
    } catch {
      /* 保留原始字符串 */
    }
    handlers.onEvent({ seq: Number(ev.lastEventId) || 0, type, data });
    if (TERMINAL.includes(type)) close();
  };

  for (const t of RUN_EVENT_TYPES) {
    es.addEventListener(t, dispatch(t) as EventListener);
  }
  es.onerror = (err) => {
    handlers.onError?.(err);
    // EventSource 会自动重连；仅在已关闭时不再处理。
  };

  return close;
}
