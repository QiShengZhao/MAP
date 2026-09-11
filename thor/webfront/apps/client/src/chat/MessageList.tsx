import { useEffect, useRef, useState } from "react";
import { EmptyState } from "@thor/shared";
import { useI18n } from "../i18n";
import type { ChatItem } from "./useRunStream";

function ToolCard({ item }: { item: Extract<ChatItem, { kind: "tool" }> }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <div
      className={`max-w-[88%] self-start overflow-hidden rounded-xl border text-xs shadow-card ${
        item.failed ? "border-err/50" : "border-line"
      }`}
    >
      <button
        onClick={() => setOpen((v) => !v)}
        className={`w-full bg-porcelain-100 px-3 py-1.5 text-left ${item.failed ? "text-err" : "text-cobalt-700"}`}
      >
        {item.failed ? "⛔" : "🔧"} {item.name} {open ? "▾" : "▸"}
      </button>
      {open && (
        <div className="space-y-2 bg-white px-3 py-2 text-ink-dim">
          <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words">
            {t("chat.toolArgs")}{JSON.stringify(item.args ?? {}, null, 2)}
          </pre>
          {item.result !== undefined && (
            <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words border-t border-line pt-2">
              {t("chat.toolResult")}{typeof item.result === "string" ? item.result : JSON.stringify(item.result, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

export function MessageList({ items }: { items: ChatItem[] }) {
  const { t } = useI18n();
  const endRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [items]);

  if (!items.length) {
    return (
      <div className="flex h-full items-center justify-center px-4">
        <EmptyState title={t("chat.emptyTitle")} hint={t("chat.emptyHint")} />
      </div>
    );
  }

  return (
    <div className="flex flex-1 flex-col gap-3 overflow-y-auto p-4">
      {items.map((it) => {
        if (it.kind === "user")
          return (
            <div key={it.key} className="max-w-[88%] self-end whitespace-pre-wrap break-words rounded-xl rounded-br-sm bg-cobalt-600 px-3.5 py-2.5 text-white shadow-card sm:max-w-[78%]">
              {it.text}
            </div>
          );
        if (it.kind === "assistant")
          return (
            <div
              key={it.key}
              className={`max-w-[88%] self-start whitespace-pre-wrap break-words rounded-xl rounded-bl-sm border border-line bg-white px-3.5 py-2.5 shadow-card sm:max-w-[78%] ${
                it.streaming ? "typing-cursor" : ""
              }`}
            >
              {it.text}
            </div>
          );
        if (it.kind === "tool") return <ToolCard key={it.key} item={it} />;
        return (
          <div key={it.key} className="self-center text-xs text-ink-faint">
            {it.text}
          </div>
        );
      })}
      <div ref={endRef} />
    </div>
  );
}
