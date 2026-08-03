import { useEffect, useRef, useState } from "react";
import { EmptyState } from "@map/shared";
import type { ChatItem } from "./useRunStream";

function ToolCard({ item }: { item: Extract<ChatItem, { kind: "tool" }> }) {
  const [open, setOpen] = useState(false);
  return (
    <div
      className={`max-w-[78%] self-start overflow-hidden rounded-lg border text-xs ${
        item.failed ? "border-err/50" : "border-border"
      }`}
    >
      <button
        onClick={() => setOpen((v) => !v)}
        className={`w-full bg-surface px-3 py-1.5 text-left ${item.failed ? "text-err" : "text-accent"}`}
      >
        {item.failed ? "⛔" : "🔧"} {item.name} {open ? "▾" : "▸"}
      </button>
      {open && (
        <div className="space-y-2 px-3 py-2 text-dim">
          <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words">
            参数：{JSON.stringify(item.args ?? {}, null, 2)}
          </pre>
          {item.result !== undefined && (
            <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words border-t border-border pt-2">
              结果：{typeof item.result === "string" ? item.result : JSON.stringify(item.result, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

export function MessageList({ items }: { items: ChatItem[] }) {
  const endRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [items]);

  if (!items.length) {
    return (
      <div className="flex h-full items-center justify-center">
        <EmptyState title="今天想完成什么？" hint="描述目标，智能体会规划步骤、调用工具并实时汇报。" />
      </div>
    );
  }

  return (
    <div className="flex flex-1 flex-col gap-3 overflow-y-auto p-4">
      {items.map((it) => {
        if (it.kind === "user")
          return (
            <div key={it.key} className="max-w-[78%] self-end whitespace-pre-wrap break-words rounded-xl bg-accent px-3.5 py-2.5 text-white">
              {it.text}
            </div>
          );
        if (it.kind === "assistant")
          return (
            <div
              key={it.key}
              className={`max-w-[78%] self-start whitespace-pre-wrap break-words rounded-xl border border-border bg-panel px-3.5 py-2.5 ${
                it.streaming ? "typing-cursor" : ""
              }`}
            >
              {it.text}
            </div>
          );
        if (it.kind === "tool") return <ToolCard key={it.key} item={it} />;
        return (
          <div key={it.key} className="self-center text-xs text-dim">
            {it.text}
          </div>
        );
      })}
      <div ref={endRef} />
    </div>
  );
}
