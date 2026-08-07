import { useQuery } from "@tanstack/react-query";
import { Card, EmptyState, Spinner, useAuth } from "@map/shared";

export function SkillsPage() {
  const { user } = useAuth();
  const installed = useQuery({ queryKey: ["skills"], queryFn: () => user.listSkills() });
  const catalog = useQuery({ queryKey: ["skills-catalog"], queryFn: () => user.skillCatalog() });

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-6">
      <h2 className="mb-1 text-lg font-semibold">技能</h2>
      <p className="mb-4 text-sm text-dim">
        浏览已安装的技能与技能目录。安装 / 导入由管理员在后台完成。
      </p>

      <h3 className="mb-2 text-xs uppercase tracking-wide text-dim">已安装</h3>
      {installed.isLoading ? (
        <Spinner />
      ) : installed.data?.length ? (
        <div className="mb-6 grid gap-3 sm:grid-cols-2">
          {installed.data.map((s) => (
            <Card key={s.id}>
              <div className="flex items-center justify-between">
                <b className="text-sm">{s.name}</b>
                <span className="rounded-full border border-ok px-2 py-0.5 text-[11px] text-ok">已安装</span>
              </div>
              {s.description && <p className="mt-1 text-xs text-dim">{s.description}</p>}
            </Card>
          ))}
        </div>
      ) : (
        <p className="mb-6 text-sm text-dim">尚未安装任何技能。</p>
      )}

      <h3 className="mb-2 text-xs uppercase tracking-wide text-dim">技能目录</h3>
      {catalog.isLoading ? (
        <Spinner />
      ) : catalog.data?.length ? (
        <div className="grid gap-3 sm:grid-cols-2">
          {catalog.data.map((s) => (
            <Card key={s.id}>
              <div className="flex items-center justify-between">
                <b className="text-sm">{s.name}</b>
                {s.installed && (
                  <span className="rounded-full border border-ok px-2 py-0.5 text-[11px] text-ok">已安装</span>
                )}
              </div>
              {s.description && <p className="mt-1 text-xs text-dim">{s.description}</p>}
            </Card>
          ))}
        </div>
      ) : (
        <EmptyState title="目录为空" />
      )}
    </div>
  );
}
