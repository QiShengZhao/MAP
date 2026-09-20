import { usePlatformCommerce } from "../platformCommerce";
// 平台内容实体：banner / 公告 / CMS 页面（多语言）
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, type AdminContent } from "@shop/shared";
import { QueryError } from "../components/QueryError";

const LANGS = ["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"];
const TYPE_LABEL: Record<string, string> = {
  banner: "首页轮播图", announcement: "顶部公告", cms_page: "落地页",
};

interface FormState {
  content_type: string; handle: string; image_url: string; link_url: string;
  sort_order: string; active: boolean;
  startAt: string; endAt: string;
  titles: Record<string, string>; bodies: Record<string, string>;
}

export function CommerceContentPage() {
  const admin = usePlatformCommerce();
  const qc = useQueryClient();
  const [type, setType] = useState("");
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<AdminContent | null>(null);
  const [form, setForm] = useState<FormState>({
    content_type: "banner", handle: "", image_url: "", link_url: "",
    sort_order: "0", active: true, startAt: "", endAt: "", titles: {}, bodies: {},
  });

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["admin-content", type],
    queryFn: () => admin.platformContent({ type: type || undefined }),
  });
  const items = data?.items ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-content"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => {
      const body = {
        content_type: form.content_type as AdminContent["content_type"], handle: form.handle.trim(),
        image_url: form.image_url, link_url: form.link_url,
        sort_order: Number(form.sort_order), active: form.active,
        start_at: form.startAt || "", end_at: form.endAt || "",
        titles: Object.fromEntries(Object.entries(form.titles).filter(([, v]) => v.trim())),
        bodies: Object.fromEntries(Object.entries(form.bodies).filter(([, v]) => v.trim())),
      };
      return editing
        ? admin.updatePlatformContent(editing.id, body)
        : admin.createPlatformContent(body);
    },
    onSuccess: () => { setErr(""); setEditing(null); invalidate(); },
    onError: onErr,
  });
  const del = useMutation({
    mutationFn: (c: AdminContent) => admin.deletePlatformContent(c.id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });
  const openEdit = (c: AdminContent) => {
    setEditing(c);
    setForm({
      content_type: c.content_type, handle: c.handle, image_url: c.image_url,
      link_url: c.link_url, sort_order: String(c.sort_order), active: c.active,
      startAt: c.start_at ? c.start_at.slice(0, 16) : "", endAt: c.end_at ? c.end_at.slice(0, 16) : "",
      titles: { ...c.titles }, bodies: { ...c.bodies },
    });
  };
  const setLang = (field: "titles" | "bodies", lang: string, value: string) =>
    setForm((f) => ({ ...f, [field]: { ...f[field], [lang]: value } }));

  const inputCls = "w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent";

  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h2 className="mb-1 text-lg font-semibold">商城公告与页面</h2>
          <p className="text-sm text-dim">商城公共内容：活动图、公告、帮助与政策页面，支持多语言。</p>
        </div>
        <Button onClick={() => { setEditing(null); setForm({ content_type: "banner", handle: "", image_url: "", link_url: "", sort_order: "0", active: true, startAt: "", endAt: "", titles: {}, bodies: {} }); }}>新建内容</Button>
      </div>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <select className="rounded-md border border-border bg-panel px-2 py-1.5 text-sm outline-none focus:border-accent"
          value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">全部类型</option>
          {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>
      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : isError ? (
        <QueryError error={error} onRetry={() => refetch()} label="内容数据加载失败" />
      ) : items.length === 0 ? (
        <EmptyState title="暂无内容" hint="点击右上角「新建内容」发布第一条" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">类型</th>
                <th className="px-4 py-3 text-left">标题（默认语言）</th>
                <th className="px-4 py-3 text-left">Handle</th>
                <th className="px-4 py-3 text-left">排序</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {items.map((c) => (
                <tr key={c.id} className="border-t border-border/60">
                  <td className="px-4 py-3">{TYPE_LABEL[c.content_type] ?? c.content_type}</td>
                  <td className="px-4 py-3 font-medium">{c.titles["zh-CN"] || c.titles["en"] || c.handle}</td>
                  <td className="px-4 py-3 font-mono text-xs text-dim">{c.handle}</td>
                  <td className="px-4 py-3 text-dim">{c.sort_order}</td>
                  <td className="px-4 py-3">
                    <span className={`rounded-full px-2 py-0.5 text-xs ${c.active ? "bg-ok/15 text-ok" : "bg-surface text-dim"}`}>
                      {c.active ? "启用" : "停用"}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <span className="flex gap-2">
                      <button className="text-accent hover:underline" onClick={() => openEdit(c)}>编辑</button>
                      <button className="text-err hover:underline"
                        onClick={() => { if (confirm(`删除内容「${c.handle}」？`)) del.mutate(c); }}>删除</button>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {editing && (
        <div className="fixed inset-0 z-30 animate-fade-in bg-black/40" onClick={() => setEditing(null)}>
          <div className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-2xl" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">编辑内容 · {editing.handle || editing.id.slice(0, 8)}</h3>
              <button onClick={() => setEditing(null)} className="flex h-7 w-7 items-center justify-center rounded-full text-dim hover:bg-surface hover:text-text">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <div className="grid grid-cols-2 gap-3">
                <label className="block text-xs text-dim">类型
                  <select className={inputCls} value={form.content_type}
                    onChange={(e) => setForm({ ...form, content_type: e.target.value })}>
                    {Object.entries(TYPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                  </select>
                </label>
                <label className="block text-xs text-dim">Handle
                  <input className={inputCls} value={form.handle}
                    onChange={(e) => setForm({ ...form, handle: e.target.value })} />
                </label>
                {form.content_type === "banner" && (
                  <>
                    <label className="block text-xs text-dim">图片 URL
                      <input className={inputCls} value={form.image_url}
                        onChange={(e) => setForm({ ...form, image_url: e.target.value })} />
                    </label>
                    <label className="block text-xs text-dim">跳转链接
                      <input className={inputCls} value={form.link_url}
                        onChange={(e) => setForm({ ...form, link_url: e.target.value })} />
                    </label>
                  </>
                )}
                <label className="block text-xs text-dim">排序
                  <input type="number" className={inputCls} value={form.sort_order}
                    onChange={(e) => setForm({ ...form, sort_order: e.target.value })} />
                </label>
                <label className="flex items-center gap-2 text-xs text-dim">
                  <input type="checkbox" checked={form.active}
                    onChange={(e) => setForm({ ...form, active: e.target.checked })} />
                  启用
                </label>
                <label className="block text-xs text-dim">生效时间（可选）
                  <input type="datetime-local" className={inputCls} value={form.startAt}
                    onChange={(e) => setForm({ ...form, startAt: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">失效时间（可选）
                  <input type="datetime-local" className={inputCls} value={form.endAt}
                    onChange={(e) => setForm({ ...form, endAt: e.target.value })} />
                </label>
                <label className="col-span-2 block text-xs text-dim">标题（默认语言）
                  <input className={inputCls} value={form.titles["en"] ?? ""}
                    onChange={(e) => setLang("titles", "en", e.target.value)} />
                </label>
                <label className="col-span-2 block text-xs text-dim">正文（默认语言，空行分段）
                  <textarea rows={4} className={inputCls} value={form.bodies["en"] ?? ""}
                    onChange={(e) => setLang("bodies", "en", e.target.value)} />
                </label>
                <details className="col-span-2 rounded-lg border border-border">
                  <summary className="cursor-pointer px-3 py-2 text-xs text-dim">多语言（22 语，仅填需要覆盖的）</summary>
                  <div className="max-h-80 overflow-y-auto p-3">
                    {LANGS.filter((l) => l !== "en").map((l) => (
                      <div key={l} className="mb-3">
                        <div className="mb-0.5 text-[11px] text-dim">{l}</div>
                        <input className={inputCls} placeholder="标题" value={form.titles[l] ?? ""}
                          onChange={(e) => setLang("titles", l, e.target.value)} />
                        <textarea rows={2} className={`${inputCls} mt-1`} placeholder="正文"
                          value={form.bodies[l] ?? ""} onChange={(e) => setLang("bodies", l, e.target.value)} />
                      </div>
                    ))}
                  </div>
                </details>
              </div>
              <div className="mt-4 flex justify-end gap-2">
                <Button variant="ghost" onClick={() => setEditing(null)}>取消</Button>
                <Button disabled={save.isPending} onClick={() => save.mutate()}>
                  {save.isPending ? "保存中…" : "保存"}
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
