import { useQuery } from "@tanstack/react-query";
import { useAuth, type Session } from "@thor/shared";
import { useI18n } from "../i18n";

interface Props {
  workspaceId: string | null;
  applicationId: string | null;
  activeId: string | null;
  onPick: (s: Session) => void;
  onNew: () => void;
}

export function SessionList({ workspaceId, applicationId, activeId, onPick, onNew }: Props) {
  const { user } = useAuth();
  const { t } = useI18n();
  const { data } = useQuery({
    queryKey: ["sessions", workspaceId],
    queryFn: () => user.listSessions(workspaceId!),
    enabled: !!workspaceId && !!applicationId,
  });
  const visibleSessions = data?.filter((s) => s.application_id === applicationId);

  return (
    <div className="flex h-full w-[230px] shrink-0 flex-col border-r border-line bg-white">
      <div className="flex items-center justify-between px-3 py-3">
        <div className="min-w-0">
          <span className="text-[10px] uppercase tracking-widest text-ink-faint">{t("workspace.title")}</span>
          <h3 className="truncate text-sm font-medium">{t("chat.sessions")}</h3>
        </div>
        <button
          onClick={onNew}
          title={t("chat.newSession")}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-cobalt-600 text-white hover:bg-cobalt-700"
        >
          +
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {visibleSessions?.length ? (
          <ul className="animate-stagger">
            {visibleSessions.map((s) => (
              <li key={s.id}>
                <button
                  onClick={() => onPick(s)}
                  className={`block w-full truncate border-l-2 px-3 py-2 text-left text-sm ${
                    activeId === s.id
                      ? "border-cobalt-500 bg-cobalt-50 font-medium text-cobalt-700"
                      : "border-transparent text-ink-dim hover:bg-porcelain-100 hover:text-ink"
                  }`}
                >
                  {s.title || t("chat.untitled")}
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="px-3 py-4 text-xs text-ink-dim">{t("chat.noSessions")}</p>
        )}
      </div>
    </div>
  );
}
