// CRM（跨境 B2B 客户管理 + Agent 智能）
// 总览 / 联系人列表+筛选 / 客户详情抽屉（AI 富集·多语言跟进草稿·下一步最佳动作+互动时间线+待办任务）
import { useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type CrmAccount, type CrmContact, type CrmContactIn, type CrmDeal, type CrmImportResult, type CrmInteraction, type CrmPipeline, type CrmPipelineBucket, type CrmPipelineStage, type CrmPropertyDefinition, type CrmPropertyDefinitionIn, type CrmTask } from "../api";
import {
  Badge, Card, Modal, PageHeader, Table, fmtMoney, fmtTime, inputCls, selectCls, useToast,
} from "../components/ui";

type Tone = "accent" | "err" | "warn" | "neutral";

const STATUS_LABEL: Record<string, string> = { lead: "线索", active: "活跃", vip: "VIP", lost: "流失" };
const STATUS_TONE: Record<string, Tone> = { lead: "neutral", active: "accent", vip: "accent", lost: "err" };
const SEGMENT_LABEL: Record<string, string> = { lead: "线索", regular: "常规", vip: "VIP", at_risk: "高风险" };
const SEGMENT_TONE: Record<string, Tone> = { lead: "neutral", regular: "neutral", vip: "accent", at_risk: "err" };
const PRIORITY_TONE: Record<string, Tone> = { high: "err", normal: "warn", low: "neutral" };
const DEAL_STAGES = ["qualification", "discovery", "proposal", "negotiation", "closed_won", "closed_lost"] as const;
const OPEN_STAGE_DEFAULTS: Record<string, { probability_bps: number; forecast_category: string }> = {
  qualification: { probability_bps: 1000, forecast_category: "pipeline" },
  discovery: { probability_bps: 2500, forecast_category: "pipeline" },
  proposal: { probability_bps: 5000, forecast_category: "best_case" },
  negotiation: { probability_bps: 7500, forecast_category: "commit" },
};

const statusLabel = (s: string) => STATUS_LABEL[s] ?? s;
const segmentLabel = (s: string) => SEGMENT_LABEL[s] ?? (s || "—");
const healthTone = (s: number): Tone => (s < 50 ? "err" : s < 80 ? "warn" : "accent");
const DEFAULT_CONTACT_COLUMNS = ["name", "email", "country", "segment", "status", "lifecycle_stage", "health_score", "lifetime_value_cents", "last_order_at"];
const CONTACT_COLUMN_LABELS: Record<string, string> = {
  name: "姓名 / 公司", email: "邮箱", phone: "电话", country: "国家 / 语言",
  segment: "分群", status: "状态", lifecycle_stage: "生命周期", owner_id: "负责人",
  tags: "标签", health_score: "健康分", lifetime_value_cents: "LTV", order_count: "订单数",
  last_order_at: "最近下单",
};

export function CRMPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [segment, setSegment] = useState("");
  const [customFilterKey, setCustomFilterKey] = useState("");
  const [customFilterValue, setCustomFilterValue] = useState("");
  const [includeArchived, setIncludeArchived] = useState(false);
  const [accountPage, setAccountPage] = useState(1);
  const [dealPage, setDealPage] = useState(1);
  const [contactPage, setContactPage] = useState(1);
  const [showForm, setShowForm] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [view, setView] = useState<"contacts" | "accounts" | "pipeline" | "tasks">("contacts");
  const [showAccountForm, setShowAccountForm] = useState(false);
  const [showDealForm, setShowDealForm] = useState(false);
  const [dealPipeline, setDealPipeline] = useState("");
  const [dealStage, setDealStage] = useState("");
  const [dealOwner, setDealOwner] = useState("");
  const [selectedAccount, setSelectedAccount] = useState<string | null>(null);
  const [showTaskForm, setShowTaskForm] = useState(false);
  const [selectedContacts, setSelectedContacts] = useState<Set<string>>(new Set());
  const [bulkOwner, setBulkOwner] = useState("");
  const [bulkLifecycle, setBulkLifecycle] = useState("");
  const [bulkTags, setBulkTags] = useState("");
  const [bulkTagOperation, setBulkTagOperation] = useState<"add" | "remove" | "replace">("add");
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importPreview, setImportPreview] = useState<CrmImportResult | null>(null);
  const importInput = useRef<HTMLInputElement>(null);
  const [taskStatus, setTaskStatus] = useState("");
  const [taskPriority, setTaskPriority] = useState("");
  const [taskOverdue, setTaskOverdue] = useState(false);
  const [showPropertyManager, setShowPropertyManager] = useState(false);
  const [showPipelineManager, setShowPipelineManager] = useState(false);
  const [selectedViewId, setSelectedViewId] = useState("");
  const [visibleColumns, setVisibleColumns] = useState<string[]>(DEFAULT_CONTACT_COLUMNS);
  const [contactSort, setContactSort] = useState<{ field: string; direction: "asc" | "desc" } | null>(null);

  const { data: overview } = useQuery({
    queryKey: ["erp", "crm", "overview"],
    queryFn: () => erpApi(api).crmOverview(),
  });
  const { data: propertiesData } = useQuery({ queryKey: ["erp", "crm", "properties", "active"], queryFn: () => erpApi(api).crmProperties("active") });
  const { data: allPropertiesData } = useQuery({ queryKey: ["erp", "crm", "properties", "all"], queryFn: () => erpApi(api).crmProperties("all"), enabled: showPropertyManager });
  const { data: viewsData } = useQuery({ queryKey: ["erp", "crm", "views"], queryFn: () => erpApi(api).crmSavedViews("active") });
  const { data: pipelinesData } = useQuery({ queryKey: ["erp", "crm", "pipelines"], queryFn: () => erpApi(api).crmPipelines() });
  const customFieldsFilter = customFilterKey && customFilterValue !== "" ? { [customFilterKey]: { op: "eq", value: (() => { const p = propertiesData?.properties.find((x) => x.key === customFilterKey); return p?.type === "number" ? Number(customFilterValue) : p?.type === "boolean" ? customFilterValue === "true" : customFilterValue; })() } } : undefined;
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["erp", "crm", "contacts", { search, status, segment, includeArchived, customFieldsFilter, contactSort, contactPage }],
    queryFn: () => erpApi(api).crmContacts({ search, status, segment, include_archived: includeArchived, sort_field: contactSort?.field ?? "updated_at", sort_direction: contactSort?.direction ?? "desc", custom_fields: customFieldsFilter, page: contactPage, page_size: 100 }),
  });
  const { data: accountsData } = useQuery({ queryKey: ["erp", "crm", "accounts", includeArchived, accountPage], queryFn: () => erpApi(api).crmAccounts(undefined, includeArchived, accountPage, 50) });
  const { data: dealsData } = useQuery({ queryKey: ["erp", "crm", "deals", dealPipeline, dealStage, dealOwner, includeArchived, dealPage], queryFn: () => erpApi(api).crmDeals({ ...(dealPipeline ? { pipeline_id: dealPipeline } : {}), stage: dealStage, owner_id: dealOwner, include_archived: includeArchived, page: dealPage, page_size: 50 }) });
  const { data: pipelineData } = useQuery({ queryKey: ["erp", "crm", "pipeline", includeArchived, dealPipeline], queryFn: () => erpApi(api).crmPipeline(includeArchived, dealPipeline || undefined) });
  const { data: taskData, isLoading: tasksLoading, refetch: refetchTasks } = useQuery({
    queryKey: ["erp", "crm", "tasks", taskStatus, taskPriority, taskOverdue],
    queryFn: () => erpApi(api).crmTasks({ status: taskStatus, priority: taskPriority, overdue: taskOverdue, include_archived: includeArchived, page_size: 500 }),
    enabled: view === "tasks",
  });
  const { data: taskContactsData } = useQuery({
    queryKey: ["erp", "crm", "task-contacts"],
    queryFn: () => erpApi(api).crmContacts({ page_size: 200 }),
    enabled: view === "tasks" || showTaskForm,
  });

  const err = (e: unknown, fallback: string) => toast.err(e instanceof ApiClientError ? e.message : fallback);
  const invalidateList = () => {
    qc.invalidateQueries({ queryKey: ["erp", "crm", "contacts"] });
    qc.invalidateQueries({ queryKey: ["erp", "crm", "overview"] });
    qc.invalidateQueries({ queryKey: ["erp", "crm", "tasks"] });
  };

  const bulkUpdate = useMutation({
    mutationFn: () => erpApi(api).bulkUpdateCrmContacts({
      contact_ids: Array.from(selectedContacts),
      ...(bulkOwner !== "" ? { owner_id: bulkOwner } : {}),
      ...(bulkLifecycle ? { lifecycle_stage: bulkLifecycle } : {}),
      ...(bulkTags !== "" || bulkTagOperation === "replace" ? { tags: bulkTags.split(",").map((x) => x.trim()).filter(Boolean), tag_operation: bulkTagOperation } : {}),
    }),
    onSuccess: (r) => { setSelectedContacts(new Set()); setBulkOwner(""); setBulkLifecycle(""); setBulkTags(""); setBulkTagOperation("add"); invalidateList(); toast.ok(`已批量更新 ${r.updated} 位联系人`); },
    onError: (e) => err(e, "批量更新失败"),
  });

  const importContacts = useMutation({
    mutationFn: async ({ dryRun }: { dryRun: boolean }) => {
      if (!importFile) throw new Error("请选择 CSV 文件");
      const form = new FormData(); form.append("file", importFile);
      const res = await fetch(erpApi(api).crmContactsImportUrl(dryRun), {
        method: "POST", headers: api.accessToken() ? { Authorization: `Bearer ${api.accessToken()}` } : {}, body: form,
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(String(body.detail || "CSV 导入失败"));
      return body as CrmImportResult;
    },
    onSuccess: (result, variables) => {
      if (variables.dryRun) setImportPreview(result);
      else { setImportFile(null); setImportPreview(null); if (importInput.current) importInput.current.value = ""; invalidateList(); toast.ok(`CSV 导入完成：新增 ${result.created}，更新 ${result.updated}`); }
    },
    onError: (e) => err(e, "CSV 导入失败"),
  });

  const exportContacts = useMutation({
    mutationFn: async () => {
      const res = await fetch(erpApi(api).crmContactsCsvUrl({ search, status, segment, include_archived: includeArchived, custom_fields: customFieldsFilter }), { headers: api.accessToken() ? { Authorization: `Bearer ${api.accessToken()}` } : {} });
      if (!res.ok) throw new Error("导出失败");
      const blob = await res.blob(); const url = URL.createObjectURL(blob); const a = document.createElement("a");
      a.href = url; a.download = "crm_contacts.csv"; document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
    }, onSuccess: () => toast.ok("联系人 CSV 已导出"), onError: (e) => err(e, "导出失败"),
  });
  const restoreContact = useMutation({ mutationFn: (id: string) => erpApi(api).restoreCrmContact(id), onSuccess: () => { invalidateList(); toast.ok("联系人已恢复"); }, onError: (e) => err(e, "恢复联系人失败") });
  const archiveAccount = useMutation({ mutationFn: (account: CrmAccount) => account.archived_at ? erpApi(api).restoreCrmAccount(account.id) : erpApi(api).archiveCrmAccount(account.id), onSuccess: () => { qc.invalidateQueries({ queryKey: ["erp", "crm", "accounts"] }); }, onError: (e) => err(e, "账户归档操作失败") });
  const saveView = useMutation({ mutationFn: (name: string) => erpApi(api).createCrmSavedView({ name, filters: { search, status, segment, ...(customFieldsFilter ? { custom_fields: customFieldsFilter } : {}) }, columns: visibleColumns, sort: contactSort ? [contactSort] : [] }), onSuccess: () => { qc.invalidateQueries({ queryKey: ["erp", "crm", "views"] }); toast.ok("视图已保存"); }, onError: (e) => err(e, "保存视图失败") });
  const deleteView = useMutation({ mutationFn: (id: string) => erpApi(api).deleteCrmSavedView(id), onSuccess: () => { setSelectedViewId(""); qc.invalidateQueries({ queryKey: ["erp", "crm", "views"] }); toast.ok("视图已删除"); }, onError: (e) => err(e, "删除视图失败") });
  const applyView = (id: string) => {
    setSelectedViewId(id);
    const saved = viewsData?.views.find((v) => v.id === id);
    const filters = saved?.filters ?? {};
    setSearch(String(filters.search ?? "")); setStatus(String(filters.status ?? "")); setSegment(String(filters.segment ?? ""));
    const custom = filters.custom_fields as Record<string, unknown> | undefined;
    const key = custom ? Object.keys(custom)[0] : ""; const condition = key ? custom?.[key] : undefined;
    setCustomFilterKey(key ?? "");
    setCustomFilterValue(condition && typeof condition === "object" && "value" in condition ? String((condition as { value: unknown }).value) : condition == null ? "" : String(condition));
    if (saved?.columns?.length) setVisibleColumns(saved.columns);
    else setVisibleColumns(DEFAULT_CONTACT_COLUMNS);
    const sort = saved?.sort?.[0];
    if (sort && typeof sort.field === "string" && (sort.direction === "asc" || sort.direction === "desc")) setContactSort({ field: sort.field, direction: sort.direction });
    else setContactSort(null);
  };

  const rows: CrmContact[] = useMemo(() => data?.contacts ?? [], [data]);
  const columnOptions = useMemo(() => [
    ...Object.keys(CONTACT_COLUMN_LABELS),
    ...(propertiesData?.properties ?? []).map((property) => property.key),
  ], [propertiesData]);

  const overviewCurrencies = overview?.currencies?.length ? overview.currencies : ["USD"];
  const currencyTotals = overview?.pipeline_by_currency ?? {};
  const metrics = [
    { label: "联系人", value: overview?.total_contacts ?? 0, tone: "text-text" },
    { label: "流失风险", value: overview?.at_risk ?? 0, tone: (overview?.at_risk ?? 0) > 0 ? "text-err" : "text-text" },
    { label: "待办任务", value: overview?.open_tasks ?? 0, tone: "text-text" },
    { label: "逾期任务", value: overview?.overdue_tasks ?? 0, tone: (overview?.overdue_tasks ?? 0) > 0 ? "text-err" : "text-text" },
    ...overviewCurrencies.map((currency) => ({
      label: `开放管道 · ${currency}`,
      value: fmtMoney(currencyTotals[currency]?.open_pipeline_cents ?? 0, currency === "UNKNOWN" ? "USD" : currency),
      tone: "text-text",
    })),
    ...overviewCurrencies.map((currency) => ({
      label: `加权预测 · ${currency}`,
      value: fmtMoney(currencyTotals[currency]?.weighted_forecast_cents ?? 0, currency === "UNKNOWN" ? "USD" : currency),
      tone: "text-accent",
    })),
  ];

  return (
    <div className="space-y-4">
      <PageHeader
        title="客户管理 · CRM"
        desc="跨境 B2B 客户档案 + Agent 智能（富集 / 多语言跟进 / 下一步最佳动作）"
        actions={<div className="flex gap-2"><Button variant="ghost" onClick={() => setShowPropertyManager(true)}>管理属性</Button><Button variant="ghost" onClick={() => setShowPipelineManager(true)}>管理管道</Button><Button variant="ghost" onClick={() => setShowAccountForm(true)}>新建账户</Button><Button variant="primary" onClick={() => view === "pipeline" ? setShowDealForm(true) : view === "tasks" ? setShowTaskForm(true) : setShowForm(true)}>{view === "pipeline" ? "新建商机" : view === "tasks" ? "新建任务" : "新建客户"}</Button></div>}
      />

      <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
        {metrics.map((m) => (
          <Card key={m.label} bodyClass="p-3">
            <p className="text-xs text-dim">{m.label}</p>
            <p className={`mt-1 text-2xl font-semibold ${m.tone}`}>{m.value}</p>
          </Card>
        ))}
      </div>

      {(overview?.recent_activities?.length ?? 0) > 0 && <Card bodyClass="p-3" title="近期活动">
        <div className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
          {(overview?.recent_activities ?? []).slice(0, 5).map((i) => <span key={i.id}><b>{i.contact_name || "联系人"}</b> · {i.summary || i.channel} <span className="text-xs text-dim">{fmtTime(i.occurred_at || i.created_at)}</span></span>)}
        </div>
      </Card>}

      <div className="flex gap-1 border-b border-border text-sm">
        {([['contacts','联系人'], ['accounts','账户'], ['pipeline','销售管道'], ['tasks','任务运营']] as const).map(([key, label]) => <button key={key} className={`px-3 py-2 ${view === key ? "border-b-2 border-accent text-accent" : "text-dim"}`} onClick={() => setView(key)}>{label}</button>)}
      </div>

      {view === "accounts" && <Card bodyClass="p-0" title={`账户（${accountsData?.total ?? 0}）`}><Table<CrmAccount> rowKey={(a) => a.id} onRowClick={a=>setSelectedAccount(a.id)} empty="暂无账户" cols={[{key:"name",label:"账户",render:a=><div><div className="font-medium">{a.name}</div><div className="text-xs text-dim">{a.domain || "—"}</div></div>},{key:"industry",label:"行业",render:a=>a.industry||"—"},{key:"country",label:"国家",render:a=>a.country||"—"},{key:"owner",label:"负责人",render:a=>a.owner_id||"—"},{key:"actions",label:"操作",action:true,render:a=><Button variant="ghost" onClick={(e)=>{e.stopPropagation(); archiveAccount.mutate(a)}}>{a.archived_at ? "恢复" : "归档"}</Button>}]} rows={accountsData?.accounts ?? []}/><div className="flex items-center justify-end gap-2 p-3 text-xs"><Button variant="ghost" disabled={accountPage <= 1} onClick={()=>setAccountPage((p)=>p-1)}>上一页</Button><span className="text-dim">第 {accountPage} 页</span><Button variant="ghost" disabled={accountPage * 50 >= (accountsData?.total ?? 0)} onClick={()=>setAccountPage((p)=>p+1)}>下一页</Button></div></Card>}
      {view === "pipeline" && <PipelineView
        deals={dealsData?.deals ?? []}
        accounts={accountsData?.accounts ?? []}
        contacts={rows}
        pipelines={pipelinesData?.pipelines ?? []}
        pipeline={pipelineData?.pipeline ?? {}}
        forecast={pipelineData?.forecast ?? {}}
        currencies={pipelineData?.currencies ?? []}
        pipelineByCurrency={pipelineData?.pipeline_by_currency ?? {}}
        forecastByCurrency={pipelineData?.forecast_by_currency ?? {}}
        pipelineId={dealPipeline}
        setPipelineId={(value) => { setDealPipeline(value); setDealStage(""); setDealOwner(""); setDealPage(1); }}
        api={api}
        errHandler={err} stageFilter={dealStage} ownerFilter={dealOwner} setStageFilter={setDealStage} setOwnerFilter={setDealOwner} metrics={pipelineData?.metrics} page={dealPage} total={dealsData?.total ?? 0} setPage={setDealPage}
      />}

      {showPipelineManager && <PipelineManager pipelines={pipelinesData?.pipelines ?? []} onClose={() => setShowPipelineManager(false)} onChanged={() => { qc.invalidateQueries({ queryKey: ["erp", "crm", "pipelines"] }); qc.invalidateQueries({ queryKey: ["erp", "crm", "pipeline"] }); qc.invalidateQueries({ queryKey: ["erp", "crm", "overview"] }); }} errHandler={err} />}

      {view === "tasks" && <TaskOperationsView
        tasks={taskData?.tasks ?? []} loading={tasksLoading} onRetry={() => refetchTasks()}
        status={taskStatus} priority={taskPriority} overdue={taskOverdue}
        setStatus={setTaskStatus} setPriority={setTaskPriority} setOverdue={setTaskOverdue}
        contacts={taskContactsData?.contacts ?? rows} api={api} errHandler={err}
        onChanged={() => { qc.invalidateQueries({ queryKey: ["erp", "crm", "tasks"] }); qc.invalidateQueries({ queryKey: ["erp", "crm", "overview"] }); }}
      />}

      {view === "contacts" && <><Card bodyClass="p-3" title="筛选">
        <div className="flex flex-wrap items-end gap-2 text-sm">
          <div className="min-w-[200px] flex-1">
            <label className="mb-1 block text-xs text-dim">搜索（姓名 / 公司 / 邮箱）</label>
            <input className={inputCls} value={search}
              onChange={(e) => setSearch(e.target.value)} placeholder="输入关键字…" />
          </div>
          <div>
            <label className="mb-1 block text-xs text-dim">状态</label>
            <select className={selectCls} value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">全部</option>
              {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </div>
          <div>
            <label className="mb-1 block text-xs text-dim">分群</label>
            <select className={selectCls} value={segment} onChange={(e) => setSegment(e.target.value)}>
              <option value="">全部</option>
              {Object.entries(SEGMENT_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </div>
          <div><label className="mb-1 block text-xs text-dim">自定义属性</label><select className={selectCls} value={customFilterKey} onChange={(e) => { setCustomFilterKey(e.target.value); setCustomFilterValue(""); }}><option value="">不筛选</option>{(propertiesData?.properties ?? []).map((property) => <option key={property.key} value={property.key}>{property.name}</option>)}</select></div>
          {customFilterKey && <input className={inputCls} placeholder="属性值" value={customFilterValue} onChange={(e) => setCustomFilterValue(e.target.value)} />}
          <div><label className="mb-1 block text-xs text-dim">排序</label><select className={selectCls} value={contactSort?.field ?? ""} onChange={(e) => setContactSort(e.target.value ? { field: e.target.value, direction: contactSort?.direction ?? "asc" } : null)}><option value="">默认更新日期</option>{columnOptions.map((column) => <option key={column} value={column}>{CONTACT_COLUMN_LABELS[column] ?? propertiesData?.properties.find((p) => p.key === column)?.name ?? column}</option>)}</select></div>
          <select aria-label="排序方向" className={selectCls} value={contactSort?.direction ?? "asc"} disabled={!contactSort} onChange={(e) => setContactSort(contactSort ? { ...contactSort, direction: e.target.value as "asc" | "desc" } : null)}><option value="asc">升序</option><option value="desc">降序</option></select>
          <label className="flex items-center gap-1 pb-2"><input type="checkbox" checked={includeArchived} onChange={(e) => setIncludeArchived(e.target.checked)} /> 包含已归档</label>
          <Button variant="ghost" disabled={exportContacts.isPending} onClick={() => exportContacts.mutate()}>导出 CSV</Button>
          <input ref={importInput} type="file" accept=".csv,text/csv" className="hidden" onChange={(e) => { const file = e.target.files?.[0] ?? null; setImportFile(file); setImportPreview(null); }} />
          <Button variant="ghost" onClick={() => importInput.current?.click()}>选择 CSV 导入</Button>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-3 border-t border-border pt-3 text-xs text-dim"><span>显示列：</span>{columnOptions.map((column) => <label key={column} className="flex items-center gap-1"><input type="checkbox" checked={visibleColumns.includes(column)} onChange={(e) => setVisibleColumns((prev) => e.target.checked ? [...prev, column] : prev.filter((x) => x !== column))} />{CONTACT_COLUMN_LABELS[column] ?? propertiesData?.properties.find((p) => p.key === column)?.name ?? column}</label>)}</div>
        <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-border pt-3 text-sm"><select className={selectCls} value={selectedViewId} onChange={(e) => applyView(e.target.value)}><option value="">保存的视图</option>{(viewsData?.views ?? []).map((saved) => <option key={saved.id} value={saved.id}>{saved.name}</option>)}</select><Button variant="ghost" onClick={() => { const name = prompt("视图名称"); if (name?.trim()) saveView.mutate(name.trim()); }}>保存当前筛选为视图</Button>{selectedViewId && <Button variant="ghost" className="!text-err" onClick={() => { if (confirm("删除此保存视图？")) deleteView.mutate(selectedViewId); }}>删除视图</Button>}</div>
      </Card>

      {selectedContacts.size > 0 && <Card bodyClass="p-3" title={`已选 ${selectedContacts.size} 位（最多 100 位）`}>
        <div className="flex flex-wrap items-end gap-2 text-sm">
          <input className={inputCls} placeholder="批量负责人 ID（留空不变）" value={bulkOwner} onChange={(e) => setBulkOwner(e.target.value)} />
          <select className={selectCls} value={bulkLifecycle} onChange={(e) => setBulkLifecycle(e.target.value)}><option value="">生命周期（不变）</option>{["lead", "marketing_qualified", "sales_qualified", "customer", "evangelist"].map((x) => <option key={x}>{x}</option>)}</select>
          <select className={selectCls} value={bulkTagOperation} onChange={(e) => setBulkTagOperation(e.target.value as "add" | "remove" | "replace")}><option value="add">添加标签</option><option value="remove">移除标签</option><option value="replace">替换标签</option></select>
          <input className={inputCls} placeholder={bulkTagOperation === "replace" ? "标签（逗号分隔；可清空）" : "标签（逗号分隔）"} value={bulkTags} onChange={(e) => setBulkTags(e.target.value)} />
          <Button variant="primary" disabled={bulkUpdate.isPending || (!bulkOwner && !bulkLifecycle && !bulkTags && bulkTagOperation !== "replace")} onClick={() => bulkUpdate.mutate()}>应用批量更新</Button>
          <Button variant="ghost" onClick={() => { setSelectedContacts(new Set()); setBulkTagOperation("add"); }}>取消选择</Button>
        </div>
      </Card>}

      {importFile && <Modal open onClose={() => { setImportFile(null); setImportPreview(null); if (importInput.current) importInput.current.value = ""; }} title="导入联系人 CSV" width="max-w-lg">
        <div className="space-y-3 text-sm">
          <p className="text-dim">文件：{importFile.name} · {(importFile.size / 1024).toFixed(1)} KB（UTF-8，按规范化邮箱幂等更新）</p>
          <div className="flex justify-end gap-2"><Button variant="ghost" disabled={importContacts.isPending} onClick={() => importContacts.mutate({ dryRun: true })}>预览校验</Button>{importPreview && <Button variant="primary" disabled={importContacts.isPending || importPreview.valid_rows === 0} onClick={() => { if (confirm(`确认导入 ${importPreview.valid_rows} 行有效数据？`)) importContacts.mutate({ dryRun: false }); }}>确认导入</Button>}</div>
          {importContacts.isPending && <p className="text-dim">正在校验…</p>}
          {importPreview && <div className="rounded-lg border border-border bg-surface p-3"><div className="grid grid-cols-2 gap-2"><span>总行数：{importPreview.total_rows}</span><span>有效：{importPreview.valid_rows}</span><span>新增：{importPreview.would_create}</span><span>更新：{importPreview.would_update}</span><span className={importPreview.invalid_rows ? "text-err" : ""}>错误：{importPreview.invalid_rows}</span></div>{importPreview.errors.length > 0 && <div className="mt-2 max-h-36 overflow-y-auto text-xs text-err">{importPreview.errors.map((item) => <div key={item.row}>第 {item.row} 行：{item.errors.join("；")}</div>)}{importPreview.errors_truncated && <div>其余错误已省略。</div>}</div>}</div>}
          <p className="text-xs text-dim">必填列：email。支持 name、company、phone、country、status、lifecycle_stage、owner_id、tags 等联系人字段。</p>
        </div>
      </Modal>}

      <Card bodyClass="p-0" title={`联系人（${data?.total ?? 0}）`}>
        <Table<CrmContact>
          rowKey={(c) => c.id}
          loading={isLoading}
          error={isError ? "联系人加载失败" : null}
          onRetry={() => refetch()}
          empty="暂无客户，点击「新建客户」开始建立档案"
          onRowClick={(c) => setSelectedId(c.id)}
          cols={[
            { key: "select", label: <input type="checkbox" aria-label="全选当前筛选结果" checked={rows.length > 0 && rows.every((c: CrmContact) => selectedContacts.has(c.id))} onChange={(e) => setSelectedContacts((prev) => { const next = new Set(prev); rows.forEach((c: CrmContact) => e.target.checked ? next.add(c.id) : next.delete(c.id)); return next; })} onClick={(e) => e.stopPropagation()} />, render: (c: CrmContact) => <input type="checkbox" aria-label={`选择 ${c.name || c.email}`} checked={selectedContacts.has(c.id)} onChange={(e) => setSelectedContacts((prev) => { const next = new Set(prev); e.target.checked ? next.add(c.id) : next.delete(c.id); return next; })} onClick={(e) => e.stopPropagation()} /> },
            { key: "name", label: "姓名 / 公司", render: (c: CrmContact) => (
              <div>
                <div className="font-medium">{c.name || "—"}</div>
                <div className="text-xs text-dim">{c.company || "—"}</div>
              </div>
            ) },
            { key: "email", label: "邮箱", render: (c: CrmContact) => <span className="font-mono text-xs">{c.email || "—"}</span> },
            { key: "phone", label: "电话", render: (c: CrmContact) => c.phone || <span className="text-dim">—</span> },
            { key: "country", label: "国家 / 语言", render: (c: CrmContact) => `${c.country || "—"} · ${c.language || "en"}` },
            { key: "segment", label: "分群", render: (c: CrmContact) => c.segment ? <Badge tone={SEGMENT_TONE[c.segment] ?? "neutral"}>{segmentLabel(c.segment)}</Badge> : <span className="text-dim">—</span> },
            { key: "status", label: "状态", render: (c: CrmContact) => <Badge tone={STATUS_TONE[c.status] ?? "neutral"}>{statusLabel(c.status)}</Badge> },
            { key: "lifecycle_stage", label: "生命周期", render: (c: CrmContact) => c.lifecycle_stage || "lead" },
            { key: "owner_id", label: "负责人", render: (c: CrmContact) => c.owner_id || <span className="text-dim">—</span> },
            { key: "tags", label: "标签", render: (c: CrmContact) => c.tags?.join(", ") || <span className="text-dim">—</span> },
            { key: "health_score", label: "健康分", render: (c: CrmContact) => <Badge tone={healthTone(c.health_score)}>{c.health_score}</Badge> },
            { key: "order_count", label: "订单数", render: (c: CrmContact) => c.order_count },
            { key: "lifetime_value_cents", label: "LTV", render: (c: CrmContact) => c.lifetime_value_cents ? fmtMoney(c.lifetime_value_cents, c.currency) : <span className="text-dim">—</span> },
            { key: "last_order_at", label: "最近下单", render: (c: CrmContact) => c.last_order_at ? fmtTime(c.last_order_at) : <span className="text-dim">—</span> },
            ...(propertiesData?.properties ?? []).map((property) => ({ key: property.key, label: property.name, render: (c: CrmContact) => c.custom_fields?.[property.key] == null ? <span className="text-dim">—</span> : String(c.custom_fields[property.key]) })),
            { key: "actions", label: "操作", action: true, render: (c: CrmContact) => c.merged_into_id ? <span className="text-xs text-dim">已合并</span> : c.archived_at ? <Button variant="ghost" disabled={restoreContact.isPending} onClick={(e) => { e.stopPropagation(); restoreContact.mutate(c.id); }}>恢复</Button> : <span className="text-dim">—</span> },
          ].filter((column) => column.key === "select" || column.key === "actions" || visibleColumns.includes(column.key))}
          rows={rows}
        />
        <div className="flex items-center justify-end gap-2 p-3 text-xs"><Button variant="ghost" disabled={contactPage <= 1} onClick={()=>setContactPage((p)=>p-1)}>上一页</Button><span className="text-dim">第 {contactPage} 页</span><Button variant="ghost" disabled={contactPage * 100 >= (data?.total ?? 0)} onClick={()=>setContactPage((p)=>p+1)}>下一页</Button></div>
      </Card>

      {showForm && (
        <ContactForm
          onClose={() => setShowForm(false)}
          onSaved={() => { setShowForm(false); invalidateList(); }}
          errHandler={err}
        />
      )}
      {selectedId && (
        <ContactDetail
          contactId={selectedId}
          onClose={() => setSelectedId(null)}
          onChanged={() => invalidateList()}
          errHandler={err}
        />
      )}
      </>}
      {showAccountForm && <AccountForm
        onClose={() => setShowAccountForm(false)}
        onSaved={() => {
          setShowAccountForm(false);
          qc.invalidateQueries({queryKey:["erp","crm","accounts"]});
        }}
        errHandler={err}
      />}
      {showDealForm && <DealForm
        accounts={accountsData?.accounts ?? []}
        contacts={rows}
        pipelines={pipelinesData?.pipelines ?? []}
        onClose={() => setShowDealForm(false)}
        onSaved={() => {
          setShowDealForm(false);
          qc.invalidateQueries({queryKey:["erp","crm","deals"]});
          qc.invalidateQueries({queryKey:["erp","crm","pipeline"]});
        }}
        errHandler={err}
      />}
      {showTaskForm && <TaskForm
        contacts={taskContactsData?.contacts ?? rows} api={api}
        onClose={() => setShowTaskForm(false)}
        onSaved={() => { setShowTaskForm(false); qc.invalidateQueries({ queryKey: ["erp", "crm", "tasks"] }); qc.invalidateQueries({ queryKey: ["erp", "crm", "overview"] }); toast.ok("任务已创建"); }}
        errHandler={err}
      />}
      {selectedAccount && <AccountDetail accountId={selectedAccount} onClose={()=>setSelectedAccount(null)} />}
      {showPropertyManager && <PropertyManager properties={allPropertiesData?.properties ?? propertiesData?.properties ?? []} api={api} onClose={() => setShowPropertyManager(false)} onChanged={() => { qc.invalidateQueries({ queryKey: ["erp", "crm", "properties"] }); }} errHandler={err} />}
    </div>
  );
}

function PropertyManager({ properties, api, onClose, onChanged, errHandler }: {
  properties: CrmPropertyDefinition[]; api: any; onClose: () => void;
  onChanged: () => void; errHandler: (e: unknown, fallback: string) => void;
}) {
  const [editing, setEditing] = useState<CrmPropertyDefinition | null | undefined>(undefined);
  const remove = useMutation({
    mutationFn: (property: CrmPropertyDefinition) => erpApi(api).deleteCrmProperty(property.id),
    onSuccess: () => { onChanged(); }, onError: (e) => errHandler(e, "删除属性失败"),
  });
  return <>
    <Modal open onClose={onClose} title="联系人自定义属性" width="max-w-2xl">
      <div className="space-y-3 text-sm">
        <div className="flex justify-end"><Button variant="primary" onClick={() => setEditing(null)}>新建属性</Button></div>
        {properties.length === 0 ? <p className="py-5 text-center text-dim">暂无属性</p> : <div className="divide-y divide-border rounded-lg border border-border">{properties.map((property) => <div key={property.id} className="flex items-center gap-3 px-3 py-2"><div className="min-w-0 flex-1"><div className="font-medium">{property.name} <span className="text-xs text-dim">({property.key})</span></div><div className="text-xs text-dim">{property.type}{property.required ? " · 必填" : ""}{property.status === "archived" ? " · 已归档" : ""}</div></div><Button variant="ghost" onClick={() => setEditing(property)}>编辑</Button><Button variant="ghost" className="!text-err" disabled={remove.isPending} onClick={() => { if (confirm(`删除属性「${property.name}」？如已被联系人或视图引用，服务端会拒绝删除。`)) remove.mutate(property); }}>删除</Button></div>)}</div>}
        <p className="text-xs text-dim">key 只能使用小写字母、数字、下划线且不可重复；已被联系人或保存视图引用的属性请先归档。</p>
      </div>
    </Modal>
    {editing !== undefined && <PropertyEditor property={editing ?? undefined} api={api} onClose={() => setEditing(undefined)} onSaved={() => { setEditing(undefined); onChanged(); }} errHandler={errHandler} />}
  </>;
}

function PropertyEditor({ property, api, onClose, onSaved, errHandler }: {
  property?: CrmPropertyDefinition; api: any; onClose: () => void;
  onSaved: () => void; errHandler: (e: unknown, fallback: string) => void;
}) {
  const [key, setKey] = useState(property?.key ?? "");
  const [name, setName] = useState(property?.name ?? "");
  const [type, setType] = useState<CrmPropertyDefinitionIn["type"]>(property?.type ?? "text");
  const [options, setOptions] = useState((property?.options ?? []).join(", "));
  const [required, setRequired] = useState(property?.required ?? false);
  const [status, setStatus] = useState<CrmPropertyDefinition["status"]>(property?.status ?? "active");
  const [sort, setSort] = useState(String(property?.sort ?? 0));
  const save = useMutation({
    mutationFn: () => {
      const body: CrmPropertyDefinitionIn = { key: key.trim(), name: name.trim(), type, options: type === "select" ? options.split(",").map((item) => item.trim()).filter(Boolean) : [], required, status, sort: Math.max(0, Number(sort) || 0) };
      return property ? erpApi(api).updateCrmProperty(property.id, body) : erpApi(api).createCrmProperty(body);
    }, onSuccess: onSaved, onError: (e) => errHandler(e, "保存属性失败"),
  });
  return <Modal open onClose={onClose} title={property ? "编辑自定义属性" : "新建自定义属性"} width="max-w-md">
    <div className="grid grid-cols-2 gap-2 text-sm">
      <input className={`${inputCls} col-span-2`} placeholder="显示名称" value={name} onChange={(e) => setName(e.target.value)} />
      <input className={inputCls} placeholder="key，例如 industry" value={key} disabled={Boolean(property)} onChange={(e) => setKey(e.target.value.toLowerCase())} />
      <select className={selectCls} value={type} onChange={(e) => setType(e.target.value as CrmPropertyDefinitionIn["type"])}><option value="text">文本</option><option value="number">数字</option><option value="date">日期</option><option value="boolean">布尔</option><option value="select">单选</option></select>
      {type === "select" && <input className={`${inputCls} col-span-2`} placeholder="选项（逗号分隔）" value={options} onChange={(e) => setOptions(e.target.value)} />}
      <label className="flex items-center gap-2"><input type="checkbox" checked={required} onChange={(e) => setRequired(e.target.checked)} /> 必填</label>
      <input className={inputCls} type="number" min="0" placeholder="排序" value={sort} onChange={(e) => setSort(e.target.value)} />
      <select className={`${selectCls} col-span-2`} value={status} onChange={(e) => setStatus(e.target.value as CrmPropertyDefinition["status"])}><option value="active">启用</option><option value="archived">归档</option></select>
    </div>
    <div className="mt-3 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>取消</Button><Button variant="primary" disabled={!key.trim() || !name.trim() || save.isPending} onClick={() => save.mutate()}>保存</Button></div>
  </Modal>;
}

function TaskOperationsView({
  tasks, loading, onRetry, status, priority, overdue, setStatus, setPriority,
  setOverdue, contacts, api, errHandler, onChanged,
}: {
  tasks: CrmTask[]; loading: boolean; onRetry: () => void;
  status: string; priority: string; overdue: boolean;
  setStatus: (v: string) => void; setPriority: (v: string) => void;
  setOverdue: (v: boolean) => void; contacts: CrmContact[]; api: any;
  errHandler: (e: unknown, fallback: string) => void; onChanged: () => void;
}) {
  const [editing, setEditing] = useState<CrmTask | null>(null);
  const [selectedTasks, setSelectedTasks] = useState<Set<string>>(new Set());
  const toggle = useMutation({
    mutationFn: (task: CrmTask) => erpApi(api).updateTask(task.id, { done: !task.done }),
    onSuccess: onChanged, onError: (e) => errHandler(e, "任务状态更新失败"),
  });
  const bulk = useMutation({
    mutationFn: (done: boolean) => erpApi(api).bulkUpdateCrmTasks({ task_ids: Array.from(selectedTasks), done }),
    onSuccess: () => { setSelectedTasks(new Set()); onChanged(); }, onError: (e) => errHandler(e, "批量更新任务失败"),
  });
  const archive = useMutation({
    mutationFn: (task: CrmTask) => task.archived_at ? erpApi(api).restoreCrmTask(task.id) : erpApi(api).archiveCrmTask(task.id),
    onSuccess: onChanged, onError: (e) => errHandler(e, "任务归档操作失败"),
  });
  return <div className="space-y-3">
    <Card bodyClass="p-3" title="任务筛选">
      <div className="flex flex-wrap items-end gap-2 text-sm">
        <div><label className="mb-1 block text-xs text-dim">完成状态</label><select className={selectCls} value={status} onChange={(e) => setStatus(e.target.value)}><option value="">全部</option><option value="open">未完成</option><option value="done">已完成</option></select></div>
        <div><label className="mb-1 block text-xs text-dim">优先级</label><select className={selectCls} value={priority} onChange={(e) => setPriority(e.target.value)}><option value="">全部</option><option value="high">高</option><option value="normal">普通</option><option value="low">低</option></select></div>
        <label className="flex items-center gap-2 pb-2"><input type="checkbox" checked={overdue} onChange={(e) => setOverdue(e.target.checked)} /> 仅看逾期</label>
        <Button variant="ghost" onClick={onRetry}>刷新</Button>
        {selectedTasks.size > 0 && <><span className="pb-2 text-xs text-dim">已选 {selectedTasks.size}/100</span><Button variant="ghost" disabled={bulk.isPending} onClick={() => bulk.mutate(true)}>批量完成</Button><Button variant="ghost" disabled={bulk.isPending} onClick={() => bulk.mutate(false)}>批量重开</Button></>}
      </div>
    </Card>
    <Card bodyClass="p-0" title={`任务（${tasks.length}）`}>
      <Table<CrmTask> rowKey={(t) => t.id} loading={loading} onRetry={onRetry} empty="暂无任务" cols={[
        { key: "select", label: <input type="checkbox" aria-label="全选当前任务" checked={tasks.length > 0 && tasks.slice(0, 100).every((t) => selectedTasks.has(t.id))} onChange={(e) => setSelectedTasks(() => e.target.checked ? new Set(tasks.slice(0, 100).map((t) => t.id)) : new Set())} />, render: (t) => <input type="checkbox" aria-label={`选择任务 ${t.note || t.task_type}`} disabled={selectedTasks.size >= 100 && !selectedTasks.has(t.id)} checked={selectedTasks.has(t.id)} onChange={(e) => setSelectedTasks((prev) => { const next = new Set(prev); e.target.checked ? next.add(t.id) : next.delete(t.id); return next; })} /> },
        { key: "contact", label: "联系人", render: (t) => <div><div className="font-medium">{t.contact_name || "—"}</div><div className="text-xs text-dim">{t.contact_email || ""}</div></div> },
        { key: "task", label: "任务", render: (t) => <div><div>{t.note || t.task_type}</div><div className="text-xs text-dim">{t.task_type}</div></div> },
        { key: "priority", label: "优先级", render: (t) => <Badge tone={PRIORITY_TONE[t.priority] ?? "neutral"}>{t.priority}</Badge> },
        { key: "due", label: "截止时间", render: (t) => t.due_at ? <span className={t.overdue ? "text-err" : ""}>{fmtTime(t.due_at)}{t.overdue ? " · 逾期" : ""}</span> : <span className="text-dim">—</span> },
        { key: "status", label: "状态", render: (t) => <Badge tone={t.done ? "accent" : "neutral"}>{t.done ? "已完成" : "未完成"}</Badge> },
        { key: "actions", label: "操作", action: true, render: (t) => <div className="flex gap-1"><Button variant="ghost" disabled={toggle.isPending} onClick={() => toggle.mutate(t)}>{t.done ? "重开" : "完成"}</Button><Button variant="ghost" onClick={() => setEditing(t)}>编辑</Button><Button variant="ghost" disabled={archive.isPending} onClick={() => archive.mutate(t)}>{t.archived_at ? "恢复" : "归档"}</Button></div> },
      ]} rows={tasks} />
    </Card>
    {editing && <TaskForm task={editing} contacts={contacts} api={api} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); onChanged(); }} errHandler={errHandler} />}
  </div>;
}

function TaskForm({ task, contacts, api, onClose, onSaved, errHandler }: {
  task?: CrmTask; contacts: CrmContact[]; api: any; onClose: () => void; onSaved: () => void;
  errHandler: (e: unknown, fallback: string) => void;
}) {
  const [contactId, setContactId] = useState(task?.contact_id ?? contacts[0]?.id ?? "");
  const [taskType, setTaskType] = useState(task?.task_type ?? "follow_up");
  const [priority, setPriority] = useState(task?.priority ?? "normal");
  const [dueAt, setDueAt] = useState(task?.due_at?.slice(0, 16) ?? "");
  const [note, setNote] = useState(task?.note ?? "");
  const save = useMutation({
    mutationFn: () => task ? erpApi(api).updateTask(task.id, { contact_id: contactId, task_type: taskType, priority, due_at: dueAt || null, note }) : erpApi(api).createTask({ contact_id: contactId, task_type: taskType, priority, due_at: dueAt || null, note }),
    onSuccess: onSaved, onError: (e) => errHandler(e, "保存任务失败"),
  });
  return <Modal open onClose={onClose} title={task ? "编辑任务" : "新建任务"} width="max-w-md">
    <div className="grid grid-cols-2 gap-2 text-sm">
      <select className={`${selectCls} col-span-2`} value={contactId} onChange={(e) => setContactId(e.target.value)}><option value="">选择联系人</option>{contacts.map((c) => <option key={c.id} value={c.id}>{c.name || c.email}</option>)}</select>
      <input className={inputCls} placeholder="任务类型" value={taskType} onChange={(e) => setTaskType(e.target.value)} />
      <select className={selectCls} value={priority} onChange={(e) => setPriority(e.target.value)}><option value="high">高</option><option value="normal">普通</option><option value="low">低</option></select>
      <input className={`${inputCls} col-span-2`} type="datetime-local" value={dueAt} onChange={(e) => setDueAt(e.target.value)} />
      <textarea className={`${inputCls} col-span-2`} rows={3} placeholder="任务备注" value={note} onChange={(e) => setNote(e.target.value)} />
    </div>
    <div className="mt-3 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>取消</Button><Button variant="primary" disabled={!contactId || save.isPending} onClick={() => save.mutate()}>保存</Button></div>
  </Modal>;
}

function AccountForm({ account, onClose, onSaved, errHandler }: { account?: CrmAccount; onClose: () => void; onSaved: () => void; errHandler: (e: unknown, fallback: string) => void }) {
  const { api } = useAuth();
  const [name,setName]=useState(account?.name ?? ""); const [domain,setDomain]=useState(account?.domain ?? ""); const [industry,setIndustry]=useState(account?.industry ?? ""); const [country,setCountry]=useState(account?.country ?? ""); const [ownerId,setOwnerId]=useState(account?.owner_id ?? ""); const [note,setNote]=useState(account?.note ?? "");
  const body = {name,domain,industry,country,owner_id:ownerId,note};
  const save=useMutation({mutationFn:()=>account ? erpApi(api).updateCrmAccount(account.id,body) : erpApi(api).createCrmAccount(body),onSuccess:onSaved,onError:e=>errHandler(e,"保存账户失败")});
  return <Modal open onClose={onClose} title={account ? "编辑账户" : "新建账户"} width="max-w-md"><div className="grid grid-cols-2 gap-2 text-sm"><input className={`${inputCls} col-span-2`} placeholder="公司名称" value={name} onChange={e=>setName(e.target.value)}/><input className={inputCls} placeholder="域名" value={domain} onChange={e=>setDomain(e.target.value)}/><input className={inputCls} placeholder="行业" value={industry} onChange={e=>setIndustry(e.target.value)}/><input className={inputCls} placeholder="国家" value={country} onChange={e=>setCountry(e.target.value)}/><input className={inputCls} placeholder="负责人 ID" value={ownerId} onChange={e=>setOwnerId(e.target.value)}/><textarea className={`${inputCls} col-span-2`} rows={2} placeholder="备注" value={note} onChange={e=>setNote(e.target.value)}/></div><div className="mt-3 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>取消</Button><Button variant="primary" disabled={!name||save.isPending} onClick={()=>save.mutate()}>{account ? "保存" : "创建"}</Button></div></Modal>;
}

function AccountDetail({ accountId, onClose }: { accountId: string; onClose: () => void }) {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [contactsPage, setContactsPage] = useState(1);
  const [dealsPage, setDealsPage] = useState(1);
  const { data, isLoading } = useQuery({
    queryKey: ["erp", "crm", "account", accountId, contactsPage, dealsPage],
    queryFn: () => erpApi(api).crmAccount(accountId, {
      contacts_page: contactsPage, contacts_page_size: 50,
      deals_page: dealsPage, deals_page_size: 50,
    }),
  });
  return <>{<Modal open onClose={onClose} title={data?.account.name || "账户详情"} width="max-w-2xl">
    {isLoading || !data ? <div className="py-8 text-center text-dim">加载中…</div> : <div className="space-y-3 text-sm">
      <div className="flex justify-end"><Button variant="ghost" onClick={() => setEditing(true)}>编辑账户</Button></div>
      <div className="grid grid-cols-3 gap-2"><span>域名：{data.account.domain || "—"}</span><span>行业：{data.account.industry || "—"}</span><span>负责人：{data.account.owner_id || "—"}</span></div>
      <Card bodyClass="p-0" title={`联系人（${data.contacts_total}）`}>
        <Table<CrmContact> rowKey={(c) => c.id} empty="暂无联系人" cols={[{ key: "name", label: "姓名", render: (c) => c.name || c.email }, { key: "email", label: "邮箱", render: (c) => c.email || "—" }, { key: "stage", label: "生命周期", render: (c) => c.lifecycle_stage }]} rows={data.contacts} />
        <div className="flex items-center justify-end gap-2 p-2 text-xs"><Button variant="ghost" disabled={contactsPage <= 1} onClick={() => setContactsPage((p) => p - 1)}>上一页</Button><span className="text-dim">第 {contactsPage} 页</span><Button variant="ghost" disabled={contactsPage * 50 >= data.contacts_total} onClick={() => setContactsPage((p) => p + 1)}>下一页</Button></div>
      </Card>
      <Card bodyClass="p-0" title={`商机（${data.deals_total}）`}>
        <Table<CrmDeal> rowKey={(d) => d.id} empty="暂无商机" cols={[{ key: "name", label: "商机", render: (d) => d.name }, { key: "stage", label: "阶段", render: (d) => d.stage }, { key: "amount", label: "金额", render: (d) => fmtMoney(d.amount_cents, d.currency) }]} rows={data.deals} />
        <div className="flex items-center justify-end gap-2 p-2 text-xs"><Button variant="ghost" disabled={dealsPage <= 1} onClick={() => setDealsPage((p) => p - 1)}>上一页</Button><span className="text-dim">第 {dealsPage} 页</span><Button variant="ghost" disabled={dealsPage * 50 >= data.deals_total} onClick={() => setDealsPage((p) => p + 1)}>下一页</Button></div>
      </Card>
    </div>}
  </Modal>}{editing && data && <AccountForm account={data.account} onClose={() => setEditing(false)} onSaved={() => { setEditing(false); qc.invalidateQueries({ queryKey: ["erp", "crm", "account", accountId] }); qc.invalidateQueries({ queryKey: ["erp", "crm", "accounts"] }); toast.ok("账户已更新"); }} errHandler={(e, f) => toast.err(e instanceof ApiClientError ? e.message : f)} />}</>;
}

function DealForm({ deal, accounts, contacts, pipelines, onClose, onSaved, errHandler }: { deal?: CrmDeal; accounts: CrmAccount[]; contacts: CrmContact[]; pipelines: CrmPipeline[]; onClose: () => void; onSaved: () => void; errHandler: (e: unknown, fallback: string) => void }) {
  const { api } = useAuth();
  const initialPipeline = pipelines.find((p) => p.id === deal?.pipeline_id) ?? pipelines.find((p) => p.is_default) ?? pipelines[0];
  const [name, setName] = useState(deal?.name ?? ""); const [accountId, setAccountId] = useState(deal?.account_id ?? ""); const [contactId, setContactId] = useState(deal?.contact_id ?? ""); const [pipelineId, setPipelineId] = useState(deal?.pipeline_id ?? initialPipeline?.id ?? ""); const [stage, setStage] = useState(deal?.stage ?? initialPipeline?.stages?.[0]?.key ?? "qualification"); const [amount, setAmount] = useState(String((deal?.amount_cents ?? 0) / 100)); const [currency, setCurrency] = useState(deal?.currency ?? "USD"); const [probability, setProbability] = useState(String((deal?.probability_bps ?? 1000) / 100)); const [forecast, setForecast] = useState(deal?.forecast_category ?? "pipeline"); const [outcomeReason, setOutcomeReason] = useState(deal?.outcome_reason ?? ""); const [ownerId, setOwnerId] = useState(deal?.owner_id ?? ""); const [closeAt, setCloseAt] = useState(deal?.expected_close_at?.slice(0,16) ?? ""); const [note, setNote] = useState(deal?.note ?? "");
  const selectedPipeline = pipelines.find((p) => p.id === pipelineId) ?? initialPipeline;
  const stages = selectedPipeline?.stages ?? [];
  const selectedStage = stages.find((s) => s.key === stage);
  const stageClosedState = selectedStage?.closed_state ?? (stage === "closed_won" ? "won" : stage === "closed_lost" ? "lost" : "open");
  const stageIsClosed = selectedStage?.is_closed ?? stageClosedState !== "open";
  const applyStage = (next: CrmPipelineStage | undefined, key: string) => {
    setStage(key);
    if (next?.closed_state === "won") { setProbability("100"); setForecast("closed"); setOutcomeReason(""); }
    else if (next?.closed_state === "lost") { setProbability("0"); setForecast("omitted"); }
    else { setProbability(String((next?.probability_bps ?? 0) / 100)); setForecast(next?.forecast_category ?? "pipeline"); setOutcomeReason(""); }
  };
  const changePipeline = (id: string) => { setPipelineId(id); const nextPipeline = pipelines.find((p) => p.id === id); const next = nextPipeline?.stages?.[0]; if (next) applyStage(next, next.key); };
  const save = useMutation({
    mutationFn: () => (deal ? erpApi(api).updateCrmDeal(deal.id, {
      name, account_id: accountId, contact_id: contactId, pipeline_id: pipelineId, stage,
      amount_cents: Math.max(0, Math.round(Number(amount) * 100)), currency,
      probability_bps: Math.max(0, Math.min(10000, Math.round(Number(probability) * 100))),
      forecast_category: forecast, outcome_reason: outcomeReason, owner_id: ownerId, expected_close_at: closeAt || null, note,
    }) : erpApi(api).createCrmDeal({ name, account_id: accountId, contact_id: contactId, pipeline_id: pipelineId, stage, amount_cents: Math.max(0, Math.round(Number(amount) * 100)), currency, probability_bps: Math.max(0, Math.min(10000, Math.round(Number(probability) * 100))), forecast_category: forecast, outcome_reason: outcomeReason, owner_id: ownerId, expected_close_at: closeAt || null, note })),
    onSuccess: onSaved,
    onError: (e) => errHandler(e, "保存商机失败"),
  });
  return <Modal open onClose={onClose} title={deal ? "编辑商机" : "新建商机"} width="max-w-lg">
    <div className="grid grid-cols-2 gap-2 text-sm">
      <input className={`${inputCls} col-span-2`} placeholder="商机名称" value={name} onChange={(e) => setName(e.target.value)} />
      <select className={selectCls} value={accountId} onChange={(e) => setAccountId(e.target.value)}><option value="">账户（可选）</option>{accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
      <select className={selectCls} value={contactId} onChange={(e) => setContactId(e.target.value)}><option value="">联系人（可选）</option>{contacts.map((c) => <option key={c.id} value={c.id}>{c.name || c.email}</option>)}</select>
      <select className={selectCls} disabled={Boolean(deal && stageIsClosed)} value={pipelineId} onChange={(e) => changePipeline(e.target.value)}>{pipelines.map((p) => <option key={p.id} value={p.id}>{p.name}{p.is_default ? "（默认）" : ""}</option>)}</select>
      <select className={selectCls} disabled={Boolean(deal && stageIsClosed)} value={stage} onChange={(e) => applyStage(stages.find((s) => s.key === e.target.value), e.target.value)}>{stages.length ? stages.map((s) => <option key={s.key} value={s.key}>{s.name}</option>) : DEAL_STAGES.map((s) => <option key={s}>{s}</option>)}</select>
      <select className={selectCls} value={forecast} disabled={stageIsClosed} onChange={(e) => setForecast(e.target.value)}>{["pipeline", "best_case", "commit", "closed", "omitted"].map((s) => <option key={s}>{s}</option>)}</select>
      <div className="flex gap-1"><input className={inputCls} type="number" min="0" placeholder="金额" value={amount} onChange={(e) => setAmount(e.target.value)} /><input className={`${inputCls} w-20`} value={currency} onChange={(e) => setCurrency(e.target.value.toUpperCase())} /></div>
      <input className={inputCls} type="number" min="0" max="100" disabled={stageIsClosed} placeholder="概率 %" value={probability} onChange={(e) => setProbability(e.target.value)} />
      <input className={inputCls} placeholder="负责人 ID" value={ownerId} onChange={(e) => setOwnerId(e.target.value)} /><input className={inputCls} type="datetime-local" value={closeAt} onChange={(e) => setCloseAt(e.target.value)} />
      {stageClosedState === "lost" && <select className={`${selectCls} col-span-2`} value={outcomeReason} onChange={(e) => setOutcomeReason(e.target.value)}><option value="">选择丢单原因</option><option value="price">价格</option><option value="timing">时机</option><option value="competition">竞品</option><option value="no_budget">预算不足</option><option value="not_fit">需求不匹配</option><option value="other">其他</option></select>}
      <textarea className={`${inputCls} col-span-2`} rows={2} placeholder="备注" value={note} onChange={(e) => setNote(e.target.value)} />
    </div>
    <div className="mt-3 flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>取消</Button><Button variant="primary" disabled={!name || (stageClosedState === "lost" && !outcomeReason) || save.isPending} onClick={() => save.mutate()}>{deal ? "保存" : "创建"}</Button></div>
  </Modal>;
}

function PipelineManager({ pipelines, onClose, onChanged, errHandler }: { pipelines: CrmPipeline[]; onClose: () => void; onChanged: () => void; errHandler: (e: unknown, fallback: string) => void }) {
  const { api } = useAuth();
  const [name, setName] = useState("");
  const [selectedId, setSelectedId] = useState(pipelines[0]?.id ?? "");
  const [editingPipelineId, setEditingPipelineId] = useState("");
  const [pipelineEditName, setPipelineEditName] = useState("");
  const [pipelineEditOrder, setPipelineEditOrder] = useState("0");
  const [pipelineEditDefault, setPipelineEditDefault] = useState(false);
  const [stageKey, setStageKey] = useState("");
  const [stageName, setStageName] = useState("");
  const [stageProbability, setStageProbability] = useState("0");
  const [stageOrder, setStageOrder] = useState("10");
  const [stageForecast, setStageForecast] = useState("pipeline");
  const [stageClosedState, setStageClosedState] = useState<CrmPipelineStage["closed_state"]>("open");
  const [editingStageId, setEditingStageId] = useState("");
  const createPipeline = useMutation({ mutationFn: () => erpApi(api).createCrmPipeline({ name, is_default: pipelines.length === 0 }), onSuccess: () => { setName(""); onChanged(); }, onError: (e) => errHandler(e, "创建管道失败") });
  const updatePipeline = useMutation({ mutationFn: ({ id, body }: { id: string; body: { name: string; is_default: boolean; sort_order: number } }) => erpApi(api).updateCrmPipeline(id, body), onSuccess: () => { setEditingPipelineId(""); onChanged(); }, onError: (e) => errHandler(e, "更新管道失败") });
  const createStage = useMutation({ mutationFn: () => erpApi(api).createCrmPipelineStage(selectedId, { key: stageKey, name: stageName || stageKey, sort_order: Number(stageOrder) || 0, probability_bps: stageClosedState === "won" ? 10000 : stageClosedState === "lost" ? 0 : Math.max(0, Math.min(10000, Number(stageProbability) * 100)), forecast_category: stageClosedState === "won" ? "closed" : stageClosedState === "lost" ? "omitted" : stageForecast, is_closed: stageClosedState !== "open", closed_state: stageClosedState }), onSuccess: () => { setStageKey(""); setStageName(""); onChanged(); }, onError: (e) => errHandler(e, "创建阶段失败") });
  const updateStage = useMutation({ mutationFn: ({ pipelineId, stageId, key }: { pipelineId: string; stageId: string; key: string }) => erpApi(api).updateCrmPipelineStage(pipelineId, stageId, { key, name: stageName, sort_order: Number(stageOrder) || 0, probability_bps: stageClosedState === "won" ? 10000 : stageClosedState === "lost" ? 0 : Math.max(0, Math.min(10000, Number(stageProbability) * 100)), forecast_category: stageClosedState === "won" ? "closed" : stageClosedState === "lost" ? "omitted" : stageForecast, is_closed: stageClosedState !== "open", closed_state: stageClosedState }), onSuccess: () => { setEditingStageId(""); onChanged(); }, onError: (e) => errHandler(e, "更新阶段失败") });
  const deletePipeline = useMutation({ mutationFn: (id: string) => erpApi(api).deleteCrmPipeline(id), onSuccess: onChanged, onError: (e) => errHandler(e, "删除管道失败") });
  const deleteStage = useMutation({ mutationFn: ({ pipelineId, stageId }: { pipelineId: string; stageId: string }) => erpApi(api).deleteCrmPipelineStage(pipelineId, stageId), onSuccess: onChanged, onError: (e) => errHandler(e, "删除阶段失败") });
  const selected = pipelines.find((p) => p.id === selectedId);
  const startPipelineEdit = (pipeline: CrmPipeline) => { setSelectedId(pipeline.id); setEditingPipelineId(pipeline.id); setPipelineEditName(pipeline.name); setPipelineEditOrder(String(pipeline.sort_order)); setPipelineEditDefault(pipeline.is_default); };
  const startStageEdit = (stage: CrmPipelineStage) => { setEditingStageId(stage.id); setStageKey(stage.key); setStageName(stage.name); setStageProbability(String(stage.probability_bps / 100)); setStageOrder(String(stage.sort_order)); setStageForecast(stage.forecast_category); setStageClosedState(stage.closed_state); };
  const changeClosedState = (value: CrmPipelineStage["closed_state"]) => { setStageClosedState(value); if (value === "won") { setStageProbability("100"); setStageForecast("closed"); } else if (value === "lost") { setStageProbability("0"); setStageForecast("omitted"); } };
  const resetStageEditor = () => { setEditingStageId(""); setStageKey(""); setStageName(""); setStageProbability("0"); setStageOrder("10"); setStageForecast("pipeline"); setStageClosedState("open"); };
  return <Modal open onClose={onClose} title="销售管道与阶段" width="max-w-2xl">
    <div className="space-y-4 text-sm">
      <div className="flex gap-2"><input className={inputCls} placeholder="新管道名称" value={name} onChange={(e) => setName(e.target.value)} /><Button disabled={!name || createPipeline.isPending} onClick={() => createPipeline.mutate()}>新增管道</Button></div>
      <div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
        <div className="space-y-1">{pipelines.map((pipeline) => <div key={pipeline.id} className="flex items-center gap-1"><button className={`flex-1 rounded px-2 py-1 text-left ${selectedId === pipeline.id ? "bg-accent/10 text-accent" : "hover:bg-surface"}`} onClick={() => setSelectedId(pipeline.id)}>{pipeline.name}{pipeline.is_default ? " · 默认" : ""}</button><Button variant="ghost" onClick={() => startPipelineEdit(pipeline)}>编辑</Button>{!pipeline.is_default && <Button variant="ghost" onClick={() => { if (confirm(`删除管道「${pipeline.name}」？`)) deletePipeline.mutate(pipeline.id); }}>删除</Button>}</div>)}</div>
          {selected && <div className="space-y-2"><div className="font-medium">{selected.name} · 阶段顺序</div>{editingPipelineId === selected.id && <div className="grid grid-cols-2 gap-2 rounded border border-border p-2"><input className={inputCls} placeholder="管道名称" value={pipelineEditName} onChange={(e) => setPipelineEditName(e.target.value)} /><input className={inputCls} type="number" min="0" placeholder="排序" value={pipelineEditOrder} onChange={(e) => setPipelineEditOrder(e.target.value)} /><div className="col-span-2 flex items-center justify-between"><label className="flex items-center gap-2"><input type="checkbox" checked={pipelineEditDefault} disabled={selected.is_default} title={selected.is_default ? "请先将另一条管道设为默认" : undefined} onChange={(e) => setPipelineEditDefault(e.target.checked)} /> 设为默认</label><div className="flex gap-2"><Button variant="ghost" onClick={() => setEditingPipelineId("")}>取消</Button><Button disabled={!pipelineEditName.trim() || updatePipeline.isPending} onClick={() => updatePipeline.mutate({ id: selected.id, body: { name: pipelineEditName.trim(), is_default: pipelineEditDefault, sort_order: Number(pipelineEditOrder) || 0 } })}>保存管道</Button></div></div></div>}
          {selected.stages.map((stage) => <div key={stage.id} className="flex items-center justify-between rounded border border-border px-2 py-1"><span>{stage.sort_order}. {stage.name} · {Math.round(stage.probability_bps / 100)}%{stage.closed_state !== "open" ? ` · ${stage.closed_state}` : ""}</span><div className="flex gap-1"><Button variant="ghost" onClick={() => startStageEdit(stage)}>编辑</Button><Button variant="ghost" onClick={() => { if (confirm(`删除阶段「${stage.name}」？`)) deleteStage.mutate({ pipelineId: selected.id, stageId: stage.id }); }}>删除</Button></div></div>)}
          <div className="grid grid-cols-2 gap-2 border-t border-border pt-2"><input className={inputCls} placeholder="阶段 key" value={stageKey} disabled={Boolean(editingStageId)} onChange={(e) => setStageKey(e.target.value)} /><input className={inputCls} placeholder="显示名称" value={stageName} onChange={(e) => setStageName(e.target.value)} /><input className={inputCls} type="number" min="0" max="100" placeholder="默认概率 %" value={stageProbability} disabled={stageClosedState !== "open"} onChange={(e) => setStageProbability(e.target.value)} /><input className={inputCls} type="number" min="0" placeholder="顺序" value={stageOrder} onChange={(e) => setStageOrder(e.target.value)} /><select className={selectCls} value={stageForecast} disabled={stageClosedState !== "open"} onChange={(e) => setStageForecast(e.target.value)}>{["pipeline", "best_case", "commit", "closed", "omitted"].map((value) => <option key={value} value={value}>{value}</option>)}</select><select className={selectCls} value={stageClosedState} onChange={(e) => changeClosedState(e.target.value as CrmPipelineStage["closed_state"])}><option value="open">开放</option><option value="won">赢单关闭</option><option value="lost">丢单关闭</option></select></div><div className="flex gap-2"><Button variant="ghost" onClick={resetStageEditor}>{editingStageId ? "取消编辑" : "清空"}</Button><Button disabled={!stageKey || !stageName.trim() || createStage.isPending || updateStage.isPending} onClick={() => editingStageId ? updateStage.mutate({ pipelineId: selected.id, stageId: editingStageId, key: stageKey }) : createStage.mutate()}>{editingStageId ? "保存阶段" : "新增阶段"}</Button></div></div>}
      </div>
    </div>
  </Modal>;
}

function PipelineView({ deals, accounts, contacts, pipelines, pipeline, forecast, currencies, pipelineByCurrency, forecastByCurrency, pipelineId, setPipelineId, api, errHandler, stageFilter, ownerFilter, setStageFilter, setOwnerFilter, metrics, page, total, setPage }: { deals: CrmDeal[]; accounts: CrmAccount[]; contacts: CrmContact[]; pipelines: CrmPipeline[]; pipeline: Record<string, CrmPipelineBucket>; forecast: Record<string, CrmPipelineBucket>; currencies: string[]; pipelineByCurrency: Record<string, Record<string, CrmPipelineBucket>>; forecastByCurrency: Record<string, Record<string, CrmPipelineBucket>>; pipelineId: string; setPipelineId: (v: string) => void; api: any; errHandler:(e:unknown,fallback:string)=>void; stageFilter:string; ownerFilter:string; setStageFilter:(v:string)=>void; setOwnerFilter:(v:string)=>void; metrics?: { total_deals:number; won_deals:number; lost_deals:number; win_rate:number }; page: number; total: number; setPage: (v: number | ((page: number) => number))=>void }) {
  const qc = useQueryClient();
  const [history, setHistory] = useState<{id:string;pipeline_id:string;from_pipeline_id:string;to_pipeline_id:string;from_stage:string;to_stage:string;changed_by:string;created_at:string}[]|null>(null);
  const [dealName, setDealName] = useState("");
  const [lostDeal, setLostDeal] = useState<CrmDeal | null>(null);
  const [lostStage, setLostStage] = useState("closed_lost");
  const [lostReason, setLostReason] = useState("");
  const [editDeal, setEditDeal] = useState<CrmDeal | null>(null);
  const pipelineFor = (deal: CrmDeal) => pipelines.find((item) => item.id === deal.pipeline_id);
  const definitionFor = (deal: CrmDeal, stage: string) => pipelineFor(deal)?.stages.find((item) => item.key === stage);
  const closedStateFor = (deal: CrmDeal, stage = deal.stage) => definitionFor(deal, stage)?.closed_state ?? (stage === "closed_won" ? "won" : stage === "closed_lost" ? "lost" : "open");
  const stageOptionsFor = (deal: CrmDeal) => {
    const definitions = pipelineFor(deal)?.stages ?? [];
    return definitions.length ? definitions : DEAL_STAGES.map((key) => ({ id: key, pipeline_id: deal.pipeline_id, key, name: key, sort_order: 0, probability_bps: OPEN_STAGE_DEFAULTS[key]?.probability_bps ?? (key === "closed_won" ? 10000 : 0), forecast_category: key === "closed_won" ? "closed" : key === "closed_lost" ? "omitted" : "pipeline", is_closed: key === "closed_won" || key === "closed_lost", closed_state: key === "closed_won" ? "won" : key === "closed_lost" ? "lost" : "open", archived_at: null, created_at: "", updated_at: "" } satisfies CrmPipelineStage));
  };
  const move = useMutation({
    mutationFn: ({ deal, stage, reason = "" }: { deal: CrmDeal; stage: string; reason?: string }) => {
      const definition = definitionFor(deal, stage);
      const defaults = definition ?? OPEN_STAGE_DEFAULTS[stage] ?? { probability_bps: 0, forecast_category: "pipeline" };
      return erpApi(api).updateCrmDeal(deal.id, {
        name: deal.name, account_id: deal.account_id, contact_id: deal.contact_id,
        stage, amount_cents: deal.amount_cents, currency: deal.currency,
        expected_close_at: deal.expected_close_at, owner_id: deal.owner_id,
        note: deal.note, outcome_reason: reason,
        probability_bps: definition?.closed_state === "won" || stage === "closed_won" ? 10000 : definition?.closed_state === "lost" || stage === "closed_lost" ? 0 : defaults.probability_bps,
        forecast_category: definition?.closed_state === "won" || stage === "closed_won" ? "closed" : definition?.closed_state === "lost" || stage === "closed_lost" ? "omitted" : defaults.forecast_category,
      });
    },
    onSuccess: () => {
      setLostDeal(null); setLostStage("closed_lost"); setLostReason("");
      qc.invalidateQueries({ queryKey: ["erp", "crm", "deals"] });
      qc.invalidateQueries({ queryKey: ["erp", "crm", "pipeline"] });
    },
    onError: (e) => errHandler(e, "商机阶段更新失败"),
  });
  const reopen = useMutation({
    mutationFn: (deal: CrmDeal) => erpApi(api).reopenCrmDeal(deal.id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["erp", "crm", "deals"] }); qc.invalidateQueries({ queryKey: ["erp", "crm", "pipeline"] }); },
    onError: (e) => errHandler(e, "商机重开失败"),
  });
  const archive = useMutation({
    mutationFn: (deal: CrmDeal) => deal.archived_at ? erpApi(api).restoreCrmDeal(deal.id) : erpApi(api).archiveCrmDeal(deal.id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["erp", "crm", "deals"] }); qc.invalidateQueries({ queryKey: ["erp", "crm", "pipeline"] }); },
    onError: (e) => errHandler(e, "商机归档操作失败"),
  });
  const changeStage = (deal: CrmDeal, stage: string) => {
    if (stage === deal.stage) return;
    const definition = definitionFor(deal, stage);
    if (definition?.closed_state === "lost" || (!definition && stage === "closed_lost")) { setLostDeal(deal); setLostStage(stage); return; }
    move.mutate({ deal, stage });
  };
  const owners = Array.from(new Set(deals.map(d=>d.owner_id).filter(Boolean)));
  const stageDefinitions = pipelineId ? pipelines.find((p) => p.id === pipelineId)?.stages ?? [] : [];
  const stageOptions = Array.from(new Map(stageDefinitions.map((stage) => [stage.key, stage])).values());
  const visibleDeals = deals.filter(d=>(!stageFilter||d.stage===stageFilter)&&(!ownerFilter||d.owner_id===ownerFilter));
  const displayCurrencies = currencies.length > 0 ? currencies : ["USD"];
  return <div className="space-y-3">
    <div className="flex flex-wrap gap-2"><select className={selectCls} value={pipelineId} onChange={e=>setPipelineId(e.target.value)}><option value="">全部销售管道</option>{pipelines.map((item) => <option key={item.id} value={item.id}>{item.name}{item.is_default ? "（默认）" : ""}</option>)}</select><select className={selectCls} disabled={!pipelineId} title={!pipelineId ? "请先选择销售管道" : undefined} value={stageFilter} onChange={e=>setStageFilter(e.target.value)}><option value="">{pipelineId ? "全部阶段" : "请先选择管道"}</option>{stageOptions.map((stage) => <option key={stage.key} value={stage.key}>{stage.name}</option>)}</select><select className={selectCls} value={ownerFilter} onChange={e=>setOwnerFilter(e.target.value)}><option value="">全部负责人</option>{owners.map(s=><option key={s}>{s}</option>)}</select></div>
    <div className="grid grid-cols-3 gap-2"><Card bodyClass="p-2"><div className="text-xs text-dim">商机总数</div><div className="text-lg font-semibold">{metrics?.total_deals ?? deals.length}</div></Card><Card bodyClass="p-2"><div className="text-xs text-dim">赢单</div><div className="text-lg font-semibold text-accent">{metrics?.won_deals ?? 0}</div></Card><Card bodyClass="p-2"><div className="text-xs text-dim">赢单率</div><div className="text-lg font-semibold">{Math.round((metrics?.win_rate ?? 0) * 100)}%</div></Card></div>
    {displayCurrencies.map((currency) => {
      const currencyPipeline = pipelineByCurrency[currency] ?? (displayCurrencies.length === 1 ? pipeline : {});
      const safeCurrency = currency === "UNKNOWN" ? "USD" : currency;
      const stageCards = (Object.keys(currencyPipeline).length ? Object.keys(currencyPipeline) : (stageOptions.length ? stageOptions.map((stage) => stage.key) : [...DEAL_STAGES]));
      return <div key={currency} className="space-y-2"><h3 className="text-sm font-medium">销售管道 · {currency}</h3><div className="grid grid-cols-3 gap-2 md:grid-cols-6">{stageCards.map((s) => <Card key={s} bodyClass="p-2"><div className="text-xs text-dim">{stageOptions.find((stage) => stage.key === s)?.name ?? s}</div><div className="text-lg font-semibold">{currencyPipeline[s]?.count ?? 0}</div><div className="text-xs text-dim">总额 {fmtMoney(currencyPipeline[s]?.amount_cents ?? 0, safeCurrency)}</div><div className="text-xs text-accent">加权 {fmtMoney(currencyPipeline[s]?.weighted_amount_cents ?? 0, safeCurrency)}</div></Card>)}</div><Card bodyClass="p-3" title={`Forecast 汇总 · ${currency}`}><div className="flex flex-wrap gap-4 text-sm">{Object.entries(forecastByCurrency[currency] ?? (displayCurrencies.length === 1 ? forecast : {})).map(([k, v]) => <span key={k}><b>{k}</b>：{v.count} · {fmtMoney(v.weighted_amount_cents, safeCurrency)}</span>)}</div></Card></div>;
    })}
    <Card bodyClass="p-0" title={`商机列表（${total}）`}><Table<CrmDeal> rowKey={(d) => d.id} empty="暂无商机" cols={[{key:"name",label:"商机",render:d=><span className="font-medium">{d.name}</span>},{key:"stage",label:"阶段",render:d=>{const options=stageOptionsFor(d);return <select aria-label={`${d.name} 阶段`} className={selectCls} disabled={move.isPending || closedStateFor(d) !== "open"} value={d.stage} onChange={(e) => changeStage(d, e.target.value)}>{options.map((stage)=><option key={stage.key} value={stage.key}>{stage.name}</option>)}</select>}},{key:"forecast",label:"预测",render:d=>`${d.forecast_category} · ${Math.round(d.probability_bps/100)}%`},{key:"amount",label:"金额",render:d=>fmtMoney(d.amount_cents,d.currency)},{key:"owner",label:"负责人",render:d=>d.owner_id||"—"},{key:"edit",label:"编辑",render:d=><Button variant="ghost" onClick={()=>setEditDeal(d)}>编辑</Button>},{key:"reopen",label:"重开",render:d=>closedStateFor(d) !== "open"?<Button variant="ghost" disabled={reopen.isPending} onClick={()=>reopen.mutate(d)}>重开</Button>:<span className="text-dim">—</span>},{key:"archive",label:"归档",render:d=><Button variant="ghost" disabled={archive.isPending} onClick={()=>archive.mutate(d)}>{d.archived_at ? "恢复" : "归档"}</Button>},{key:"history",label:"历史",render:d=><Button variant="ghost" onClick={async()=>{try{const r=await erpApi(api).crmDealHistory(d.id);setHistory(r.history);setDealName(d.name)}catch(e){errHandler(e,"历史加载失败")}}}>查看</Button>}]} rows={visibleDeals}/><div className="flex items-center justify-end gap-2 p-3 text-xs"><Button variant="ghost" disabled={page <= 1} onClick={()=>setPage(page-1)}>上一页</Button><span className="text-dim">第 {page} 页</span><Button variant="ghost" disabled={page * 50 >= total} onClick={()=>setPage(page+1)}>下一页</Button></div></Card>
    {history && <Modal open onClose={() => setHistory(null)} title={`${dealName} · 阶段历史`}><div className="space-y-2 text-sm">{history.map((h) => { const fromPipeline = pipelines.find((item) => item.id === h.from_pipeline_id)?.name ?? h.from_pipeline_id; const toPipelineId = h.to_pipeline_id || h.pipeline_id; const toPipeline = pipelines.find((item) => item.id === toPipelineId)?.name ?? toPipelineId; const transition = h.from_stage ? `${fromPipeline || "原管道"} / ${h.from_stage} → ${toPipeline || "目标管道"} / ${h.to_stage}` : `新建 → ${toPipeline || "目标管道"} / ${h.to_stage}`; return <div key={h.id} className="flex justify-between gap-3 border-b border-border py-2"><span>{transition}</span><span className="shrink-0 text-dim">{fmtTime(h.created_at)}</span></div>; })}</div></Modal>}
    {lostDeal && <Modal open onClose={() => { setLostDeal(null); setLostReason(""); }} title={`${lostDeal.name} · 标记丢单`} width="max-w-md"><p className="mb-2 text-sm text-dim">选择丢单原因后才会关闭商机并写入阶段历史。</p><select className={selectCls} value={lostReason} onChange={(e) => setLostReason(e.target.value)}><option value="">选择丢单原因</option><option value="price">价格</option><option value="timing">时机</option><option value="competition">竞品</option><option value="no_budget">预算不足</option><option value="not_fit">需求不匹配</option><option value="other">其他</option></select><div className="mt-3 flex justify-end gap-2"><Button variant="ghost" onClick={() => setLostDeal(null)}>取消</Button><Button variant="primary" disabled={!lostReason || move.isPending} onClick={() => move.mutate({ deal: lostDeal, stage: lostStage, reason: lostReason })}>确认丢单</Button></div></Modal>}
    {editDeal && <DealForm
      deal={editDeal}
      accounts={accounts}
      contacts={contacts}
      pipelines={pipelines}
      onClose={() => setEditDeal(null)}
      onSaved={() => {
        setEditDeal(null);
        qc.invalidateQueries({ queryKey: ["erp", "crm", "deals"] });
        qc.invalidateQueries({ queryKey: ["erp", "crm", "pipeline"] });
      }}
      errHandler={errHandler}
    />}
  </div>;
}

function ContactForm({
  contact, onClose, onSaved, errHandler,
}: {
  contact?: CrmContact; onClose: () => void; onSaved: () => void;
  errHandler: (e: unknown, fallback: string) => void;
}) {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const { data: accountData } = useQuery({ queryKey: ["erp", "crm", "accounts"], queryFn: () => erpApi(api).crmAccounts() });
  const { data: propertyData } = useQuery({ queryKey: ["erp", "crm", "properties"], queryFn: () => erpApi(api).crmProperties("active") });
  const [name, setName] = useState(contact?.name ?? "");
  const [company, setCompany] = useState(contact?.company ?? "");
  const [email, setEmail] = useState(contact?.email ?? "");
  const [phone, setPhone] = useState(contact?.phone ?? "");
  const [country, setCountry] = useState(contact?.country ?? "");
  const [language, setLanguage] = useState(contact?.language || "en");
  const [currency, setCurrency] = useState(contact?.currency || "USD");
  const [status, setStatus] = useState(contact?.status || "lead");
  const [segment, setSegment] = useState(contact?.segment ?? "");
  const [tags, setTags] = useState((contact?.tags ?? []).join(", "));
  const [note, setNote] = useState(contact?.note ?? "");
  const [accountId, setAccountId] = useState(contact?.account_id ?? "");
  const [leadSource, setLeadSource] = useState(contact?.lead_source ?? "");
  const [ownerId, setOwnerId] = useState(contact?.owner_id ?? "");
  const [lifecycleStage, setLifecycleStage] = useState(contact?.lifecycle_stage ?? "lead");
  const [customFields, setCustomFields] = useState<Record<string, unknown>>(contact?.custom_fields ?? {});

  const save = useMutation({
    mutationFn: () => {
      const body: CrmContactIn = {
        name, company, email, phone, country, language, currency, status,
        segment, note, account_id: accountId, lead_source: leadSource,
        owner_id: ownerId, lifecycle_stage: lifecycleStage,
        custom_fields: customFields,
        tags: tags.split(",").map((t) => t.trim()).filter(Boolean),
      };
      return contact
        ? erpApi(api).updateCrmContact(contact.id, body)
        : erpApi(api).createCrmContact(body);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["erp", "crm", "contact", contact?.id] });
      toast.ok(contact ? "客户已更新" : "客户已创建");
      onSaved();
    },
    onError: (e) => errHandler(e, "保存失败"),
  });

  return (
    <Modal open onClose={onClose} title={contact ? "编辑客户" : "新建客户"} width="max-w-lg">
      <div className="grid grid-cols-2 gap-3 text-sm">
        <div>
          <label className="mb-1 block text-xs text-dim">姓名</label>
          <input className={inputCls} value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div>
          <label className="mb-1 block text-xs text-dim">公司</label>
          <input className={inputCls} value={company} onChange={(e) => setCompany(e.target.value)} />
        </div>
        <div>
          <label className="mb-1 block text-xs text-dim">关联账户</label>
          <select className={selectCls} value={accountId} onChange={(e) => setAccountId(e.target.value)}><option value="">未关联</option>{(accountData?.accounts ?? []).map((account) => <option key={account.id} value={account.id}>{account.name}</option>)}</select>
        </div>
        <div>
          <label className="mb-1 block text-xs text-dim">生命周期</label>
          <select className={selectCls} value={lifecycleStage} onChange={(e) => setLifecycleStage(e.target.value)}>{["lead", "marketing_qualified", "sales_qualified", "customer", "evangelist"].map((stage) => <option key={stage}>{stage}</option>)}</select>
        </div>
        <div>
          <label className="mb-1 block text-xs text-dim">线索来源</label>
          <input className={inputCls} value={leadSource} onChange={(e) => setLeadSource(e.target.value)} />
        </div>
        <div>
          <label className="mb-1 block text-xs text-dim">负责人 ID</label>
          <input className={inputCls} value={ownerId} onChange={(e) => setOwnerId(e.target.value)} />
        </div>
        <div>
          <label className="mb-1 block text-xs text-dim">邮箱</label>
          <input className={inputCls} value={email} onChange={(e) => setEmail(e.target.value)} />
        </div>
        <div>
          <label className="mb-1 block text-xs text-dim">电话</label>
          <input className={inputCls} value={phone} onChange={(e) => setPhone(e.target.value)} />
        </div>
        <div>
          <label className="mb-1 block text-xs text-dim">国家</label>
          <input className={inputCls} value={country} onChange={(e) => setCountry(e.target.value)} />
        </div>
        <div className="flex gap-2">
          <div className="flex-1">
            <label className="mb-1 block text-xs text-dim">语言</label>
            <input className={inputCls} value={language} onChange={(e) => setLanguage(e.target.value)} />
          </div>
          <div className="flex-1">
            <label className="mb-1 block text-xs text-dim">币种</label>
            <input className={inputCls} value={currency} onChange={(e) => setCurrency(e.target.value)} />
          </div>
        </div>
        <div>
          <label className="mb-1 block text-xs text-dim">状态</label>
          <select className={selectCls} value={status} onChange={(e) => setStatus(e.target.value)}>
            {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </div>
        <div>
          <label className="mb-1 block text-xs text-dim">分群（留空由 AI 富集）</label>
          <select className={selectCls} value={segment} onChange={(e) => setSegment(e.target.value)}>
            <option value="">未分群</option>
            {Object.entries(SEGMENT_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </div>
        <div className="col-span-2">
          <label className="mb-1 block text-xs text-dim">标签（逗号分隔）</label>
          <input className={inputCls} value={tags} onChange={(e) => setTags(e.target.value)} placeholder="OEM, bulk-buyer, EU" />
        </div>
        <div className="col-span-2">
          <label className="mb-1 block text-xs text-dim">备注</label>
          <textarea className={inputCls} rows={2} value={note} onChange={(e) => setNote(e.target.value)} />
        </div>
        {(propertyData?.properties ?? []).map((property) => <div key={property.id} className="col-span-2">
          <label className="mb-1 block text-xs text-dim">{property.name}{property.required ? " *" : ""}</label>
          {property.type === "boolean" ? <label className="flex items-center gap-2"><input type="checkbox" checked={Boolean(customFields[property.key])} onChange={(e) => setCustomFields((prev) => ({ ...prev, [property.key]: e.target.checked }))} /> 是</label>
            : property.type === "select" ? <select className={selectCls} value={String(customFields[property.key] ?? "")} onChange={(e) => setCustomFields((prev) => ({ ...prev, [property.key]: e.target.value }))}><option value="">请选择</option>{property.options.map((option) => <option key={option}>{option}</option>)}</select>
              : <input className={inputCls} type={property.type === "number" ? "number" : property.type === "date" ? "date" : "text"} value={customFields[property.key] == null ? "" : String(customFields[property.key])} onChange={(e) => setCustomFields((prev) => ({ ...prev, [property.key]: property.type === "number" ? (e.target.value === "" ? null : Number(e.target.value)) : e.target.value }))} />}
        </div>)}
      </div>
      <div className="mt-3 flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>取消</Button>
        <Button variant="primary" disabled={save.isPending} onClick={() => save.mutate()}>
          {contact ? "保存" : "创建"}
        </Button>
      </div>
    </Modal>
  );
}

function ContactDetail({
  contactId, onClose, onChanged, errHandler,
}: {
  contactId: string; onClose: () => void;
  onChanged: () => void; errHandler: (e: unknown, fallback: string) => void;
}) {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [showEdit, setShowEdit] = useState(false);
  const [showCompose, setShowCompose] = useState(false);
  const [composeCtx, setComposeCtx] = useState("");
  const [composeLang, setComposeLang] = useState("");
  const [nextAction, setNextAction] = useState<Record<string, unknown> | null>(null);
  const [draftText, setDraftText] = useState<string | null>(null);
  const [timelinePage, setTimelinePage] = useState(1);
  const [showMerge, setShowMerge] = useState(false);
  const [mergeSearch, setMergeSearch] = useState("");
  const [secondaryId, setSecondaryId] = useState("");

  const { data, isLoading } = useQuery({
    queryKey: ["erp", "crm", "contact", contactId, timelinePage],
    queryFn: async () => {
      const [c, t, k] = await Promise.all([
        erpApi(api).crmContact(contactId),
        erpApi(api).timeline(contactId, { page: timelinePage, page_size: 20, include_voided: true }),
        erpApi(api).crmTasks({ contact_id: contactId }),
      ]);
      return { contact: c.contact, interactions: t.interactions, timelineTotal: t.total, tasks: k.tasks };
    },
  });
  const { data: mergeCandidates, isLoading: mergeCandidatesLoading } = useQuery({
    queryKey: ["erp", "crm", "merge-candidates", contactId, mergeSearch],
    queryFn: () => erpApi(api).crmContacts({ search: mergeSearch, page: 1, page_size: 50 }),
    enabled: showMerge,
  });
  const voidInteraction = useMutation({
    mutationFn: (id: string) => erpApi(api).voidInteraction(id),
    onSuccess: () => invalidateDetail(), onError: (e) => errHandler(e, "作废互动失败"),
  });
  const correctInteraction = useMutation({
    mutationFn: ({ id, summary }: { id: string; summary: string }) => erpApi(api).correctInteraction(id, { summary, source: "manual_correction" }),
    onSuccess: () => invalidateDetail(), onError: (e) => errHandler(e, "更正互动失败"),
  });

  const invalidateDetail = () => {
    qc.invalidateQueries({ queryKey: ["erp", "crm", "contact", contactId] });
    onChanged();
  };

  const enrich = useMutation({
    mutationFn: () => erpApi(api).enrichCrmContact(contactId),
    onSuccess: (r) => {
      if (r.ai_enabled && r.ai) {
        toast.ok("AI 富集完成：已更新分群 / 标签 / 健康分");
      } else {
        toast.err("AI 网关未启用，已保留现有档案");
      }
      invalidateDetail();
    },
    onError: (e) => errHandler(e, "富集失败"),
  });

  const nextActionMut = useMutation({
    mutationFn: () => erpApi(api).nextBestAction(contactId),
    onSuccess: (r) => {
      setNextAction(r.action);
      if (!r.ai_enabled) toast.err("AI 网关未启用，无推荐");
    },
    onError: (e) => errHandler(e, "获取下一步动作失败"),
  });

  const draft = useMutation({
    mutationFn: () => erpApi(api).draftFollowup(contactId, { context: composeCtx, lang: composeLang }),
    onSuccess: (r) => {
      setDraftText(r.message);
      setShowCompose(false); setComposeCtx("");
      if (r.ai_enabled && r.message) {
        toast.ok("跟进草稿已生成并写入时间线");
        invalidateDetail();
      } else {
        toast.err("AI 网关未启用，未生成草稿");
      }
    },
    onError: (e) => errHandler(e, "生成草稿失败"),
  });

  const addInteraction = useMutation({
    mutationFn: (summary: string) => erpApi(api).createInteraction({ contact_id: contactId, channel: "note", summary }),
    onSuccess: () => invalidateDetail(),
    onError: (e) => errHandler(e, "添加互动失败"),
  });
  const [noteText, setNoteText] = useState("");

  const addTask = useMutation({
    mutationFn: (note: string) => erpApi(api).createTask({ contact_id: contactId, task_type: "follow_up", note }),
    onSuccess: () => { invalidateDetail(); },
    onError: (e) => errHandler(e, "添加任务失败"),
  });
  const [taskNote, setTaskNote] = useState("");

  const toggleTask = useMutation({
    mutationFn: (t: CrmTask) => erpApi(api).updateTask(t.id, { done: !t.done }),
    onSuccess: () => invalidateDetail(),
    onError: (e) => errHandler(e, "更新任务失败"),
  });

  const del = useMutation({
    mutationFn: () => erpApi(api).deleteCrmContact(contactId),
    onSuccess: () => { toast.ok("客户已归档"); onClose(); onChanged(); },
    onError: (e) => errHandler(e, "删除失败"),
  });
  const merge = useMutation({
    mutationFn: () => erpApi(api).mergeCrmContact(contactId, secondaryId),
    onSuccess: (result) => {
      setShowMerge(false); setMergeSearch(""); setSecondaryId("");
      toast.ok(`联系人已合并，重定向 ${Object.values(result.redirected).reduce((sum, value) => sum + value, 0)} 条关联记录`);
      invalidateDetail();
    },
    onError: (e) => errHandler(e, "联系人合并失败"),
  });

  const c = data?.contact;

  return (
    <Modal open onClose={onClose} title={c ? `${c.name || "未命名"} · ${c.company || ""}`.trim() || "客户详情" : "客户详情"}
      width="max-w-3xl">
      {isLoading || !data || !c ? (
        <div className="py-10 text-center text-sm text-dim">加载中…</div>
      ) : (
        <div className="space-y-4 text-sm">
          {c.merged_into_id && <div className="rounded-lg border border-yellow-500/40 bg-yellow-500/5 p-3 text-yellow-700">
            此联系人已于 {c.merged_at ? fmtTime(c.merged_at) : "—"} 合并到主档 <code>{c.merged_into_id}</code>，记录只读且不能恢复或再次合并。
          </div>}
          {/* 概要 + AI 动作 */}
          <div className="flex flex-wrap items-center gap-2">
            {c.segment && <Badge tone={SEGMENT_TONE[c.segment] ?? "neutral"}>{segmentLabel(c.segment)}</Badge>}
            <Badge tone={STATUS_TONE[c.status] ?? "neutral"}>{statusLabel(c.status)}</Badge>
            <Badge tone={healthTone(c.health_score)}>健康分 {c.health_score}</Badge>
            <span className="text-xs text-dim">{c.country || "—"} · {c.language || "en"} · {c.currency || "USD"}</span>
          </div>

          {!c.merged_into_id && !c.archived_at && <div className="flex flex-wrap gap-2">
            <Button variant="primary" disabled={enrich.isPending} onClick={() => enrich.mutate()}>🤖 AI 富集</Button>
            <Button variant="ghost" onClick={() => setShowCompose((v) => !v)}>✉️ 生成跟进草稿</Button>
            <Button variant="ghost" disabled={nextActionMut.isPending} onClick={() => nextActionMut.mutate()}>➡️ 下一步最佳动作</Button>
            <Button variant="ghost" onClick={() => setShowEdit(true)}>✏️ 编辑</Button>
            <Button variant="ghost" onClick={() => setShowMerge(true)}>合并重复联系人</Button>
            <Button variant="ghost" className="ml-auto !text-err" onClick={() => { if (confirm("确认删除该客户及其互动/任务？")) del.mutate(); }}>删除</Button>
          </div>}

          {showCompose && (
            <div className="rounded-lg border border-border bg-surface p-3 space-y-2">
              <div className="flex gap-2">
                <input className={inputCls} value={composeLang}
                  onChange={(e) => setComposeLang(e.target.value)}
                  placeholder={`语言（默认 ${c.language || "en"}）`} />
              </div>
              <textarea className={inputCls} rows={3} value={composeCtx}
                onChange={(e) => setComposeCtx(e.target.value)} placeholder="跟进要点 / 上下文（可选）" />
              <div className="flex justify-end">
                <Button variant="primary" disabled={draft.isPending} onClick={() => draft.mutate()}>生成</Button>
              </div>
            </div>
          )}

          {draftText && (
            <div className="rounded-lg border border-accent/40 bg-accent/5 p-3">
              <p className="mb-1 text-xs font-medium text-accent">AI 跟进草稿</p>
              <p className="whitespace-pre-wrap text-text">{draftText}</p>
            </div>
          )}

          {nextAction && (
            <div className="rounded-lg border border-border bg-surface p-3">
              <p className="mb-1 text-xs font-medium text-dim">下一步最佳动作</p>
              <div className="flex flex-wrap items-center gap-2">
                {nextAction.action != null && <span className="font-medium">{String(nextAction.action)}</span>}
                {nextAction.priority != null && <Badge tone={PRIORITY_TONE[String(nextAction.priority)] ?? "neutral"}>{String(nextAction.priority)}</Badge>}
                {nextAction.channel != null && <Badge tone="neutral">{String(nextAction.channel)}</Badge>}
              </div>
              {nextAction.reason != null && <p className="mt-1 text-dim">{String(nextAction.reason)}</p>}
            </div>
          )}

          {c.ai_summary && (
            <div className="rounded-lg bg-surface p-3 text-dim">AI 摘要：{c.ai_summary}</div>
          )}

          {/* 互动时间线 */}
          <div>
            <div className="mb-2 flex items-center justify-between">
              <h4 className="text-xs font-medium text-dim">互动时间线（{data.timelineTotal}）</h4>
            </div>
            <div className="space-y-1.5 max-h-48 overflow-y-auto">
              {data.interactions.length === 0 && <p className="text-xs text-dim">暂无互动记录</p>}
              {data.interactions.map((i: CrmInteraction) => (
                <div key={i.id} className="rounded-md border border-border px-2.5 py-1.5">
                  <div className="flex items-center gap-2 text-xs">
                    <Badge tone="neutral">{i.channel}</Badge>
                    {i.agent_drafted && <Badge tone="accent">AI 草稿</Badge>}
                    <span className="text-dim">{fmtTime(i.occurred_at || i.created_at)}</span>{i.source && <span className="text-dim">· {i.source}</span>}{i.voided_at && <Badge tone="err">已作废</Badge>}
                    {!i.voided_at && <><Button variant="ghost" onClick={() => { if (confirm("确认作废该互动？原记录将保留。")) voidInteraction.mutate(i.id); }}>作废</Button><Button variant="ghost" onClick={() => { const summary = prompt("输入更正后的互动内容", i.summary); if (summary?.trim()) correctInteraction.mutate({ id: i.id, summary: summary.trim() }); }}>更正</Button></>}
                  </div>
                  <p className="mt-0.5 whitespace-pre-wrap">{i.summary}</p>
                </div>
              ))}
            </div>
            {data.timelineTotal > 20 && <div className="mt-2 flex items-center justify-end gap-2 text-xs"><Button variant="ghost" disabled={timelinePage <= 1} onClick={() => setTimelinePage((page) => page - 1)}>上一页</Button><span className="text-dim">第 {timelinePage} 页</span><Button variant="ghost" disabled={timelinePage * 20 >= data.timelineTotal} onClick={() => setTimelinePage((page) => page + 1)}>下一页</Button></div>}
            <div className="mt-2 flex gap-2">
              <input className={inputCls} value={noteText} onChange={(e) => setNoteText(e.target.value)}
                placeholder="添加一条互动备注…" onKeyDown={(e) => { if (e.key === "Enter" && noteText.trim()) { addInteraction.mutate(noteText.trim()); setNoteText(""); } }} />
              <Button variant="ghost" disabled={addInteraction.isPending || !noteText.trim()}
                onClick={() => { addInteraction.mutate(noteText.trim()); setNoteText(""); }}>添加</Button>
            </div>
          </div>

          {/* 待办任务 */}
          <div>
            <h4 className="mb-2 text-xs font-medium text-dim">待办任务（{data.tasks.filter((t) => !t.done).length}）</h4>
            <div className="space-y-1.5">
              {data.tasks.length === 0 && <p className="text-xs text-dim">暂无任务</p>}
              {data.tasks.map((t: CrmTask) => (
                <div key={t.id} className="flex items-center gap-2 rounded-md border border-border px-2.5 py-1.5">
                  <input type="checkbox" checked={t.done} onChange={() => toggleTask.mutate(t)} />
                  <span className={t.done ? "line-through text-dim" : ""}>{t.note || t.task_type}</span>
                  {t.priority && <Badge tone={PRIORITY_TONE[t.priority] ?? "neutral"}>{t.priority}</Badge>}
                  {t.due_at && <span className="ml-auto text-xs text-dim">{fmtTime(t.due_at)}</span>}
                </div>
              ))}
            </div>
            <div className="mt-2 flex gap-2">
              <input className={inputCls} value={taskNote} onChange={(e) => setTaskNote(e.target.value)}
                placeholder="新建跟进任务…" onKeyDown={(e) => { if (e.key === "Enter" && taskNote.trim()) { addTask.mutate(taskNote.trim()); setTaskNote(""); } }} />
              <Button variant="ghost" disabled={addTask.isPending || !taskNote.trim()}
                onClick={() => { addTask.mutate(taskNote.trim()); setTaskNote(""); }}>添加</Button>
            </div>
          </div>
        </div>
      )}

      {showEdit && c && (
        <ContactForm contact={c} onClose={() => setShowEdit(false)} onSaved={() => { setShowEdit(false); invalidateDetail(); }} errHandler={errHandler} />
      )}
      {showMerge && c && (
        <Modal open onClose={() => { setShowMerge(false); setSecondaryId(""); }} title="合并重复联系人" width="max-w-lg">
          <div className="space-y-3 text-sm">
            <div className="rounded-lg border border-yellow-500/40 bg-yellow-500/5 p-3 text-yellow-700">
              当前联系人「{c.name || c.email || c.id}」将作为主档保留。所选从档会永久只读，其互动、任务、商机与营销关联将重定向；Consent 按更严格状态合并，未执行投递会终止。此操作不可撤销。
            </div>
            <div>
              <label className="mb-1 block text-xs text-dim">搜索从档</label>
              <input className={inputCls} value={mergeSearch} onChange={(e) => { setMergeSearch(e.target.value); setSecondaryId(""); }} placeholder="姓名、公司或邮箱" />
            </div>
            <div>
              <label className="mb-1 block text-xs text-dim">选择要合并的重复联系人</label>
              <select className={selectCls} value={secondaryId} onChange={(e) => setSecondaryId(e.target.value)} disabled={mergeCandidatesLoading}>
                <option value="">{mergeCandidatesLoading ? "正在加载…" : "请选择"}</option>
                {(mergeCandidates?.contacts ?? []).filter((candidate) => candidate.id !== contactId && !candidate.merged_into_id && !candidate.archived_at).map((candidate) => <option key={candidate.id} value={candidate.id}>{candidate.name || "未命名"} · {candidate.company || "无公司"} · {candidate.email || candidate.id}</option>)}
              </select>
            </div>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onClick={() => { setShowMerge(false); setSecondaryId(""); }}>取消</Button>
              <Button variant="primary" disabled={!secondaryId || merge.isPending} onClick={() => { if (confirm("确认将所选联系人永久合并到当前主档？")) merge.mutate(); }}>{merge.isPending ? "合并中…" : "确认合并"}</Button>
            </div>
          </div>
        </Modal>
      )}
    </Modal>
  );
}
