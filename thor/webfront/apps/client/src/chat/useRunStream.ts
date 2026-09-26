import { useCallback, useEffect, useRef, useState } from "react";
import { subscribeRun, useAuth, type RunEvent, type RunStatus } from "@thor/shared";
import { useI18n } from "../i18n";
import { delegationStatus, reduceDelegationNotice } from "./delegationState";

export type ChatItem =
  | { key: string; kind: "user"; text: string }
  | { key: string; kind: "assistant"; text: string; streaming: boolean }
  | {
      key: string;
      kind: "tool";
      id: string;
      name: string;
      args: unknown;
      result?: unknown;
      failed?: boolean;
    }
  | { key: string; kind: "event"; text: string; seq?: number };

export interface PendingApproval {
  approval_id: string;
  tool: string;
  args: Record<string, unknown>;
}

let seqCounter = 0;
const nextKey = () => `it-${Date.now()}-${seqCounter++}`;

const STATUS_EVENT: Record<string, RunStatus> = {
  "run.started": "running",
  "run.paused": "paused",
  "run.resumed": "running",
  "run.completed": "completed",
  "run.failed": "failed",
  "run.cancelled": "cancelled",
};

/** 管理单个 run 的 SSE 订阅，把事件流规约成聊天条目。 */
export function useRunStream() {
  const { api } = useAuth();
  const { t } = useI18n();
  const [items, setItems] = useState<ChatItem[]>([]);
  const [runId, setRunId] = useState<string | null>(null);
  const [status, setStatus] = useState<RunStatus | null>(null);
  const [approval, setApproval] = useState<PendingApproval | null>(null);
  const closeRef = useRef<(() => void) | null>(null);

  const reset = useCallback(() => {
    closeRef.current?.();
    closeRef.current = null;
    setItems([]);
    setRunId(null);
    setStatus(null);
    setApproval(null);
  }, []);

  const pushUser = useCallback((text: string) => {
    setItems((prev) => [...prev, { key: nextKey(), kind: "user", text }]);
  }, []);

  const applyEvent = useCallback(
    (e: RunEvent) => {
      const data = (e.data ?? {}) as Record<string, unknown>;
      setItems((prev) => {
        if (e.type.startsWith("agent.delegation.")) {
          const target = String(data.target ?? "agent");
          const state = String(data.status ?? "unknown");
          const label = e.type === "agent.delegation.created"
            ? t("chat.delegationCreated", { target })
            : e.type === "agent.delegation.waiting"
              ? t("chat.delegationWaiting", { target })
              : e.type === "agent.delegation.resumed"
                ? t("chat.delegationResumed", { target })
                : t("chat.delegationResult", { target, state });
          return reduceDelegationNotice(prev, e, label);
        }
        const next = [...prev];
        switch (e.type) {
          case "model.delta": {
            const text = String(data.text ?? data.delta ?? "");
            const last = next[next.length - 1];
            if (last && last.kind === "assistant" && last.streaming) {
              next[next.length - 1] = { ...last, text: last.text + text };
            } else {
              next.push({ key: nextKey(), kind: "assistant", text, streaming: true });
            }
            break;
          }
          case "tool.call":
            next.push({
              key: nextKey(),
              kind: "tool",
              id: String(data.id ?? data.tool_call_id ?? nextKey()),
              name: String(data.name ?? data.tool ?? "tool"),
              args: data.args ?? data.arguments,
            });
            break;
          case "tool.result":
          case "tool.blocked": {
            const id = String(data.id ?? data.tool_call_id ?? "");
            const idx = next.findLastIndex((it) => it.kind === "tool" && it.id === id);
            if (idx >= 0 && next[idx].kind === "tool") {
              next[idx] = {
                ...(next[idx] as Extract<ChatItem, { kind: "tool" }>),
                result: data.result ?? data.error ?? data,
                failed: e.type === "tool.blocked" || Boolean(data.error),
              };
            }
            break;
          }
          case "agent.handoff":
            next.push({ key: nextKey(), kind: "event", text: t("chat.handoffTo", { to: String(data.to ?? "agent") }) });
            break;
          case "artifact.created":
            next.push({ key: nextKey(), kind: "event", text: t("chat.artifactCreated", { name: String(data.name ?? "artifact") }) });
            break;
          case "run.budget_exceeded":
            next.push({ key: nextKey(), kind: "event", text: t("chat.budgetExceeded") });
            break;
          default:
            break;
        }
        if (e.type in STATUS_EVENT && STATUS_EVENT[e.type] !== "running") {
          const last = next[next.length - 1];
          if (last && last.kind === "assistant" && last.streaming) {
            next[next.length - 1] = { ...last, streaming: false };
          }
        }
        return next;
      });

      if (e.type === "approval.required") {
        setApproval({
          approval_id: String(data.approval_id ?? data.id ?? ""),
          tool: String(data.tool ?? data.name ?? ""),
          args: (data.args ?? {}) as Record<string, unknown>,
        });
        setStatus("awaiting_approval");
      }
      if (e.type in STATUS_EVENT) setStatus(STATUS_EVENT[e.type]);
      const delegatedStatus = delegationStatus(e.type);
      if (delegatedStatus) setStatus(delegatedStatus);
      if (e.type === "run.resumed") setApproval(null);
    },
    [t],
  );

  const start = useCallback(
    (id: string) => {
      closeRef.current?.();
      setRunId(id);
      setStatus("queued");
      closeRef.current = subscribeRun(api, id, {
        onEvent: applyEvent,
        onClose: () => {
          setItems((prev) => {
            const last = prev[prev.length - 1];
            if (last && last.kind === "assistant" && last.streaming) {
              const next = [...prev];
              next[next.length - 1] = { ...last, streaming: false };
              return next;
            }
            return prev;
          });
        },
      });
    },
    [api, applyEvent],
  );

  useEffect(() => () => closeRef.current?.(), []);

  return { items, setItems, runId, status, approval, setApproval, pushUser, start, reset };
}
