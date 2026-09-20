import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { Field, inputCls, useToast } from "../components/ui";
import { storefrontEditorApi, StorefrontConflictError, type StorefrontPreview, type StorefrontTemplate, type StorefrontWorkspace, type StorefrontScheduleInput } from "../storefront/api";
import { copyModule, moduleConfigFields, moveModule, replaceModule, type ModuleConfigField, type StorefrontModule } from "../storefront/editor-state";

import { EditorHistory, historyShortcut, type HistoryContent } from "../storefront/editor-history";

import { StorefrontSchedulesPanel } from "../storefront/StorefrontSchedulesPanel";
import { StorefrontReleaseDiffPanel } from "../storefront/StorefrontReleaseDiffPanel";
import { StorefrontArtworkPicker } from "../storefront/StorefrontArtworkPicker";

type Device = "desktop" | "mobile";
const TEMPLATE_LABELS: Record<StorefrontTemplate, string> = { product_grid: "商品密集型", brand: "品牌展示型", campaign: "活动促销型" };
const errorMessage = (error: unknown) => error instanceof ApiClientError ? error.message : error instanceof Error ? error.message : "请求失败，请重试。";

function ModuleConfigInput({ field, value, onChange }: { field: ModuleConfigField; value: unknown; onChange: (value: string | number | boolean) => void }) {
  const textValue = typeof value === "string" || typeof value === "number" ? String(value) : "";
  const helpId = `storefront-config-${field.key}-help`;
  const help = field.help && <p id={helpId} className="mt-1 text-xs text-dim">{field.help}</p>;
  if (field.control === "checkbox") return <Field label={field.label}><input type="checkbox" checked={Boolean(value)} onChange={(event) => onChange(event.target.checked)} />{help}</Field>;
  if (field.control === "textarea") return <Field label={field.label}><textarea className={inputCls} rows={5} maxLength={field.maxLength} value={textValue} onChange={(event) => onChange(event.target.value)} aria-describedby={field.help ? helpId : undefined} />{help}</Field>;
  if (field.control === "number") return <Field label={field.label}><input className={inputCls} type="number" min={field.min} max={field.max} step={1} value={textValue} onChange={(event) => { const next = event.currentTarget.valueAsNumber; if (!Number.isFinite(next)) return; onChange(Math.min(field.max ?? next, Math.max(field.min ?? next, next))); }} aria-describedby={field.help ? helpId : undefined} />{help}</Field>;
  if (field.control === "url") return <Field label={field.label}><input className={inputCls} type="text" inputMode="url" maxLength={field.maxLength} value={textValue} placeholder={field.placeholder} onChange={(event) => onChange(event.target.value)} aria-describedby={field.help ? helpId : undefined} />{help}</Field>;
  return <Field label={field.label}><input className={inputCls} maxLength={field.maxLength} value={textValue} onChange={(event) => onChange(event.target.value)} aria-describedby={field.help ? helpId : undefined} />{help}</Field>;
}

export function StorefrontEditorPage() {
  const { api, session } = useAuth();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [pageId, setPageId] = useState("");
  const [workspace, setWorkspaceState] = useState<StorefrontWorkspace | null>(null);
  const workspaceRef = useRef<StorefrontWorkspace | null>(null);
  const history = useRef(new EditorHistory()).current;
  const setWorkspace = (next: StorefrontWorkspace | null) => { workspaceRef.current = next; setWorkspaceState(next); };
  const [selectedId, setSelectedId] = useState("");
  const [device, setDevice] = useState<Device>("desktop");
  const [dirty, setDirtyState] = useState(false);
  const dirtyRef = useRef(false);
  const setDirty = (value: boolean) => { dirtyRef.current = value; setDirtyState(value); };
  const [conflict, setConflict] = useState<StorefrontConflictError | null>(null);
  const [preview, setPreview] = useState<StorefrontPreview | null>(null);
  const [dragIndex, setDragIndex] = useState<number | null>(null);
  const [scheduleSource, setScheduleSource] = useState<{ kind: "draft" | "release"; revision: number } | null>(null);
  const [scheduleAt, setScheduleAt] = useState("");
  const [restoreAt, setRestoreAt] = useState("");
  const [restoreRevision, setRestoreRevision] = useState("");
  const [newPage, setNewPage] = useState({ siteCode: "", siteName: "", slug: "", title: "", template: "product_grid" as StorefrontTemplate });
  const pageIdRef = useRef(pageId);
  const editGenerationRef = useRef(0);
  useEffect(() => { pageIdRef.current = pageId; }, [pageId]);
  const pagesQuery = useQuery({ queryKey: ["erp", "storefront-pages"], queryFn: () => storefrontEditorApi.pages(api), retry: false });
  useEffect(() => { if (!pageId && pagesQuery.data?.pages[0]) setPageId(pagesQuery.data.pages[0].id); }, [pageId, pagesQuery.data]);
  const workspaceQuery = useQuery({ queryKey: ["erp", "storefront-workspace", pageId], queryFn: () => storefrontEditorApi.workspace(api, pageId), enabled: !!pageId, retry: false });
  const releasesQuery = useQuery({ queryKey: ["erp", "storefront-releases", pageId], queryFn: () => storefrontEditorApi.releases(api, pageId), enabled: !!pageId, retry: false });
  const createFirstPage = useMutation({
    mutationFn: async () => {
      const existingSite = pagesQuery.data?.site;
      const site = existingSite ?? (await storefrontEditorApi.createSite(api, { code: newPage.siteCode.trim(), name: newPage.siteName.trim() })).site;
      return storefrontEditorApi.createPage(api, { site_id: site.id, slug: newPage.slug.trim(), title: newPage.title.trim(), template: newPage.template });
    },
    onSuccess: async ({ page }) => { await pagesQuery.refetch(); history.reset(); pageIdRef.current = page.id; editGenerationRef.current += 1; setPageId(page.id); setWorkspace(null); setDirty(false); toast.ok("已创建首个店铺页面，可开始装修。"); },
    onError: (error) => toast.err(errorMessage(error)),
  });
  useEffect(() => { if (workspaceQuery.data && workspaceQuery.data.page_id === pageIdRef.current && !dirtyRef.current) { setWorkspace(workspaceQuery.data); setSelectedId((current) => current || workspaceQuery.data.draft.modules[0]?.id || ""); } }, [workspaceQuery.data]);
  const refresh = async () => { await Promise.all([
    workspaceQuery.refetch(), releasesQuery.refetch(),
    queryClient.invalidateQueries({ queryKey: ["erp", "storefront-publication-log", pageId] }),
  ]); };
  const save = useMutation({
    mutationFn: ({ targetPageId, draft, generation, epoch }: { targetPageId: string; draft: StorefrontWorkspace["draft"]; generation: number; epoch: number }) => storefrontEditorApi.saveDraft(api, targetPageId, draft).then((saved) => ({ saved, targetPageId, generation, epoch })),
    onSuccess: ({ saved, targetPageId, generation, epoch }) => {
      if (targetPageId !== pageIdRef.current || epoch !== history.epoch) return;
      const hasNewerEdits = generation !== editGenerationRef.current;
      const current = workspaceRef.current;
      if (!current || current.page_id !== targetPageId) return;
      const next = hasNewerEdits ? { ...current, draft: { ...current.draft, revision: saved.draft.revision } } : { ...current, draft: saved.draft };
      setWorkspace(next);
      queryClient.setQueryData(["erp", "storefront-workspace", targetPageId], next);
      if (hasNewerEdits) setDirty(true);
      else { setDirty(false); setConflict(null); }
    },
    onError: (error, variables) => {
      if (variables.targetPageId !== pageIdRef.current || variables.epoch !== history.epoch) return;
      if (error instanceof StorefrontConflictError) setConflict(error); else toast.err(errorMessage(error));
    },
  });
  useEffect(() => { if (!dirty || conflict || save.isPending || !workspace) return; const timer = window.setTimeout(() => save.mutate({ targetPageId: pageId, draft: workspace.draft, generation: editGenerationRef.current, epoch: history.epoch }), 900); return () => window.clearTimeout(timer); }, [dirty, conflict, pageId, save, workspace]);
  const previewMutation = useMutation({ mutationFn: () => storefrontEditorApi.preview(api, pageId, workspace!.draft.revision), onSuccess: setPreview, onError: (error) => toast.err(errorMessage(error)) });
  const revokePreview = useMutation({ mutationFn: () => storefrontEditorApi.revokePreview(api, pageId, preview!.preview_id), onSuccess: () => setPreview(null), onError: (error) => toast.err(errorMessage(error)) });
  const publish = useMutation({ mutationFn: () => storefrontEditorApi.publish(api, pageId, workspace!.draft.revision, workspace!.published_revision), onSuccess: async () => { setDirty(false); await refresh(); toast.ok("已发布当前店铺版本。"); }, onError: (error) => toast.err(errorMessage(error)) });
  const restore = useMutation({ mutationFn: (revision: number) => storefrontEditorApi.restore(api, pageId, revision, workspace!.published_revision), onSuccess: async () => { setDirty(false); await refresh(); toast.ok("已从选定发布版本恢复。"); }, onError: (error) => toast.err(errorMessage(error)) });
  const schedule = useMutation({ mutationFn: () => { const input: StorefrontScheduleInput = { ...(scheduleSource!.kind === "draft" ? { draft_revision: scheduleSource!.revision } : { release_revision: scheduleSource!.revision }), expected_published_revision: workspace!.published_revision, publish_at: new Date(scheduleAt).toISOString(), ...(restoreAt ? { restore_at: new Date(restoreAt).toISOString(), ...(restoreRevision ? { restore_release_revision: Number(restoreRevision) } : {}) } : {}) } as StorefrontScheduleInput; return storefrontEditorApi.schedule(api, pageId, input); }, onSuccess: (result) => { queryClient.invalidateQueries({ queryKey: ["erp", "storefront-schedules", pageId] }); queryClient.invalidateQueries({ queryKey: ["erp", "storefront-publication-log", pageId] }); toast.ok(`已排期至 ${new Date(result.schedule.publish_at).toLocaleString()}。`); setScheduleSource(null); setScheduleAt(""); setRestoreAt(""); setRestoreRevision(""); }, onError: (error) => toast.err(errorMessage(error)) });
  const selected = workspace?.draft.modules.find((module) => module.id === selectedId);
  const selectedDefinition = useMemo(() => workspace?.module_registry.find((definition) => definition.type === selected?.type), [workspace?.module_registry, selected?.type]);
  const applyContent = (content: HistoryContent) => {
    const current = workspaceRef.current;
    if (!current) return;
    editGenerationRef.current += 1;
    setWorkspace({ ...current, draft: { ...current.draft, template: content.template as StorefrontTemplate, modules: content.modules } });
    setSelectedId((id) => content.modules.some((module) => module.id === id) ? id : content.modules[0]?.id ?? "");
    setPreview(null);
    setDirty(true);
  };
  const editContent = (content: HistoryContent) => {
    const current = workspaceRef.current;
    if (current && history.record({ template: current.draft.template, modules: current.draft.modules }, content)) applyContent(content);
  };
  const travelHistory = (direction: "undo" | "redo") => {
    const current = workspaceRef.current;
    if (!current || conflict || publish.isPending || restore.isPending) return;
    const content = history[direction](current.draft);
    if (content) applyContent(content);
  };
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target;
      const editable = target instanceof HTMLElement && (target.isContentEditable || !!target.closest("input, textarea, select, [contenteditable], [role='textbox']"));
      const direction = historyShortcut(event, editable);
      if (!direction || conflict || publish.isPending || restore.isPending || !(direction === "undo" ? history.canUndo : history.canRedo)) return;
      event.preventDefault();
      travelHistory(direction);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });
  const updateModules = (modules: StorefrontModule[]) => { const current = workspaceRef.current; if (current) editContent({ template: current.draft.template, modules }); };
  const updateModule = (module: StorefrontModule) => updateModules(replaceModule(workspace?.draft.modules ?? [], module));

  if (session?.accountType === "platform_manager" || session?.isPlatformAdmin) return <div className="space-y-3 p-6"><h1 className="text-2xl font-semibold">店铺装修</h1><p className="max-w-2xl text-dim">平台管理账号不能写入商家或自营店铺的装修草稿。</p><Link className="text-accent hover:underline" to="/store?tab=content">前往商城公共内容</Link></div>;
  if (pagesQuery.isPending) return <p className="p-6 text-dim">正在发现当前店铺页面…</p>;
  if (pagesQuery.isError) return <div className="space-y-3 p-6 text-err"><p>店铺页面不可用：{errorMessage(pagesQuery.error)}</p><Button onClick={() => pagesQuery.refetch()}>重试</Button></div>;
  if (!pagesQuery.data?.pages.length) { const hasSite = !!pagesQuery.data?.site; return <div className="mx-auto max-w-xl space-y-5 p-6"><div><h1 className="text-2xl font-semibold">创建首个店铺页面</h1><p className="mt-1 text-sm text-dim">页面和站点均由服务端创建并绑定当前商家或自营租户；不会使用本地示例数据。</p></div><div className="space-y-3 rounded-xl border border-border bg-panel p-4">{!hasSite && <><Field label="站点代码 *"><input className={inputCls} value={newPage.siteCode} onChange={(event) => setNewPage({ ...newPage, siteCode: event.target.value })} placeholder="如 acme-store" /></Field><Field label="站点名称 *"><input className={inputCls} value={newPage.siteName} onChange={(event) => setNewPage({ ...newPage, siteName: event.target.value })} placeholder="如 Acme Store" /></Field></>}<Field label="页面 slug *"><input className={inputCls} value={newPage.slug} onChange={(event) => setNewPage({ ...newPage, slug: event.target.value })} placeholder="如 home" /></Field><Field label="页面标题 *"><input className={inputCls} value={newPage.title} onChange={(event) => setNewPage({ ...newPage, title: event.target.value })} placeholder="如 店铺首页" /></Field><Field label="已审核模板"><select className={inputCls} value={newPage.template} onChange={(event) => setNewPage({ ...newPage, template: event.target.value as StorefrontTemplate })}>{Object.entries(TEMPLATE_LABELS).map(([template, label]) => <option key={template} value={template}>{label}</option>)}</select></Field><Button disabled={createFirstPage.isPending || !newPage.slug.trim() || !newPage.title.trim() || (!hasSite && (!newPage.siteCode.trim() || !newPage.siteName.trim()))} onClick={() => createFirstPage.mutate()}>{createFirstPage.isPending ? "创建中…" : "创建并开始装修"}</Button></div></div>; }
  if (workspaceQuery.isPending) return <p className="p-6 text-dim">正在读取当前店铺的装修草稿…</p>;
  if (workspaceQuery.isError || !workspace) return <div className="space-y-3 p-6 text-err"><p>装修工作区不可用：{workspaceQuery.isError ? errorMessage(workspaceQuery.error) : "服务端未返回可编辑的店铺工作区。"}</p><Button onClick={() => workspaceQuery.refetch()}>重试</Button></div>;

  return <div className="space-y-4 p-4 lg:p-6">
    <header className="flex flex-wrap items-center justify-between gap-3"><div><h1 className="text-2xl font-semibold">店铺装修</h1><div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-dim"><select className={inputCls} value={pageId} onChange={(event) => { history.reset(); pageIdRef.current = event.target.value; editGenerationRef.current += 1; setPageId(event.target.value); setWorkspace(null); setDirty(false); setConflict(null); setPreview(null); }} aria-label="选择店铺页面">{pagesQuery.data.pages.map((page) => <option key={page.id} value={page.id}>{page.title || page.slug}</option>)}</select><span>草稿修订 {workspace.draft.revision}{workspace.published_revision ? ` · 已发布 ${workspace.published_revision}` : " · 尚未发布"}</span></div></div><div className="flex flex-wrap items-center gap-2"><Button variant="ghost" disabled={!history.canUndo || !!conflict || publish.isPending || restore.isPending} onClick={() => travelHistory("undo")}>撤销</Button><Button variant="ghost" disabled={!history.canRedo || !!conflict || publish.isPending || restore.isPending} onClick={() => travelHistory("redo")}>重做</Button><span className="text-xs text-dim" role="status">{conflict ? "检测到其他编辑者的改动" : save.isPending ? "正在保存草稿…" : dirty ? "草稿待保存" : "草稿已保存"}</span><div className="rounded-lg border border-border p-0.5"><button className={device === "desktop" ? "rounded-md bg-accent px-2 py-1 text-xs text-white" : "px-2 py-1 text-xs"} onClick={() => setDevice("desktop")}>桌面</button><button className={device === "mobile" ? "rounded-md bg-accent px-2 py-1 text-xs text-white" : "px-2 py-1 text-xs"} onClick={() => setDevice("mobile")}>移动</button></div><Button variant="ghost" disabled={dirty || previewMutation.isPending} onClick={() => previewMutation.mutate()}>{previewMutation.isPending ? "生成预览…" : "预览"}</Button><Button variant="ghost" disabled={dirty || !!conflict} onClick={() => setScheduleSource({ kind: "draft", revision: workspace.draft.revision })}>定时发布</Button><Button disabled={dirty || save.isPending || publish.isPending || !!conflict} onClick={() => publish.mutate()}>{publish.isPending ? "发布中…" : "发布"}</Button></div></header>
    <StorefrontSchedulesPanel key={pageId} api={api} pageId={pageId} refreshKey={releasesQuery.dataUpdatedAt} />
    <StorefrontReleaseDiffPanel api={api} pageId={pageId} releases={releasesQuery.data?.releases ?? []} />
    {preview && <div className="flex flex-wrap items-center gap-3 rounded-xl border border-accent/30 bg-accent/5 p-3 text-sm"><a className="font-medium text-accent hover:underline" href={preview.frame_url} target="_blank" rel="noreferrer">打开只读预览（至 {new Date(preview.expires_at).toLocaleString()}）</a><Button variant="ghost" disabled={revokePreview.isPending} onClick={() => revokePreview.mutate()}>撤销预览</Button></div>}
    {conflict && <div className="flex flex-wrap items-center gap-3 rounded-xl border border-warn/40 bg-warn/10 p-4 text-sm"><span>服务器已到草稿修订 {conflict.server.draft.revision}，本地未保存编辑仍保留。</span><Button variant="ghost" onClick={() => { history.reset(); editGenerationRef.current += 1; queryClient.setQueryData(["erp", "storefront-workspace", pageId], conflict.server); setWorkspace(conflict.server); setDirty(false); setConflict(null); }}>加载服务端版本</Button><Button onClick={() => { editGenerationRef.current += 1; setWorkspace({ ...workspace, draft: { ...workspace.draft, revision: conflict.server.draft.revision } }); setConflict(null); setDirty(true); }}>以最新修订重试保存</Button></div>}
    <div className="grid min-h-[620px] gap-4 xl:grid-cols-[260px_minmax(0,1fr)_300px]">
      <aside className="space-y-4 rounded-xl border border-border bg-panel p-3"><div><p className="text-sm font-semibold">已审核模板</p><p className="mt-1 text-xs text-dim">模板和模块类型由服务端验证。</p></div><select className={inputCls} value={workspace.draft.template} onChange={(event) => { editContent({ template: event.target.value, modules: workspace.draft.modules }); }}>{workspace.templates.map((template) => <option key={template} value={template}>{TEMPLATE_LABELS[template]}</option>)}</select><div className="border-t border-border pt-4"><p className="text-sm font-semibold">添加模块</p><div className="mt-2 space-y-2">{workspace.module_registry.map((definition) => <button key={definition.type} className="w-full rounded-lg bg-surface px-3 py-2 text-left text-sm hover:bg-accent/10" onClick={() => { const module: StorefrontModule = { id: crypto.randomUUID(), type: definition.type, config: structuredClone(definition.default_config), visibility: { enabled: true, countries: [] } }; updateModules([...workspace.draft.modules, module]); setSelectedId(module.id); }}>{definition.label}</button>)}</div></div></aside>
      <section className="overflow-auto rounded-xl border border-border bg-canvas p-4" aria-label="店铺装修画布"><div className={device === "mobile" ? "mx-auto w-[390px] max-w-full" : "w-full"}>{preview ? <iframe title="店铺草稿预览" className="h-[560px] w-full rounded-lg border border-border bg-white" src={preview.frame_url} /> : <div className="flex h-[560px] items-center justify-center rounded-lg border border-dashed border-border bg-panel p-6 text-center text-sm text-dim">生成临时预览后，此处会使用与公开页面一致的服务端 HTML 渲染器。</div>}</div><ol className="mt-4 space-y-2" aria-label="模块排序">{workspace.draft.modules.map((module, index) => <li key={module.id} draggable onDragStart={() => setDragIndex(index)} onDragOver={(event) => event.preventDefault()} onDrop={() => { if (dragIndex !== null) updateModules(moveModule(workspace.draft.modules, dragIndex, index)); setDragIndex(null); }} className={"flex items-center gap-2 rounded-lg border p-2 " + (selectedId === module.id ? "border-accent bg-accent/5" : "border-border bg-panel")}><button className="min-w-0 flex-1 text-left text-sm" onClick={() => setSelectedId(module.id)}>{!module.visibility.enabled ? "已隐藏 · " : ""}{workspace.module_registry.find((definition) => definition.type === module.type)?.label || module.type}</button><button className="rounded px-2 py-1 text-xs hover:bg-surface" disabled={index === 0} onClick={() => updateModules(moveModule(workspace.draft.modules, index, index - 1))}>上移</button><button className="rounded px-2 py-1 text-xs hover:bg-surface" disabled={index === workspace.draft.modules.length - 1} onClick={() => updateModules(moveModule(workspace.draft.modules, index, index + 1))}>下移</button></li>)}</ol></section>
      <aside className="rounded-xl border border-border bg-panel p-4">{!selected ? <p className="text-sm text-dim">从画布选择一个模块以编辑属性。</p> : <div className="space-y-4"><div className="flex items-center justify-between gap-2"><p className="font-semibold">{selectedDefinition?.label || selected.type}</p><button className="text-xs text-err" onClick={() => { updateModules(workspace.draft.modules.filter((module) => module.id !== selected.id)); setSelectedId(workspace.draft.modules.find((module) => module.id !== selected.id)?.id || ""); }}>删除</button></div><div className="flex gap-2"><Button variant="ghost" onClick={() => { const copied = copyModule(selected); updateModules([...workspace.draft.modules, copied]); setSelectedId(copied.id); }}>复制</Button><Button variant="ghost" onClick={() => updateModule({ ...selected, visibility: { ...selected.visibility, enabled: !selected.visibility.enabled } })}>{selected.visibility.enabled ? "隐藏" : "显示"}</Button></div>{moduleConfigFields(selectedDefinition?.schema).map((field) => <ModuleConfigInput key={field.key} field={field} value={selected.config[field.key]} onChange={(value) => updateModule({ ...selected, config: { ...selected.config, [field.key]: value } })} />)}</div>}{selected?.type === "hero" && <StorefrontArtworkPicker value={selected.config.image_url} onSelect={(url) => updateModule({ ...selected, config: { ...selected.config, image_url: url } })} />}<div className="mt-6 border-t border-border pt-4"><p className="text-sm font-semibold">发布历史</p>{releasesQuery.isError ? <button className="mt-2 text-xs text-accent hover:underline" onClick={() => releasesQuery.refetch()}>重新读取历史</button> : <div className="mt-2 space-y-2">{(releasesQuery.data?.releases ?? []).map((release) => <div key={release.revision} className="flex items-center justify-between gap-2 text-xs"><span>修订 {release.revision}{release.kind ? ` · ${release.kind}` : ""}{release.published_by ? ` · ${release.published_by}` : ""}{release.published_at ? ` · ${new Date(release.published_at).toLocaleString()}` : ""}</span><div className="flex gap-2"><button className="text-accent hover:underline" onClick={() => setScheduleSource({ kind: "release", revision: release.revision })}>定时发布</button><button className="text-accent hover:underline disabled:opacity-50" disabled={restore.isPending} onClick={() => restore.mutate(release.revision)}>恢复</button></div></div>)}</div>}{scheduleSource && <div className="mt-3 space-y-2 rounded-lg bg-surface p-3"><p className="text-xs text-dim">为{scheduleSource.kind === "draft" ? "当前草稿（提交后将冻结为不可变版本）" : `修订 ${scheduleSource.revision}`}设置发布时间。</p><input className={inputCls} type="datetime-local" value={scheduleAt} onChange={(event) => setScheduleAt(event.target.value)} /><p className="pt-1 text-xs text-dim">可选：活动结束后恢复指定已发布版本。</p><select className={inputCls} value={restoreRevision} onChange={(event) => setRestoreRevision(event.target.value)}><option value="">不自动恢复</option>{(releasesQuery.data?.releases ?? []).map((release) => <option key={release.revision} value={release.revision}>恢复修订 {release.revision}</option>)}</select>{restoreRevision && <input className={inputCls} type="datetime-local" value={restoreAt} onChange={(event) => setRestoreAt(event.target.value)} />}<div className="flex gap-2"><Button variant="ghost" onClick={() => { setScheduleSource(null); setScheduleAt(""); setRestoreAt(""); setRestoreRevision(""); }}>取消</Button><Button disabled={!scheduleAt || (restoreRevision !== "" && !restoreAt) || schedule.isPending} onClick={() => schedule.mutate()}>{schedule.isPending ? "提交中…" : "确认排期"}</Button></div></div>}</div></aside>
    </div>
  </div>;
}
