import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Card, EmptyState, Spinner, useAuth } from "@map/shared";

export function MemoryPage() {
  const { user } = useAuth();
  const qc = useQueryClient();
  const [draft, setDraft] = useState("");

  const { data, isLoading } = useQuery({ queryKey: ["memories"], queryFn: () => user.listMemories() });

  const create = useMutation({
    mutationFn: (content: string) => user.createMemory({ content }),
    onSuccess: () => {
      setDraft("");
      qc.invalidateQueries({ queryKey: ["memories"] });
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => user.deleteMemory(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["memories"] }),
  });

  return (
    <div className="mx-auto max-w-3xl overflow-y-auto p-6">
      <h2 className="mb-1 text-lg font-semibold">长期记忆</h2>
      <p className="mb-4 text-sm text-dim">这些记忆会在智能体运行时被检索并注入上下文。</p>

      <Card className="mb-6">
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="记录一条希望智能体长期记住的事实…"
          className="h-20 w-full resize-none rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
        />
        <div className="mt-2 flex justify-end">
          <Button onClick={() => draft.trim() && create.mutate(draft.trim())} disabled={create.isPending || !draft.trim()}>
            添加记忆
          </Button>
        </div>
      </Card>

      {isLoading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : data?.length ? (
        <ul className="space-y-2">
          {data.map((m) => (
            <li key={m.id} className="flex items-start gap-3 rounded-lg border border-border bg-panel p-3">
              <p className="flex-1 whitespace-pre-wrap break-words text-sm">{m.content}</p>
              <button onClick={() => remove.mutate(m.id)} className="text-dim hover:text-err" title="删除">
                ✕
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState title="还没有记忆" hint="添加一条，智能体会在后续任务中利用它。" />
      )}
    </div>
  );
}
