import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth, type Workspace } from "@thor/shared";

interface WorkspaceCtx {
  workspaces: Workspace[];
  workspaceId: string | null;
  setWorkspaceId: (id: string) => void;
  loading: boolean;
}

const Ctx = createContext<WorkspaceCtx | null>(null);
const WS_KEY = "map.client.workspace";

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const { user, session } = useAuth();
  const [workspaceId, setWorkspaceIdState] = useState<string | null>(
    () => localStorage.getItem(WS_KEY),
  );

  const { data, isLoading } = useQuery({
    queryKey: ["workspaces", session?.tenantId],
    queryFn: () => user.listWorkspaces(),
  });

  const workspaces = data ?? [];

  // 首次加载或当前选择失效时，回落到第一个工作区。
  useEffect(() => {
    if (!workspaces.length) return;
    if (!workspaceId || !workspaces.some((w) => w.id === workspaceId)) {
      setWorkspaceId(workspaces[0].id);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [workspaces]);

  function setWorkspaceId(id: string) {
    localStorage.setItem(WS_KEY, id);
    setWorkspaceIdState(id);
  }

  const value = useMemo<WorkspaceCtx>(
    () => ({ workspaces, workspaceId, setWorkspaceId, loading: isLoading }),
    [workspaces, workspaceId, isLoading],
  );

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useWorkspace() {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useWorkspace 必须在 <WorkspaceProvider> 内");
  return ctx;
}
