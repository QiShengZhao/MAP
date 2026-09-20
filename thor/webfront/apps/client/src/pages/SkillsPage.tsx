import { useQuery } from "@tanstack/react-query";
import { Card, EmptyState, Spinner, useAuth } from "@thor/shared";
import { useI18n } from "../i18n";

export function SkillsPage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const installed = useQuery({ queryKey: ["skills"], queryFn: () => user.listSkills() });
  const catalog = useQuery({ queryKey: ["skills-catalog"], queryFn: () => user.skillCatalog() });

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-4 sm:p-6">
      <h2 className="mb-1 font-serif text-lg font-semibold">{t("skills.title")}</h2>
      <p className="mb-4 text-sm text-ink-dim">{t("skills.subtitle")}</p>

      <h3 className="mb-2 text-xs uppercase tracking-wide text-ink-faint">{t("skills.installed")}</h3>
      {installed.isLoading ? (
        <Spinner />
      ) : installed.data?.length ? (
        <div className="mb-6 grid gap-3 sm:grid-cols-2">
          {installed.data.map((s) => (
            <Card key={s.id}>
              <div className="flex items-center justify-between">
                <b className="text-sm">{s.name}</b>
                <span className="rounded-full border border-jade px-2 py-0.5 text-[11px] text-jade">{t("skills.installed")}</span>
              </div>
              {s.description && <p className="mt-1 text-xs text-ink-dim">{s.description}</p>}
            </Card>
          ))}
        </div>
      ) : (
        <p className="mb-6 text-sm text-ink-dim">{t("skills.none")}</p>
      )}

      <h3 className="mb-2 text-xs uppercase tracking-wide text-ink-faint">{t("skills.catalog")}</h3>
      {catalog.isLoading ? (
        <Spinner />
      ) : catalog.data?.length ? (
        <div className="grid gap-3 sm:grid-cols-2">
          {catalog.data.map((s) => (
            <Card key={s.id}>
              <div className="flex items-center justify-between">
                <b className="text-sm">{s.name}</b>
                {s.installed && (
                  <span className="rounded-full border border-jade px-2 py-0.5 text-[11px] text-jade">{t("skills.installed")}</span>
                )}
              </div>
              {s.description && <p className="mt-1 text-xs text-ink-dim">{s.description}</p>}
            </Card>
          ))}
        </div>
      ) : (
        <EmptyState title={t("skills.catalogEmpty")} />
      )}
    </div>
  );
}
