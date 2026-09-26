import { useState } from "react";
import { Button, type RunStatus } from "@thor/shared";
import { useI18n } from "../i18n";
import { isRunActive } from "./delegationState";

interface Props {
  status: RunStatus | null;
  onSend: (text: string) => void;
  onCancel: () => void;
  busy: boolean;
  disabled?: boolean;
}

export function Composer({ status, onSend, onCancel, busy, disabled = false }: Props) {
  const { t } = useI18n();
  const [text, setText] = useState("");
  const active = isRunActive(status);

  function send() {
    const v = text.trim();
    if (!v || busy || disabled) return;
    onSend(v);
    setText("");
  }

  return (
    <div className="border-t border-line bg-white p-3">
      <div className="rounded-xl border border-line bg-porcelain p-2 shadow-card">
        <textarea
          value={text}
          disabled={disabled}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send();
          }}
          placeholder={t("chat.placeholder")}
          className="h-16 w-full resize-none bg-transparent px-2 py-1 outline-none"
        />
        <div className="flex items-center justify-between gap-2 px-1">
          <div className="flex min-w-0 items-center gap-2 text-xs text-ink-faint">
            <span className="hidden sm:inline">{t("chat.ctrlEnter")}</span>
            {status && (
              <span className="truncate rounded-full border border-line px-2 py-0.5 text-[11px] capitalize text-ink-dim">
                {status.replace(/_/g, " ")}
              </span>
            )}
          </div>
          <div className="flex shrink-0 gap-2">
            {active && (
              <Button variant="danger" onClick={onCancel} className="min-h-11">
                {t("chat.stop")}
              </Button>
            )}
            <Button onClick={send} disabled={busy || disabled || !text.trim()} className="min-h-11">
              {t("common.send")} ↑
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
