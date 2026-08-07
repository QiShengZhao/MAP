import { useCallback, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiClientError, useAuth, type Session } from "@map/shared";
import { useWorkspace } from "../components/WorkspaceContext";
import { useRunStream, type ChatItem } from "../chat/useRunStream";
import { SessionList } from "../chat/SessionList";
import { MessageList } from "../chat/MessageList";
import { Composer } from "../chat/Composer";
import { SidePanel } from "../chat/SidePanel";

export function ChatPage() {
  const { user } = useAuth();
  const qc = useQueryClient();
  const { workspaceId } = useWorkspace();
  const { items, setItems, runId, status, pushUser, start, reset } = useRunStream();
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const newSession = useCallback(() => {
    reset();
    setSessionId(null);
    setErr("");
  }, [reset]);

  const pickSession = useCallback(
    async (s: Session) => {
      reset();
      setSessionId(s.id);
      try {
        const msgs = await user.listMessages(s.id);
        const textOf = (c: unknown) =>
          typeof c === "string" ? c : ((c as { text?: string })?.text ?? "");
        setItems(
          msgs
            .filter((m) => m.role === "user" || m.role === "assistant")
            .map<ChatItem>((m) =>
              m.role === "user"
                ? { key: m.id, kind: "user", text: textOf(m.content) }
                : { key: m.id, kind: "assistant", text: textOf(m.content), streaming: false },
            ),
        );
      } catch {
        /* 历史加载失败不阻塞新对话 */
      }
    },
    [reset, setItems, user],
  );

  async function send(text: string) {
    if (!workspaceId) {
      setErr("请先选择工作区");
      return;
    }
    setErr("");
    setBusy(true);
    pushUser(text);
    try {
      const res = await user.sendMessage({
        workspace_id: workspaceId,
        session_id: sessionId ?? undefined,
        content: text,
      });
      setSessionId(res.session_id);
      start(res.run_id);
      qc.invalidateQueries({ queryKey: ["sessions", workspaceId] });
    } catch (e) {
      setErr(e instanceof ApiClientError ? e.message : "发送失败");
    } finally {
      setBusy(false);
    }
  }

  async function cancel() {
    if (runId) {
      try {
        await user.cancelRun(runId);
      } catch {
        /* 忽略取消失败 */
      }
    }
  }

  return (
    <div className="flex h-full">
      <SessionList
        workspaceId={workspaceId}
        activeId={sessionId}
        onPick={pickSession}
        onNew={newSession}
      />
      <div className="flex min-w-0 flex-1 flex-col bg-bg">
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div>
            <span className="text-[10px] uppercase tracking-widest text-dim">Agent workspace</span>
            <h2 className="text-base font-medium">智能体对话</h2>
          </div>
          <span className="flex items-center gap-1.5 text-xs text-ok">
            <span className="h-1.5 w-1.5 rounded-full bg-ok" />
            系统就绪
          </span>
        </div>
        <MessageList items={items} />
        {err && <p className="px-4 text-sm text-err">{err}</p>}
        <Composer status={status} onSend={send} onCancel={cancel} busy={busy} />
      </div>
      <SidePanel runId={runId} />
    </div>
  );
}
