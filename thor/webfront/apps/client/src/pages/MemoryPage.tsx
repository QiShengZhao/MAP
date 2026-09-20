import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Card, EmptyState, Spinner, useAuth } from "@thor/shared";
import { useI18n } from "../i18n";

export function MemoryPage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const qc = useQueryClient();
  const [draft, setDraft] = useState("");

  const { data, isLoading } = useQuery({ queryKey: ["memories"], queryFn: () => user.listMemories() });

  const create = useMutation({
    mutationFn: (content: string) => user.createMemory({ content, scope: "user" }),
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
    <div className="mx-auto max-w-3xl overflow-y-auto p-4 sm:p-6">
      <h2 className="mb-1 font-serif text-lg font-semibold">{t("memory.title")}</h2>
      <p className="mb-4 text-sm text-ink-dim">{t("memory.subtitle")}</p>

      <Card className="mb-6">
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={t("memory.placeholder")}
          className="h-20 w-full resize-none rounded-md border border-line bg-porcelain px-3 py-2 outline-none focus:border-cobalt-500"
        />
        <div className="mt-2 flex justify-end">
          <Button onClick={() => draft.trim() && create.mutate(draft.trim())} disabled={create.isPending || !draft.trim()}>
            {t("memory.add")}
          </Button>
        </div>
      </Card>

      {isLoading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : data?.length ? (
        <ul className="animate-stagger space-y-2">
          {data.map((m) => (
            <li key={m.id} className="flex items-start gap-3 rounded-lg border border-line bg-white p-3 shadow-card">
              <p className="flex-1 whitespace-pre-wrap break-words text-sm">{m.content}</p>
              <button onClick={() => remove.mutate(m.id)} className="text-ink-faint hover:text-err" title={t("common.delete")}>
                ✕
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState title={t("memory.emptyTitle")} hint={t("memory.emptyHint")} />
      )}
    </div>
  );
}
