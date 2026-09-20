import { usePlatformCommerce } from "../platformCommerce";
// 平台分类管理：两级树 + 多语言名称
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, type AdminCategory } from "@shop/shared";
import { QueryError } from "../components/QueryError";

export function CommerceCategoriesPage() {
  const admin = usePlatformCommerce();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<AdminCategory | null>(null);
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [parentId, setParentId] = useState("");
  const [names, setNames] = useState<Record<string, string>>({});

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["admin-categories"],
    queryFn: () => admin.platformCategories(),
  });
  const cats = data?.categories ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-categories"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => {
      const body = {
        slug: slug.trim() || name.trim().toLowerCase().replace(/\s+/g, "-"),
        name, parent_id: parentId,
        names: Object.fromEntries(Object.entries(names).filter(([, v]) => v)),
        active: true,
      };
      return editing
        ? admin.updatePlatformCategory(editing.id, body)
        : admin.createPlatformCategory(body);
    },
    onSuccess: () => { setErr(""); reset(); invalidate(); },
    onError: onErr,
  });
  const del = useMutation({
    mutationFn: (c: AdminCategory) => admin.deletePlatformCategory(c.id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });
  const reset = () => {
    setEditing(null); setName(""); setSlug(""); setParentId(""); setNames({});
  };
  const openEdit = (c: AdminCategory) => {
    setEditing(c); setName(c.name); setSlug(c.slug); setParentId(c.parent_id);
    setNames({ ...(c.names ?? {}) });
  };

  const inputCls = "w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent";

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-6">
      <h2 className="mb-1 text-lg font-semibold">商品分类</h2>
      <p className="mb-4 text-sm text-dim">平台导航分类 · 两级结构 + 多语言名称</p>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}

      <div className="mb-4 flex flex-wrap items-end gap-3 rounded-lg border border-border p-4">
        <label className="block text-xs text-dim">名称 *
          <input className={inputCls} value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="block text-xs text-dim">Slug（留空自动生成）
          <input className={inputCls} value={slug} onChange={(e) => setSlug(e.target.value)} />
        </label>
        <label className="block text-xs text-dim">父分类（空为一级）
          <select className={inputCls} value={parentId} onChange={(e) => setParentId(e.target.value)}>
            <option value="">（一级）</option>
            {cats.filter((c) => !c.parent_id && c.id !== editing?.id).map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>
        </label>
        <Button disabled={!name.trim() || save.isPending} onClick={() => save.mutate()}>
          {editing ? "保存修改" : "新增分类"}
        </Button>
        {editing && <Button variant="ghost" onClick={reset}>取消编辑</Button>}
      </div>

      <details className="mb-4 rounded-lg border border-border px-3 py-2">
        <summary className="cursor-pointer text-xs text-dim">多语言名称（22 语，仅填需要覆盖的）</summary>
        <div className="mt-2 grid max-h-64 grid-cols-2 gap-2 overflow-y-auto">
          {["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"].map((l) => (
            <label key={l} className="block text-[11px] text-dim">{l}
              <input className={inputCls} value={names[l] ?? ""}
                onChange={(e) => setNames({ ...names, [l]: e.target.value })} />
            </label>
          ))}
        </div>
      </details>

      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : isError ? (
        <QueryError error={error} onRetry={() => refetch()} label="分类数据加载失败" />
      ) : cats.length === 0 ? (
        <EmptyState title="暂无分类" hint="先创建一级分类，再添加子分类" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">名称</th>
                <th className="px-4 py-3 text-left">Slug</th>
                <th className="px-4 py-3 text-left">层级</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {cats.filter((c) => !c.parent_id).map((c) => (
                <CategoryRow key={c.id} cat={c} childrenCats={cats} onEdit={openEdit} onDelete={del} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function CategoryRow({ cat, childrenCats, onEdit, onDelete }: {
  cat: AdminCategory;
  childrenCats: AdminCategory[];
  onEdit: (c: AdminCategory) => void;
  onDelete: { mutate: (c: AdminCategory) => void };
}) {
  const kids = childrenCats.filter((c) => c.parent_id === cat.id);
  return (
    <>
      <tr className="border-t border-border/60">
        <td className="px-4 py-3 font-medium">{cat.name}</td>
        <td className="px-4 py-3 font-mono text-xs text-dim">/{cat.slug}</td>
        <td className="px-4 py-3 text-dim">一级</td>
        <td className="px-4 py-3">
          <span className="flex gap-2">
            <button className="text-accent hover:underline" onClick={() => onEdit(cat)}>编辑</button>
            <button className="text-err hover:underline"
              onClick={() => { if (confirm(`删除分类「${cat.name}」？`)) onDelete.mutate(cat); }}>删除</button>
          </span>
        </td>
      </tr>
      {kids.map((k) => (
        <tr key={k.id} className="border-t border-border/60">
          <td className="px-4 py-3 pl-8 text-dim">└ {k.name}</td>
          <td className="px-4 py-3 font-mono text-xs text-dim">/{k.slug}</td>
          <td className="px-4 py-3 text-dim">二级</td>
          <td className="px-4 py-3">
            <span className="flex gap-2">
              <button className="text-accent hover:underline" onClick={() => onEdit(k)}>编辑</button>
              <button className="text-err hover:underline"
                onClick={() => { if (confirm(`删除分类「${k.name}」？`)) onDelete.mutate(k); }}>删除</button>
            </span>
          </td>
        </tr>
      ))}
    </>
  );
}
