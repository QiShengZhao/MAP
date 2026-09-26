import { useCallback, useEffect, useRef, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, useAuth, type Session } from "@thor/shared";
import { useWorkspace } from "../components/WorkspaceContext";
import { Drawer } from "../components/Drawer";
import { useI18n } from "../i18n";
import { useRunStream, type ChatItem } from "../chat/useRunStream";
import { SessionList } from "../chat/SessionList";
import { MessageList } from "../chat/MessageList";
import { Composer } from "../chat/Composer";
import { SidePanel } from "../chat/SidePanel";
import { chooseApplicationId } from "../chat/applicationSelection";

export function ChatPage() {
  const { user, session } = useAuth();
  const { t } = useI18n();
  const qc = useQueryClient();
  const { workspaceId } = useWorkspace();
  const { menuOpen, setMenuOpen } = useOutletContext<{ menuOpen: boolean; setMenuOpen: (v: boolean) => void }>();
  const [panelOpen, setPanelOpen] = useState(false);
  const { items, setItems, runId, status, pushUser, start, reset } = useRunStream();
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [selectedApplicationId, setSelectedApplicationId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const requestEpoch = useRef(0);
  const catalog = useQuery({
    queryKey: ["chat-applications", session?.tenantId],
    queryFn: () => user.listApplications(),
    enabled: !!session?.tenantId,
  });
  const applications = catalog.data?.applications ?? [];
  const applicationId = chooseApplicationId(selectedApplicationId, applications);
  const scopeKey = `${session?.tenantId ?? ""}:${workspaceId ?? ""}:${applicationId ?? ""}`;
  const scopeRef = useRef(scopeKey);
  scopeRef.current = scopeKey;

  useEffect(() => {
    requestEpoch.current += 1;
    reset();
    setSessionId(null);
    setErr("");
  }, [scopeKey, reset]);

  const newSession = useCallback(() => {
    requestEpoch.current += 1;
    reset();
    setSessionId(null);
    setErr("");
  }, [reset]);

  const pickSession = useCallback(
    async (s: Session) => {
      if (s.application_id !== applicationId) return;
      const epoch = ++requestEpoch.current;
      const requestedScope = scopeRef.current;
      reset();
      setSessionId(s.id);
      setMenuOpen(false);
      try {
        const msgs = await user.listMessages(s.id);
        if (epoch !== requestEpoch.current || requestedScope !== scopeRef.current) return;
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
    [applicationId, reset, setItems, user, setMenuOpen],
  );

  async function send(text: string) {
    if (!applicationId || catalog.isLoading || catalog.isError) {
      setErr(catalog.isError ? t("chat.applicationLoadFailed") : t("chat.noApplications"));
      return;
    }
    if (!workspaceId) {
      setErr(t("workspace.notSelected"));
      return;
    }
    setErr("");
    setBusy(true);
    const epoch = requestEpoch.current;
    const requestedScope = scopeRef.current;
    pushUser(text);
    try {
      const res = await user.sendMessage({
        workspace_id: workspaceId,
        session_id: sessionId ?? undefined,
        application_id: applicationId,
        content: text,
      });
      if (epoch !== requestEpoch.current || requestedScope !== scopeRef.current) return;
      setSessionId(res.session_id);
      start(res.run_id);
      qc.invalidateQueries({ queryKey: ["sessions", workspaceId] });
    } catch (e) {
      if (epoch === requestEpoch.current && requestedScope === scopeRef.current) {
        setErr(e instanceof ApiClientError ? e.message : t("chat.sendFailed"));
      }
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
          applicationId={applicationId}
          activeId={sessionId}
          onPick={pickSession}
          onNew={newSession}
        />
      </div>
      {/* 手机：会话列表抽屉 */}
      <Drawer open={menuOpen} onClose={() => setMenuOpen(false)} side="left" title={t("chat.sessions")}>
        <SessionList
          workspaceId={workspaceId}
          applicationId={applicationId}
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
            <label className="flex min-w-0 flex-col text-xs text-ink-dim">
              <span>{t("chat.application")}</span>
              <select
                value={applicationId ?? ""}
                onChange={(event) => {
                  requestEpoch.current += 1;
                  setSelectedApplicationId(event.target.value);
                  newSession();
                }}
                disabled={catalog.isLoading || catalog.isError || applications.length === 0}
                className="h-9 max-w-36 rounded-md border border-line bg-white px-2 text-sm text-ink sm:max-w-48"
              >
                {!applicationId && <option value="">{t("chat.noApplications")}</option>}
                {applications.map((app) => (
                  <option key={app.application_id} value={app.application_id}>{app.name}</option>
                ))}
              </select>
            </label>
            <span className="flex items-center gap-1.5 text-xs text-jade">
              <span className="h-1.5 w-1.5 rounded-full bg-jade" />
              <span className="hidden sm:inline">{applicationId ? t("chat.ready") : t("chat.applicationUnavailable")}</span>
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
        {catalog.isLoading && <p className="px-4 text-sm text-ink-dim">{t("chat.applicationLoading")}</p>}
        {catalog.isError && <p className="px-4 text-sm text-err" role="alert">{t("chat.applicationLoadFailed")}</p>}
        {!catalog.isLoading && !catalog.isError && applications.length === 0 && (
          <p className="px-4 text-sm text-ink-dim">{t("chat.noApplications")}</p>
        )}
        {err && <p className="px-4 text-sm text-err" role="alert">{err}</p>}
        <Composer status={status} onSend={send} onCancel={cancel} busy={busy}
          disabled={!workspaceId || !applicationId || catalog.isLoading || catalog.isError} />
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
