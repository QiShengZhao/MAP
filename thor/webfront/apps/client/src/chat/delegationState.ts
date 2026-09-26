import type { RunEvent, RunStatus } from "@thor/shared";
import type { ChatItem } from "./useRunStream";

const DELEGATION_TYPES = new Set([
  "agent.delegation.created",
  "agent.delegation.waiting",
  "agent.delegation.resumed",
  "agent.delegation.result",
]);

/** One stable notice per persisted wait/child pair, replay-safe by SSE sequence. */
export function reduceDelegationNotice(
  items: ChatItem[], event: RunEvent, text: string,
): ChatItem[] {
  if (!DELEGATION_TYPES.has(event.type) || !Number.isInteger(event.seq)) return items;
  const data = event.data && typeof event.data === "object"
    ? event.data as Record<string, unknown> : {};
  const childId = String(data.child_run_id ?? "").trim();
  const waitId = String(data.wait_id ?? "").trim();
  if (!childId || !waitId) return items;
  const key = `delegation:${waitId}:${childId}`;
  const index = items.findIndex((item) => item.key === key);
  if (index >= 0 && items[index].kind === "event"
      && (items[index].seq ?? -1) >= event.seq) return items;
  const notice: ChatItem = { key, kind: "event", text, seq: event.seq };
  if (index < 0) return [...items, notice];
  const next = [...items];
  next[index] = notice;
  return next;
}

export function delegationStatus(type: string): RunStatus | null {
  if (type === "agent.delegation.waiting") return "waiting_children";
  if (type === "agent.delegation.resumed") return "running";
  return null;
}

export function isRunActive(status: RunStatus | null): boolean {
  return status === "queued" || status === "running"
    || status === "awaiting_approval" || status === "waiting_children";
}
