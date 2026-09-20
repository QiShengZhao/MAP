import { useCallback, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { ApiClientError, useAuth, type Session } from "@thor/shared";
import { useWorkspace } from "../components/WorkspaceContext";
import { Drawer } from "../components/Drawer";
import { useI18n } from "../i18n";
import { useRunStream, type ChatItem } from "../chat/useRunStream";
import { SessionList } from "../chat/SessionList";
import { MessageList } from "../chat/MessageList";
import { Composer } from "../chat/Composer";
import { SidePanel } from "../chat/SidePanel";

export function ChatPage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const qc = useQueryClient();
  const { workspaceId } = useWorkspace();
  const { menuOpen, setMenuOpen } = useOutletContext<{ menuOpen: boolean; setMenuOpen: (v: boolean) => void }>();
  const [panelOpen, setPanelOpen] = useState(false);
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
      setMenuOpen(false);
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
    [reset, setItems, user, setMenuOpen],
  );

  async function send(text: string) {
    if (!workspaceId) {
      setErr(t("workspace.notSelected"));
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
      setErr(e instanceof ApiClientError ? e.message : t("chat.sendFailed"));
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
      {/* 桌面/平板：常驻会话列表 */}
      <div className="hidden lg:block">
        <SessionList
          workspaceId={workspaceId}
          activeId={sessionId}
          onPick={pickSession}
          onNew={newSession}
        />
      </div>
      {/* 手机：会话列表抽屉 */}
      <Drawer open={menuOpen} onClose={() => setMenuOpen(false)} side="left" title={t("chat.sessions")}>
        <SessionList
          workspaceId={workspaceId}
          activeId={sessionId}
          onPick={pickSession}
          onNew={newSession}
        />
      </Drawer>

      <div className="flex min-w-0 flex-1 flex-col bg-porcelain">
        <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-3 sm:px-4">
          <div className="min-w-0">
            <span className="text-[10px] uppercase tracking-widest text-ink-faint">{t("chat.subtitle")}</span>
            <h2 className="font-serif text-base font-semibold">{t("chat.title")}</h2>
          </div>
          <div className="flex items-center gap-2">
            <span className="flex items-center gap-1.5 text-xs text-jade">
              <span className="h-1.5 w-1.5 rounded-full bg-jade" />
              <span className="hidden sm:inline">{t("chat.ready")}</span>
            </span>
            <button
              onClick={() => setPanelOpen(true)}
              aria-label="Panel"
              className="flex h-9 w-9 items-center justify-center rounded-md border border-line text-ink-dim hover:bg-porcelain-100 lg:hidden"
            >
              ▤
            </button>
          </div>
        </div>
        <MessageList items={items} />
        {err && <p className="px-4 text-sm text-err">{err}</p>}
        <Composer status={status} onSend={send} onCancel={cancel} busy={busy} />
      </div>

      {/* 桌面：侧栏常驻 */}
      <div className="hidden lg:block">
        <SidePanel runId={runId} />
      </div>
      {/* 平板/手机：侧栏抽屉 */}
      <Drawer open={panelOpen} onClose={() => setPanelOpen(false)} side="right" title={t("side.budget")}>
        <SidePanel runId={runId} />
      </Drawer>
    </div>
  );
}
