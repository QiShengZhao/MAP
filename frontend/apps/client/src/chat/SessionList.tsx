import { useQuery } from "@tanstack/react-query";
import { useAuth, type Session } from "@map/shared";

interface Props {
  workspaceId: string | null;
  activeId: string | null;
  onPick: (s: Session) => void;
  onNew: () => void;
}

export function SessionList({ workspaceId, activeId, onPick, onNew }: Props) {
  const { user } = useAuth();
  const { data } = useQuery({
    queryKey: ["sessions", workspaceId],
    queryFn: () => user.listSessions(workspaceId!),
    enabled: !!workspaceId,
  });

  return (
    <div className="flex w-[230px] shrink-0 flex-col border-r border-border bg-panel">
      <div className="flex items-center justify-between px-3 py-3">
        <div>
          <span className="text-[10px] uppercase tracking-widest text-dim">Workspace</span>
          <h3 className="text-sm font-medium">会话记录</h3>
        </div>
        <button
          onClick={onNew}
          title="新建会话"
          className="flex h-7 w-7 items-center justify-center rounded-md bg-accent text-white"
        >
          +
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {data?.length ? (
          data.map((s) => (
            <button
              key={s.id}
              onClick={() => onPick(s)}
              className={`block w-full truncate border-l-2 px-3 py-2 text-left text-sm ${
                activeId === s.id
                  ? "border-accent bg-surface"
                  : "border-transparent text-dim hover:bg-surface hover:text-text"
              }`}
            >
              {s.title || "未命名会话"}
            </button>
          ))
        ) : (
          <p className="px-3 py-4 text-xs text-dim">还没有会话，点右上角 + 新建。</p>
        )}
      </div>
    </div>
  );
}
