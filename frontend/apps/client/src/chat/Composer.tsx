import { useState } from "react";
import { Button, StatusBadge, type RunStatus } from "@map/shared";

interface Props {
  status: RunStatus | null;
  onSend: (text: string) => void;
  onCancel: () => void;
  busy: boolean;
}

export function Composer({ status, onSend, onCancel, busy }: Props) {
  const [text, setText] = useState("");
  const active = status === "running" || status === "queued" || status === "awaiting_approval";

  function send() {
    const t = text.trim();
    if (!t || busy) return;
    onSend(t);
    setText("");
  }

  return (
    <div className="border-t border-border p-3">
      <div className="rounded-xl border border-border bg-panel p-2">
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send();
          }}
          placeholder="给智能体安排一个任务…"
          className="h-16 w-full resize-none bg-transparent px-2 py-1 outline-none"
        />
        <div className="flex items-center justify-between px-1">
          <div className="flex items-center gap-2 text-xs text-dim">
            <span>Ctrl + Enter 发送</span>
            {status && <StatusBadge status={status} />}
          </div>
          <div className="flex gap-2">
            {active && (
              <Button variant="danger" onClick={onCancel}>
                终止
              </Button>
            )}
            <Button onClick={send} disabled={busy || !text.trim()}>
              发送 ↑
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
