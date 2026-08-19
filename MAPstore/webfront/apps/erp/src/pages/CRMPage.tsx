// CRM（跨境 B2B 客户管理 + Agent 智能）
// 总览 / 联系人列表+筛选 / 客户详情抽屉（AI 富集·多语言跟进草稿·下一步最佳动作+互动时间线+待办任务）
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type CrmContact, type CrmContactIn, type CrmInteraction, type CrmTask } from "../api";
import {
  Badge, Card, Modal, PageHeader, Table, fmtMoney, fmtTime, inputCls, selectCls, useToast,
} from "../components/ui";

type Tone = "accent" | "err" | "warn" | "neutral";

const STATUS_LABEL: Record<string, string> = { lead: "线索", active: "活跃", vip: "VIP", lost: "流失" };
const STATUS_TONE: Record<string, Tone> = { lead: "neutral", active: "accent", vip: "accent", lost: "err" };
const SEGMENT_LABEL: Record<string, string> = { lead: "线索", regular: "常规", vip: "VIP", at_risk: "高风险" };
const SEGMENT_TONE: Record<string, Tone> = { lead: "neutral", regular: "neutral", vip: "accent", at_risk: "err" };
const PRIORITY_TONE: Record<string, Tone> = { high: "err", normal: "warn", low: "neutral" };

const statusLabel = (s: string) => STATUS_LABEL[s] ?? s;
const segmentLabel = (s: string) => SEGMENT_LABEL[s] ?? (s || "—");
const healthTone = (s: number): Tone => (s < 50 ? "err" : s < 80 ? "warn" : "accent");

export function CRMPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("");
  const [segment, setSegment] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const { data: overview } = useQuery({
    queryKey: ["erp", "crm", "overview"],
    queryFn: () => erpApi(api).crmOverview(),
  });
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["erp", "crm", "contacts", { search, status, segment }],
    queryFn: () => erpApi(api).crmContacts({ search, status, segment, page_size: 100 }),
  });

  const err = (e: unknown, fallback: string) => toast.err(e instanceof ApiClientError ? e.message : fallback);
  const invalidateList = () => {
    qc.invalidateQueries({ queryKey: ["erp", "crm", "contacts"] });
    qc.invalidateQueries({ queryKey: ["erp", "crm", "overview"] });
  };

  const rows: CrmContact[] = useMemo(() => data?.contacts ?? [], [data]);

  const metrics = [
    { label: "联系人", value: overview?.total_contacts ?? 0, tone: "text-text" },
    { label: "流失风险", value: overview?.at_risk ?? 0, tone: (overview?.at_risk ?? 0) > 0 ? "text-err" : "text-text" },
    { label: "待办任务", value: overview?.open_tasks ?? 0, tone: "text-text" },
  ];

  return (
    <div className="space-y-4">
      <PageHeader
        title="客户管理 · CRM"
        desc="跨境 B2B 客户档案 + Agent 智能（富集 / 多语言跟进 / 下一步最佳动作）"
        actions={<Button variant="primary" onClick={() => setShowForm(true)}>新建客户</Button>}
      />

      <div className="grid grid-cols-3 gap-3">
        {metrics.map((m) => (
          <Card key={m.label} bodyClass="p-3">
            <p className="text-xs text-dim">{m.label}</p>
            <p className={`mt-1 text-2xl font-semibold ${m.tone}`}>{m.value}</p>
          </Card>
        ))}
      </div>

      <Card bodyClass="p-3" title="筛选">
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
        </div>
      </Card>

      <Card bodyClass="p-0" title={`联系人（${data?.total ?? 0}）`}>
        <Table<CrmContact>
          rowKey={(c) => c.id}
          loading={isLoading}
          error={isError ? "联系人加载失败" : null}
          onRetry={() => refetch()}
          empty="暂无客户，点击「新建客户」开始建立档案"
          onRowClick={(c) => setSelectedId(c.id)}
          cols={[
            { key: "name", label: "姓名 / 公司", render: (c) => (
              <div>
                <div className="font-medium">{c.name || "—"}</div>
                <div className="text-xs text-dim">{c.company || "—"}</div>
              </div>
            ) },
            { key: "email", label: "邮箱", render: (c) => <span className="font-mono text-xs">{c.email || "—"}</span> },
            { key: "country", label: "国家 / 语言", render: (c) => `${c.country || "—"} · ${c.language || "en"}` },
            { key: "segment", label: "分群", render: (c) => c.segment ? <Badge tone={SEGMENT_TONE[c.segment] ?? "neutral"}>{segmentLabel(c.segment)}</Badge> : <span className="text-dim">—</span> },
            { key: "status", label: "状态", render: (c) => <Badge tone={STATUS_TONE[c.status] ?? "neutral"}>{statusLabel(c.status)}</Badge> },
            { key: "health", label: "健康分", render: (c) => <Badge tone={healthTone(c.health_score)}>{c.health_score}</Badge> },
            { key: "ltv", label: "LTV", render: (c) => c.lifetime_value_cents ? fmtMoney(c.lifetime_value_cents, c.currency) : <span className="text-dim">—</span> },
            { key: "last", label: "最近下单", render: (c) => c.last_order_at ? fmtTime(c.last_order_at) : <span className="text-dim">—</span> },
          ]}
          rows={rows}
        />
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
    </div>
  );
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

  const save = useMutation({
    mutationFn: () => {
      const body: CrmContactIn = {
        name, company, email, phone, country, language, currency, status,
        segment, note,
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

  const { data, isLoading } = useQuery({
    queryKey: ["erp", "crm", "contact", contactId],
    queryFn: async () => {
      const [c, t, k] = await Promise.all([
        erpApi(api).crmContact(contactId),
        erpApi(api).timeline(contactId),
        erpApi(api).crmTasks({ contact_id: contactId }),
      ]);
      return { contact: c.contact, interactions: t.interactions, tasks: k.tasks };
    },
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
    onSuccess: () => { toast.ok("客户已删除"); onClose(); onChanged(); },
    onError: (e) => errHandler(e, "删除失败"),
  });

  const c = data?.contact;

  return (
    <Modal open onClose={onClose} title={c ? `${c.name || "未命名"} · ${c.company || ""}`.trim() || "客户详情" : "客户详情"}
      width="max-w-3xl">
      {isLoading || !data || !c ? (
        <div className="py-10 text-center text-sm text-dim">加载中…</div>
      ) : (
        <div className="space-y-4 text-sm">
          {/* 概要 + AI 动作 */}
          <div className="flex flex-wrap items-center gap-2">
            {c.segment && <Badge tone={SEGMENT_TONE[c.segment] ?? "neutral"}>{segmentLabel(c.segment)}</Badge>}
            <Badge tone={STATUS_TONE[c.status] ?? "neutral"}>{statusLabel(c.status)}</Badge>
            <Badge tone={healthTone(c.health_score)}>健康分 {c.health_score}</Badge>
            <span className="text-xs text-dim">{c.country || "—"} · {c.language || "en"} · {c.currency || "USD"}</span>
          </div>

          <div className="flex flex-wrap gap-2">
            <Button variant="primary" disabled={enrich.isPending} onClick={() => enrich.mutate()}>🤖 AI 富集</Button>
            <Button variant="ghost" onClick={() => setShowCompose((v) => !v)}>✉️ 生成跟进草稿</Button>
            <Button variant="ghost" disabled={nextActionMut.isPending} onClick={() => nextActionMut.mutate()}>➡️ 下一步最佳动作</Button>
            <Button variant="ghost" onClick={() => setShowEdit(true)}>✏️ 编辑</Button>
            <Button variant="ghost" className="ml-auto !text-err" onClick={() => { if (confirm("确认删除该客户及其互动/任务？")) del.mutate(); }}>删除</Button>
          </div>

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
              <h4 className="text-xs font-medium text-dim">互动时间线（{data.interactions.length}）</h4>
            </div>
            <div className="space-y-1.5 max-h-48 overflow-y-auto">
              {data.interactions.length === 0 && <p className="text-xs text-dim">暂无互动记录</p>}
              {data.interactions.map((i: CrmInteraction) => (
                <div key={i.id} className="rounded-md border border-border px-2.5 py-1.5">
                  <div className="flex items-center gap-2 text-xs">
                    <Badge tone="neutral">{i.channel}</Badge>
                    {i.agent_drafted && <Badge tone="accent">AI 草稿</Badge>}
                    <span className="text-dim">{fmtTime(i.created_at)}</span>
                  </div>
                  <p className="mt-0.5 whitespace-pre-wrap">{i.summary}</p>
                </div>
              ))}
            </div>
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
    </Modal>
  );
}
