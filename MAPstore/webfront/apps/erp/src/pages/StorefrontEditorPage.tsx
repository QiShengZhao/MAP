import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { canEditOwnStorefront } from "../storefront/permissions";
import { Field, inputCls, useToast } from "../components/ui";
import { storefrontEditorApi, StorefrontConflictError, StorefrontRestoreConflictError, type StorefrontPreview, type StorefrontTemplate, type StorefrontWorkspace, type StorefrontScheduleInput } from "../storefront/api";
import { copyModule, createStorefrontPresetContent, getModuleAvailability, moduleConfigFields, moveModule, parseLocalDraft, replaceModule, serializeLocalDraft, STOREFRONT_PRESETS, type LocalDraftRecovery, type ModuleConfigField, type StorefrontModule } from "../storefront/editor-state";

import { EditorHistory, historyShortcut, type HistoryContent } from "../storefront/editor-history";

import { StorefrontSchedulesPanel } from "../storefront/StorefrontSchedulesPanel";
import { StorefrontReleaseDiffPanel } from "../storefront/StorefrontReleaseDiffPanel";
import { StorefrontArtworkPicker } from "../storefront/StorefrontArtworkPicker";

type Device = "desktop" | "mobile";
type PreviewFrameState = "idle" | "loading" | "ready" | "error";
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

function CreatePageTemplatePreview({ template, onTemplateChange }: { template: StorefrontTemplate; onTemplateChange: (template: StorefrontTemplate) => void }) {
  const [device, setDevice] = useState<Device>("desktop");
  const preset = STOREFRONT_PRESETS.find((item) => item.id === template) ?? STOREFRONT_PRESETS[0];
  const hero = preset.modules.find((module) => module.type === "hero");
  return <section className="space-y-4 rounded-2xl border border-border bg-panel p-4" aria-label="创建前模板预览" data-testid="storefront-create-preview">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><p className="text-sm font-semibold">先选一个受控模板</p><p className="mt-1 max-w-xl text-xs leading-5 text-dim">这里是布局示意，不会创建页面，也不会填入商品或订单数据。创建后，装修器会用当前店铺的真实目录生成买家预览。</p></div>
      <span className="rounded-full border border-warn/40 bg-warn/10 px-2 py-1 text-[11px] text-warn">尚未创建页面</span>
    </div>
    <div className="grid gap-2 sm:grid-cols-3" role="list" aria-label="受控模板选项">{STOREFRONT_PRESETS.map((item) => <button key={item.id} type="button" role="listitem" aria-pressed={item.id === template} data-testid={`create-template-${item.id}`} className={`rounded-xl border p-3 text-left transition ${item.id === template ? "border-accent bg-accent/10" : "border-border bg-surface hover:border-accent/60"}`} onClick={() => onTemplateChange(item.id)}><span className="block text-sm font-semibold">{item.label}</span><span className="mt-1 block text-xs leading-5 text-dim">{item.description}</span></button>)}</div>
    <div className="rounded-2xl border border-border bg-canvas p-3" data-testid="storefront-create-buyer-preview">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2"><div><p className="text-xs font-semibold">买家端预览示意</p><p className="mt-1 text-[11px] text-dim">桌面 / 移动仅代表买家 Shopfront 视口</p></div><div className="rounded-lg border border-border p-0.5"><button type="button" aria-pressed={device === "desktop"} className={device === "desktop" ? "rounded-md bg-accent px-2 py-1 text-xs text-white" : "px-2 py-1 text-xs"} onClick={() => setDevice("desktop")}>桌面</button><button type="button" aria-pressed={device === "mobile"} className={device === "mobile" ? "rounded-md bg-accent px-2 py-1 text-xs text-white" : "px-2 py-1 text-xs"} onClick={() => setDevice("mobile")}>移动</button></div></div>
      <div className={device === "mobile" ? "mx-auto max-w-[390px]" : "w-full"} data-testid={`create-buyer-preview-${device}`}>
        <div className="overflow-hidden rounded-xl border border-border bg-white shadow-sm"><div className="flex items-center justify-between border-b border-slate-200 px-4 py-3 text-[11px] text-slate-500"><span>你的店铺</span><span>导航 · 搜索 · 购物车</span></div><div className="grid gap-4 p-4 sm:grid-cols-[1.15fr_.85fr] sm:items-center"><div><p className="text-lg font-semibold text-slate-900">{String(hero?.config.title ?? "店铺主视觉")}</p><p className="mt-1 text-xs leading-5 text-slate-500">真实店铺标题和商品将在页面创建后由服务端数据渲染。</p><span className="mt-3 inline-flex rounded-full bg-slate-900 px-3 py-1.5 text-[11px] text-white">浏览真实商品</span></div>{hero?.config.image_url ? <img src={String(hero.config.image_url)} alt="" className="aspect-[8/5] w-full rounded-lg object-cover" /> : <div className="aspect-[8/5] rounded-lg bg-slate-100" aria-hidden="true" />}</div><div className="grid grid-cols-3 gap-2 border-t border-slate-100 p-4"><div className="h-16 rounded-lg bg-slate-100" /><div className="h-16 rounded-lg bg-slate-100" /><div className="h-16 rounded-lg bg-slate-100" /></div></div>
      </div>
    </div>
  </section>;
}

export function StorefrontEditorPage() {
  const { session } = useAuth();
  if (!canEditOwnStorefront(session)) return <div role="alert" className="space-y-3 p-6"><p>需要当前店铺经营账号的实时编辑权限。平台管理账号不能经营或装修店铺。</p><Link className="text-accent underline" to="/">返回工作台</Link></div>;
  return <StorefrontEditorWorkspace />;
}

function StorefrontEditorWorkspace() {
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
  const [restoreConflict, setRestoreConflict] = useState<{ server: StorefrontWorkspace; revision: number } | null>(null);
  const [recovery, setRecovery] = useState<{ server: StorefrontWorkspace; local: LocalDraftRecovery } | null>(null);
  const [preview, setPreview] = useState<StorefrontPreview | null>(null);
  const [previewFrameState, setPreviewFrameState] = useState<PreviewFrameState>("idle");
  const previewFrameRef = useRef<HTMLIFrameElement | null>(null);
  const previewFrameTimerRef = useRef<number | null>(null);
  const [dragIndex, setDragIndex] = useState<number | null>(null);
  const [sortAnnouncement, setSortAnnouncement] = useState("");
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
  useEffect(() => {
    const server = workspaceQuery.data;
    if (!server || server.page_id !== pageIdRef.current || dirtyRef.current) return;
    let local: LocalDraftRecovery | null = null;
    try { local = parseLocalDraft(window.localStorage.getItem(`mapshop_storefront_draft:${server.page_id}`), server.page_id); } catch { local = null; }
    const differs = local && (local.template !== server.draft.template || JSON.stringify(local.modules) !== JSON.stringify(server.draft.modules));
    setWorkspace(server);
    setSelectedId((current) => current || server.draft.modules[0]?.id || "");
    if (differs && local) setRecovery({ server, local });
  }, [workspaceQuery.data]);
  useEffect(() => {
    if (!workspace || !dirty) return;
    try { window.localStorage.setItem(`mapshop_storefront_draft:${workspace.page_id}`, serializeLocalDraft(workspace.page_id, workspace.draft)); } catch { /* recovery is best effort when storage is unavailable */ }
  }, [workspace, dirty]);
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
      else { setDirty(false); setConflict(null); try { window.localStorage.removeItem(`mapshop_storefront_draft:${targetPageId}`); } catch { /* ignore unavailable storage */ } }
    },
    onError: (error, variables) => {
      if (variables.targetPageId !== pageIdRef.current || variables.epoch !== history.epoch) return;
      if (error instanceof StorefrontConflictError) setConflict(error); else toast.err(errorMessage(error));
    },
  });
  useEffect(() => { if (!dirty || conflict || save.isPending || !workspace) return; const timer = window.setTimeout(() => save.mutate({ targetPageId: pageId, draft: workspace.draft, generation: editGenerationRef.current, epoch: history.epoch }), 900); return () => window.clearTimeout(timer); }, [dirty, conflict, pageId, save, workspace]);
  const previewMutation = useMutation({
    mutationFn: async () => {
      const next = await storefrontEditorApi.preview(api, pageId, workspace!.draft.revision);
      // The frame is only mounted after the same real snapshot URL is readable.
      // This prevents a loaded HTML shell from masking a stalled preview query.
      await api.get<Record<string, unknown>>(next.data_url);
      return next;
    },
    onSuccess: (next) => { setPreview(next); setPreviewFrameState("loading"); },
    onError: (error) => { setPreview(null); setPreviewFrameState("error"); toast.err(errorMessage(error)); },
  });
  const revokePreview = useMutation({ mutationFn: () => storefrontEditorApi.revokePreview(api, pageId, preview!.preview_id), onSuccess: () => { setPreview(null); setPreviewFrameState("idle"); }, onError: (error) => toast.err(errorMessage(error)) });
  const publish = useMutation({ mutationFn: () => storefrontEditorApi.publish(api, pageId, workspace!.draft.revision, workspace!.published_revision), onSuccess: async () => { setDirty(false); await refresh(); toast.ok("已发布当前店铺版本。"); }, onError: (error) => toast.err(errorMessage(error)) });
  const restore = useMutation({ mutationFn: ({ revision, expectedPublishedRevision }: { revision: number; expectedPublishedRevision: number | null }) => storefrontEditorApi.restore(api, pageId, revision, expectedPublishedRevision), onSuccess: async () => { setRestoreConflict(null); setDirty(false); await refresh(); toast.ok("已从选定发布版本恢复。"); }, onError: (error, variables) => { if (error instanceof StorefrontRestoreConflictError) setRestoreConflict({ server: error.server, revision: variables.revision }); else toast.err(errorMessage(error)); } });
  const schedule = useMutation({ mutationFn: () => { const input: StorefrontScheduleInput = { ...(scheduleSource!.kind === "draft" ? { draft_revision: scheduleSource!.revision } : { release_revision: scheduleSource!.revision }), expected_published_revision: workspace!.published_revision, publish_at: new Date(scheduleAt).toISOString(), ...(restoreAt ? { restore_at: new Date(restoreAt).toISOString(), ...(restoreRevision ? { restore_release_revision: Number(restoreRevision) } : {}) } : {}) } as StorefrontScheduleInput; return storefrontEditorApi.schedule(api, pageId, input); }, onSuccess: (result) => { queryClient.invalidateQueries({ queryKey: ["erp", "storefront-schedules", pageId] }); queryClient.invalidateQueries({ queryKey: ["erp", "storefront-publication-log", pageId] }); toast.ok(`已排期至 ${new Date(result.schedule.publish_at).toLocaleString()}。`); setScheduleSource(null); setScheduleAt(""); setRestoreAt(""); setRestoreRevision(""); }, onError: (error) => toast.err(errorMessage(error)) });
  const selected = workspace?.draft.modules.find((module) => module.id === selectedId);
  const selectedDefinition = useMemo(() => workspace?.module_registry.find((definition) => definition.type === selected?.type), [workspace?.module_registry, selected?.type]);
  const selectedAvailability = selected && workspace ? getModuleAvailability(selected.type, workspace.module_registry) : null;
  const applyContent = (content: HistoryContent) => {
    const current = workspaceRef.current;
    if (!current) return;
    editGenerationRef.current += 1;
    setWorkspace({ ...current, draft: { ...current.draft, template: content.template as StorefrontTemplate, modules: content.modules } });
    setSelectedId((id) => content.modules.some((module) => module.id === id) ? id : content.modules[0]?.id ?? "");
    setPreview(null);
    setPreviewFrameState("idle");
    setDirty(true);
  };
  const editContent = (content: HistoryContent) => {
    const current = workspaceRef.current;
    if (current && history.record({ template: current.draft.template, modules: current.draft.modules }, content)) applyContent(content);
  };
  const applyPreset = (presetId: Parameters<typeof createStorefrontPresetContent>[0]) => {
    const current = workspaceRef.current;
    const content = createStorefrontPresetContent(presetId);
    const unknown = current?.draft.modules.filter((module) => !getModuleAvailability(module.type, current.module_registry).editable) ?? [];
    editContent({ template: content.template, modules: [...content.modules, ...unknown] });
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
  const clearPreviewFrameTimer = () => {
    if (previewFrameTimerRef.current !== null) {
      window.clearTimeout(previewFrameTimerRef.current);
      previewFrameTimerRef.current = null;
    }
  };
  const inspectPreviewFrame = () => {
    const document = previewFrameRef.current?.contentDocument;
    if (!document) return false;
    const bodyText = document.body?.textContent ?? "";
    if (document.querySelector("[data-storefront-preview]") || (document.querySelector("main") && !/Loading storefront preview…?/.test(bodyText))) {
      clearPreviewFrameTimer();
      setPreviewFrameState("ready");
      return true;
    }
    if (/unavailable|expired|暂不可用|已过期/i.test(bodyText)) {
      clearPreviewFrameTimer();
      setPreviewFrameState("error");
      return true;
    }
    return false;
  };
  const handlePreviewFrameLoad = () => {
    clearPreviewFrameTimer();
    setPreviewFrameState("loading");
    const startedAt = Date.now();
    const poll = () => {
      if (inspectPreviewFrame()) return;
      if (Date.now() - startedAt >= 10000) {
        previewFrameTimerRef.current = null;
        setPreviewFrameState("error");
        return;
      }
      previewFrameTimerRef.current = window.setTimeout(poll, 100);
    };
    poll();
  };
  useEffect(() => () => clearPreviewFrameTimer(), []);

  if (session?.accountType === "platform_manager" || session?.isPlatformAdmin) return <div className="erp-t02-touch-targets space-y-3 p-6"><h1 className="text-2xl font-semibold">店铺装修</h1><p className="max-w-2xl text-dim">平台管理账号不能写入商家或自营店铺的装修草稿。</p><Link className="text-accent hover:underline" to="/store?tab=content">前往商城公共内容</Link></div>;
  if (pagesQuery.isPending) return <p className="p-6 text-dim">正在发现当前店铺页面…</p>;
  if (pagesQuery.isError) return <div className="erp-t02-touch-targets space-y-3 p-6 text-err"><p>店铺页面不可用：{errorMessage(pagesQuery.error)}</p><Button onClick={() => pagesQuery.refetch()}>重试</Button></div>;
  if (!pagesQuery.data?.pages.length && !createFirstPage.isPending) {
    const hasSite = !!pagesQuery.data?.site;
    return <div className="erp-t02-touch-targets mx-auto max-w-6xl space-y-5 p-6">
      <div><h1 className="text-2xl font-semibold">创建首个店铺页面</h1><p className="mt-1 max-w-3xl text-sm leading-6 text-dim">先选择一个受控布局并填写基本信息。页面和站点均由服务端创建并绑定当前商家或自营租户；不会使用本地示例数据。</p></div>
      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)]">
        <div className="order-2 space-y-4 lg:order-1">
          <div className="rounded-xl border border-border bg-panel p-4"><p className="text-sm font-semibold">创建步骤</p><ol className="mt-3 space-y-3 text-sm"><li className="flex gap-3"><span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-accent text-xs text-white">1</span><span>填写站点与首个页面的基本信息。</span></li><li className="flex gap-3"><span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-accent text-xs text-white">2</span><span>选择一个已审核模板，作为草稿初始布局。</span></li><li className="flex gap-3"><span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-accent text-xs text-white">3</span><span>创建后进入装修器，用真实店铺目录生成桌面或移动买家预览。</span></li><li className="flex gap-3"><span className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-surface text-xs text-dim">4</span><span className="text-dim">确认草稿无误后再保存并发布，创建动作不会自动发布。</span></li></ol></div>
          <div className="space-y-3 rounded-xl border border-border bg-panel p-4">{!hasSite && <><Field label="站点代码 *"><input className={inputCls} value={newPage.siteCode} onChange={(event) => setNewPage({ ...newPage, siteCode: event.target.value })} placeholder="如 acme-store" /></Field><Field label="站点名称 *"><input className={inputCls} value={newPage.siteName} onChange={(event) => setNewPage({ ...newPage, siteName: event.target.value })} placeholder="如 Acme Store" /></Field></>}<Field label="页面 slug *"><input className={inputCls} value={newPage.slug} onChange={(event) => setNewPage({ ...newPage, slug: event.target.value })} placeholder="如 home" /></Field><Field label="页面标题 *"><input className={inputCls} value={newPage.title} onChange={(event) => setNewPage({ ...newPage, title: event.target.value })} placeholder="如 店铺首页" /></Field><Field label="已审核模板"><select className={inputCls} value={newPage.template} onChange={(event) => setNewPage({ ...newPage, template: event.target.value as StorefrontTemplate })}>{Object.entries(TEMPLATE_LABELS).map(([template, label]) => <option key={template} value={template}>{label}</option>)}</select></Field><Button disabled={createFirstPage.isPending || !newPage.slug.trim() || !newPage.title.trim() || (!hasSite && (!newPage.siteCode.trim() || !newPage.siteName.trim()))} onClick={() => createFirstPage.mutate()}>{createFirstPage.isPending ? "创建中…" : "创建并开始装修"}</Button></div>
        </div>
        <div className="order-1 lg:order-2"><CreatePageTemplatePreview template={newPage.template} onTemplateChange={(template) => setNewPage({ ...newPage, template })} /></div>
      </div>
    </div>;
  }
  if (workspaceQuery.isPending) return <p className="p-6 text-dim">正在读取当前店铺的装修草稿…</p>;
  if (workspaceQuery.isError || !workspace) return <div className="erp-t02-touch-targets space-y-3 p-6 text-err"><p>装修工作区不可用：{workspaceQuery.isError ? errorMessage(workspaceQuery.error) : "服务端未返回可编辑的店铺工作区。"}</p><Button onClick={() => workspaceQuery.refetch()}>重试</Button></div>;

  return <div className="erp-t02-touch-targets space-y-4 p-4 lg:p-6">
    <header className="flex flex-wrap items-center justify-between gap-3"><div><h1 className="text-2xl font-semibold">店铺装修</h1><div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-dim"><select className={inputCls} value={pageId} onChange={(event) => { history.reset(); pageIdRef.current = event.target.value; editGenerationRef.current += 1; setPageId(event.target.value); setWorkspace(null); setDirty(false); setConflict(null); setPreview(null); setPreviewFrameState("idle"); }} aria-label="选择店铺页面">{pagesQuery.data.pages.map((page) => <option key={page.id} value={page.id}>{page.title || page.slug}</option>)}</select><span>草稿修订 {workspace.draft.revision}{workspace.published_revision ? ` · 已发布 ${workspace.published_revision}` : " · 尚未发布"}</span></div></div><div className="flex flex-wrap items-center gap-2"><Button variant="ghost" disabled={!history.canUndo || !!conflict || publish.isPending || restore.isPending} onClick={() => travelHistory("undo")}>撤销</Button><Button variant="ghost" disabled={!history.canRedo || !!conflict || publish.isPending || restore.isPending} onClick={() => travelHistory("redo")}>重做</Button><span className="text-xs text-dim" role="status">{conflict ? "检测到其他编辑者的改动" : save.isPending ? "正在保存草稿…" : dirty ? "草稿待保存" : "草稿已保存"}</span><div className="rounded-lg border border-border p-0.5"><button className={device === "desktop" ? "rounded-md bg-accent px-2 py-1 text-xs text-white" : "px-2 py-1 text-xs"} onClick={() => setDevice("desktop")}>桌面</button><button className={device === "mobile" ? "rounded-md bg-accent px-2 py-1 text-xs text-white" : "px-2 py-1 text-xs"} onClick={() => setDevice("mobile")}>移动</button></div><Button variant="ghost" disabled={dirty || previewMutation.isPending} onClick={() => previewMutation.mutate()}>{previewMutation.isPending ? "生成预览…" : "预览"}</Button><Button variant="ghost" disabled={dirty || !!conflict} onClick={() => setScheduleSource({ kind: "draft", revision: workspace.draft.revision })}>定时发布</Button><Button disabled={dirty || save.isPending || publish.isPending || !!conflict} onClick={() => publish.mutate()}>{publish.isPending ? "发布中…" : "发布"}</Button></div></header>
    <StorefrontSchedulesPanel key={pageId} api={api} pageId={pageId} refreshKey={releasesQuery.dataUpdatedAt} />
    <StorefrontReleaseDiffPanel api={api} pageId={pageId} releases={releasesQuery.data?.releases ?? []} publishedRevision={workspace.published_revision} />
    {preview && <div className="flex flex-wrap items-center gap-3 rounded-xl border border-accent/30 bg-accent/5 p-3 text-sm"><a className="font-medium text-accent hover:underline" href={preview.frame_url} target="_blank" rel="noreferrer">打开只读预览（至 {new Date(preview.expires_at).toLocaleString()}）</a><Button variant="ghost" disabled={revokePreview.isPending} onClick={() => revokePreview.mutate()}>撤销预览</Button></div>}
    {conflict && <div className="flex flex-wrap items-center gap-3 rounded-xl border border-warn/40 bg-warn/10 p-4 text-sm"><span>服务器已到草稿修订 {conflict.server.draft.revision}，本地未保存编辑仍保留。</span><Button variant="ghost" onClick={() => { history.reset(); editGenerationRef.current += 1; queryClient.setQueryData(["erp", "storefront-workspace", pageId], conflict.server); setWorkspace(conflict.server); setDirty(false); setConflict(null); }}>加载服务端版本</Button><Button onClick={() => { editGenerationRef.current += 1; setWorkspace({ ...workspace, draft: { ...workspace.draft, revision: conflict.server.draft.revision } }); setConflict(null); setDirty(true); }}>以最新修订重试保存</Button></div>}
    {restoreConflict && <div role="alert" data-testid="storefront-restore-conflict" className="flex flex-wrap items-center gap-3 rounded-xl border border-warn/40 bg-warn/10 p-4 text-sm"><span>线上版本已更新到修订 {restoreConflict.server.published_revision}，本次恢复未执行，发布指针和历史未改变。</span><Button variant="ghost" onClick={() => { queryClient.setQueryData(["erp", "storefront-workspace", pageId], restoreConflict.server); setWorkspace(restoreConflict.server); setRestoreConflict(null); }}>加载最新线上版本</Button><Button disabled={restore.isPending} onClick={() => restore.mutate({ revision: restoreConflict.revision, expectedPublishedRevision: restoreConflict.server.published_revision })}>{restore.isPending ? "恢复中…" : "使用最新线上版本重试恢复"}</Button></div>}
    {recovery && <div role="alert" className="flex flex-wrap items-center gap-3 rounded-xl border border-accent/40 bg-accent/5 p-4 text-sm"><span>发现刷新前未保存的本地编辑，请选择恢复方式。</span><Button onClick={() => { const local = recovery.local; history.reset(); editGenerationRef.current += 1; setWorkspace({ ...recovery.server, draft: { ...recovery.server.draft, revision: local.revision, template: local.template as StorefrontTemplate, modules: local.modules } }); setRecovery(null); setDirty(true); }}>保留本地编辑</Button><Button variant="ghost" onClick={() => { history.reset(); try { window.localStorage.removeItem(`mapshop_storefront_draft:${recovery.server.page_id}`); } catch { /* ignore unavailable storage */ } setWorkspace(recovery.server); setRecovery(null); setDirty(false); }}>加载服务端版本</Button></div>}
    <div className="grid min-h-[620px] gap-4 xl:grid-cols-[260px_minmax(0,1fr)_300px]">
      <aside className="space-y-4 rounded-xl border border-border bg-panel p-3"><div><p className="text-sm font-semibold">已审核模板</p><p className="mt-1 text-xs text-dim">模板和模块类型由服务端验证。</p></div><section aria-label="受控店铺预设" className="space-y-2 rounded-lg border border-border bg-surface p-3"><div><h3 className="text-sm font-semibold">受控店铺预设</h3><p className="mt-1 text-xs leading-5 text-dim">预设只替换店铺内容模块；平台导航、购物车与关键购买信息由外层固定区保留。</p></div><div className="grid gap-2">{STOREFRONT_PRESETS.map((preset) => <button key={preset.id} type="button" data-testid={`storefront-preset-${preset.id}`} className="rounded-md border border-border bg-panel px-3 py-2 text-left text-sm hover:border-accent focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2" onClick={() => applyPreset(preset.id)}><strong className="block">{preset.label}</strong><span className="mt-1 block text-xs leading-4 text-dim">{preset.description}</span></button>)}</div></section><select className={inputCls} value={workspace.draft.template} onChange={(event) => { editContent({ template: event.target.value, modules: workspace.draft.modules }); }}>{workspace.templates.map((template) => <option key={template} value={template}>{TEMPLATE_LABELS[template]}</option>)}</select><div className="border-t border-border pt-4"><p className="text-sm font-semibold">添加模块</p><div className="mt-2 space-y-2">{workspace.module_registry.map((definition) => <button key={definition.type} className="w-full rounded-lg bg-surface px-3 py-2 text-left text-sm hover:bg-accent/10" onClick={() => { const module: StorefrontModule = { id: crypto.randomUUID(), type: definition.type, config: structuredClone(definition.default_config), visibility: { enabled: true, countries: [] } }; updateModules([...workspace.draft.modules, module]); setSelectedId(module.id); }}>{definition.label}</button>)}</div></div></aside>
      <section className="overflow-auto rounded-xl border border-border bg-canvas p-4" aria-label="店铺装修画布"><div className={device === "mobile" ? "mx-auto w-[390px] max-w-full" : "w-full"}>{preview ? <div className="space-y-2" data-testid="storefront-preview-frame-shell"><iframe key={`${pageId}:${preview.preview_id}:${device}`} ref={previewFrameRef} title="店铺草稿预览" className="h-[560px] w-full rounded-lg border border-border bg-white" src={preview.frame_url} onLoad={handlePreviewFrameLoad} onError={() => { clearPreviewFrameTimer(); setPreviewFrameState("error"); }} aria-busy={previewFrameState === "loading"} /><div className="flex items-center justify-between gap-3 text-xs" role="status" aria-live="polite">{previewFrameState === "loading" && <span>正在载入买家{device === "mobile" ? "移动" : "桌面"}预览…</span>}{previewFrameState === "ready" && <span className="text-accent">买家预览已就绪</span>}{previewFrameState === "error" && <><span className="text-err">买家预览暂不可用，未显示旧内容。</span><Button variant="ghost" disabled={previewMutation.isPending} data-testid="storefront-preview-reload" onClick={() => { setPreview(null); setPreviewFrameState("idle"); previewMutation.mutate(); }}>重新加载预览</Button></>}</div></div> : <div className="flex h-[560px] items-center justify-center rounded-lg border border-dashed border-border bg-panel p-6 text-center text-sm text-dim">生成临时预览后，此处会使用与公开页面一致的服务端 HTML 渲染器。</div>}</div><p id="module-sort-help" className="sr-only">聚焦模块后按 Alt 加上或下箭头排序。已在边界的模块不能继续移动。</p><div role="status" aria-live="polite" className="sr-only">{sortAnnouncement}</div><ol className="mt-4 space-y-2" aria-label="模块排序" aria-describedby="module-sort-help">{workspace.draft.modules.map((module, index) => <li key={module.id} tabIndex={0} aria-setsize={workspace.draft.modules.length} aria-posinset={index + 1} draggable onKeyDown={(event) => { if (!event.altKey || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return; event.preventDefault(); const nextIndex = index + (event.key === "ArrowUp" ? -1 : 1); if (nextIndex < 0 || nextIndex >= workspace.draft.modules.length) { setSortAnnouncement(`模块已在${event.key === "ArrowUp" ? "顶部" : "底部"}，无法继续移动。`); return; } updateModules(moveModule(workspace.draft.modules, index, nextIndex)); setSortAnnouncement(`模块已移动到第 ${nextIndex + 1} 项。`); }} onDragStart={() => setDragIndex(index)} onDragOver={(event) => event.preventDefault()} onDrop={() => { if (dragIndex !== null) updateModules(moveModule(workspace.draft.modules, dragIndex, index)); setDragIndex(null); }} className={"flex items-center gap-2 rounded-lg border p-2 " + (selectedId === module.id ? "border-accent bg-accent/5" : "border-border bg-panel")}><button className="min-w-0 flex-1 text-left text-sm" onClick={() => setSelectedId(module.id)}>{!module.visibility.enabled ? "已隐藏 · " : ""}{getModuleAvailability(module.type, workspace.module_registry).editable ? workspace.module_registry.find((definition) => definition.type === module.type)?.label : `不可编辑模块 · ${module.type}`}</button>{!getModuleAvailability(module.type, workspace.module_registry).editable && <span role="status" className="sr-only">{getModuleAvailability(module.type, workspace.module_registry).reason}</span>}<button className="rounded px-2 py-1 text-xs hover:bg-surface" aria-label="上移" disabled={index === 0} onClick={() => { if (index > 0) { updateModules(moveModule(workspace.draft.modules, index, index - 1)); setSortAnnouncement(`模块已移动到第 ${index} 项。`); } }}>上移</button><button className="rounded px-2 py-1 text-xs hover:bg-surface" aria-label="下移" disabled={index === workspace.draft.modules.length - 1} onClick={() => { if (index < workspace.draft.modules.length - 1) { updateModules(moveModule(workspace.draft.modules, index, index + 1)); setSortAnnouncement(`模块已移动到第 ${index + 2} 项。`); } }}>下移</button></li>)}</ol></section>
      <aside className="rounded-xl border border-border bg-panel p-4">{!selected ? <p className="text-sm text-dim">从画布选择一个模块以编辑属性。</p> : <div className="space-y-4"><div className="flex items-center justify-between gap-2"><p className="font-semibold">{selectedDefinition?.label || selected.type}</p>{selectedAvailability && !selectedAvailability.editable && <p role="alert" className="text-xs text-warn">{selectedAvailability.reason}</p>}<button className="text-xs text-err" disabled={selectedAvailability ? !selectedAvailability.editable : false} title={selectedAvailability?.reason} onClick={() => { updateModules(workspace.draft.modules.filter((module) => module.id !== selected.id)); setSelectedId(workspace.draft.modules.find((module) => module.id !== selected.id)?.id || ""); }}>删除</button></div><div className="flex gap-2"><Button variant="ghost" disabled={selectedAvailability ? !selectedAvailability.editable : false} onClick={() => { const copied = copyModule(selected); updateModules([...workspace.draft.modules, copied]); setSelectedId(copied.id); }}>复制</Button><Button variant="ghost" disabled={selectedAvailability ? !selectedAvailability.editable : false} onClick={() => updateModule({ ...selected, visibility: { ...selected.visibility, enabled: !selected.visibility.enabled } })}>{selected.visibility.enabled ? "隐藏" : "显示"}</Button></div>{moduleConfigFields(selectedDefinition?.schema).map((field) => <ModuleConfigInput key={field.key} field={field} value={selected.config[field.key]} onChange={(value) => updateModule({ ...selected, config: { ...selected.config, [field.key]: value } })} />)}</div>}{selected?.type === "hero" && <StorefrontArtworkPicker value={selected.config.image_url} onSelect={(url) => updateModule({ ...selected, config: { ...selected, image_url: url } })} />}<div className="mt-6 border-t border-border pt-4"><p className="text-sm font-semibold">发布历史（当前线上版本 {workspace.published_revision ?? "尚未发布"}）</p>{releasesQuery.isError ? <button className="mt-2 text-xs text-accent hover:underline" onClick={() => releasesQuery.refetch()}>重新读取历史</button> : <div className="mt-2 space-y-2">{(releasesQuery.data?.releases ?? []).map((release) => <div key={release.revision} data-testid={`storefront-release-${release.revision}`} className="flex items-center justify-between gap-2 text-xs"><span>修订 {release.revision}{release.revision === workspace.published_revision ? " · 当前线上" : ""}{release.kind ? ` · ${release.kind}` : ""}{release.published_by ? ` · ${release.published_by}` : ""}{release.published_at ? ` · ${new Date(release.published_at).toLocaleString()}` : ""}</span><div className="flex gap-2"><button className="text-accent hover:underline" onClick={() => setScheduleSource({ kind: "release", revision: release.revision })}>定时发布</button><button className="text-accent hover:underline disabled:opacity-50" disabled={restore.isPending} onClick={() => restore.mutate({ revision: release.revision, expectedPublishedRevision: workspace.published_revision })}>恢复</button></div></div>)}</div>}{scheduleSource && <div className="mt-3 space-y-2 rounded-lg bg-surface p-3"><p className="text-xs text-dim">为{scheduleSource.kind === "draft" ? "当前草稿（提交后将冻结为不可变版本）" : `修订 ${scheduleSource.revision}`}设置发布时间。</p><input className={inputCls} type="datetime-local" value={scheduleAt} onChange={(event) => setScheduleAt(event.target.value)} /><p className="pt-1 text-xs text-dim">可选：活动结束后恢复指定已发布版本。</p><select className={inputCls} value={restoreRevision} onChange={(event) => setRestoreRevision(event.target.value)}><option value="">不自动恢复</option>{(releasesQuery.data?.releases ?? []).map((release) => <option key={release.revision} value={release.revision}>恢复修订 {release.revision}</option>)}</select>{restoreRevision && <input className={inputCls} type="datetime-local" value={restoreAt} onChange={(event) => setRestoreAt(event.target.value)} />}<div className="flex gap-2"><Button variant="ghost" onClick={() => { setScheduleSource(null); setScheduleAt(""); setRestoreAt(""); setRestoreRevision(""); }}>取消</Button><Button disabled={!scheduleAt || (restoreRevision !== "" && !restoreAt) || schedule.isPending} onClick={() => schedule.mutate()}>{schedule.isPending ? "提交中…" : "确认排期"}</Button></div></div>}</div></aside>
    </div>
  </div>;
}
