import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import { supportDeskApi, type DeskMessage, type DeskScope, type DeskTicket } from "../supportDeskApi";
import { useToast } from "../components/ui";
import "./support-desk.css";

const STATUS: Record<string, string> = { open: "待回复", pending_customer: "等待买家", resolved: "已解决", closed: "已关闭" };
const PRIORITY: Record<string, string> = { low: "低", normal: "普通", high: "优先", urgent: "紧急" };
const ORDER_STATUS: Record<string, string> = { pending_payment: "待付款", paid: "已付款", partially_shipped: "部分发货", shipped: "已发货", delivered: "已送达", cancelled: "已取消", refunded: "已退款", partially_refunded: "部分退款" };
const LANGUAGES = [{ key: "en", name: "English" }, { key: "ja", name: "日本語" }, { key: "de", name: "Deutsch" }, { key: "fr", name: "Français" }, { key: "es", name: "Español" }];
type Draft = { body: string; kind: "reply" | "note"; requestId?: string };
const EMPTY_DRAFT: Draft = { body: "", kind: "reply" };

function savedDrafts(key: string | null): Record<string, Draft> {
  if (!key) return {};
  try {
    const saved = JSON.parse(window.sessionStorage.getItem(key) || "null");
    if (!saved || saved.expiresAt < Date.now() || typeof saved.drafts !== "object") return {};
    return Object.fromEntries(Object.entries(saved.drafts).slice(-64).flatMap(([id, raw]) => {
      const draft = raw as Draft;
      if (!draft || typeof draft.body !== "string" || !draft.body.trim() || draft.body.length > 10000 || !["reply", "note"].includes(draft.kind)) return [];
      return [[id, { body: draft.body, kind: draft.kind, requestId: typeof draft.requestId === "string" && /^[a-zA-Z0-9_-]{16,64}$/.test(draft.requestId) ? draft.requestId : undefined }]];
    }));
  } catch { return {}; }
}

function Icon({ name, size = 18 }: { name: "chat" | "search" | "refresh" | "send" | "box" | "person" | "clock" | "note" | "check" | "down"; size?: number }) {
  const paths: Record<string, ReactNode> = {
    chat: <><path d="M20 11.5a8 8 0 0 1-8 8H5l-4 3 1.5-6A8 8 0 1 1 20 11.5Z"/><path d="M6 10h9M6 14h6"/></>,
    search: <><circle cx="10" cy="10" r="6"/><path d="m15 15 5 5"/></>,
    refresh: <><path d="M20 8a8 8 0 1 0 .1 8M20 3v5h-5"/></>,
    send: <><path d="m3 3 18 9-18 9 3-9-3-9Z"/><path d="M6 12h15"/></>,
    box: <><path d="m3 7 9-4 9 4v11l-9 4-9-4V7Zm0 0 9 4 9-4M12 11v11M7 5l10 5"/></>,
    person: <><circle cx="12" cy="7" r="4"/><path d="M4 22v-3a8 8 0 0 1 16 0v3"/></>,
    clock: <><circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/></>,
    note: <><path d="M5 3h14v18H5V3ZM8 8h8M8 12h8M8 16h5"/></>,
    check: <path d="m5 12 4 4L20 5"/>,
    down: <path d="m6 9 6 6 6-6"/>,
  };
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden>{paths[name]}</svg>;
}
function utcDate(raw: string) { return new Date(/[zZ]|[+-]\d\d:\d\d$/.test(raw) ? raw : `${raw}Z`); }
function time(raw?: string | null, full = false) {
  if (!raw) return "—";
  const date = utcDate(raw);
  if (Number.isNaN(date.valueOf())) return "—";
  return full ? date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}
function errorText(error: unknown) { return error instanceof ApiClientError ? error.message : "服务暂时不可用，请重试"; }
function Status({ value }: { value: string }) { return <span className={`desk-status desk-status-${value}`}>{STATUS[value] ?? value}</span>; }
function Avatar({ label, operator = false }: { label: string; operator?: boolean }) { return <span className={`desk-avatar ${operator ? "desk-avatar-operator" : ""}`} aria-hidden>{operator ? <Icon name="person" size={17}/> : (label.trim()[0] || "客").toUpperCase()}</span>; }

export function SupportPage() {
  const { session, isAdmin, isPlatformAdmin } = useCommerceAuth();
  if (!session || (!isAdmin && !isPlatformAdmin)) return <div className="p-8 text-dim">当前账号没有客服接待权限。</div>;
  return <SupportDesk key={`${session.tenantId}:${session.userEmail}:${isPlatformAdmin}`}/>;
}

function SupportDesk() {
  const { api, session, isPlatformAdmin } = useCommerceAuth();
  const layout = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState<number>();
  useLayoutEffect(() => {
    const resize = () => { if (layout.current) setHeight(Math.max(600, window.innerHeight - layout.current.getBoundingClientRect().top - 24)); };
    resize(); window.addEventListener("resize", resize); return () => window.removeEventListener("resize", resize);
  }, []);
  const scope: DeskScope = isPlatformAdmin ? "platform" : "store";
  const [status, setStatus] = useState("open");
  const [queue, setQueue] = useState("all");
  const [sort, setSort] = useState("recent");
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<string | null>(null);
  const draftStorageKey = session?.userEmail ? `map.support.drafts:${session.tenantId}:${session.userEmail}` : null;
  const [drafts, setDrafts] = useState<Record<string, Draft>>(() => savedDrafts(draftStorageKey));
  useEffect(() => {
    if (!draftStorageKey) return;
    try {
      const nonempty = Object.fromEntries(Object.entries(drafts).filter(([, draft]) => draft.body.trim()).slice(-64));
      if (Object.keys(nonempty).length) window.sessionStorage.setItem(draftStorageKey, JSON.stringify({ expiresAt: Date.now() + 86400000, drafts: nonempty }));
      else window.sessionStorage.removeItem(draftStorageKey);
    } catch { /* Memory drafts still work when browser storage is disabled. */ }
  }, [drafts, draftStorageKey]);
  const desk = useMemo(() => supportDeskApi(api, scope), [api, scope]);
  const cacheScope = ["support-desk", session!.tenantId, session!.userEmail ?? "", scope];
  useEffect(() => { const timer = setTimeout(() => { setQuery(search.trim()); setPage(1); }, 300); return () => clearTimeout(timer); }, [search]);
  const list = useQuery({ queryKey: [...cacheScope, "list", status, queue, query, sort, page], queryFn: () => desk.list({ status, queue, q: query, sort, limit: 30, offset: (page - 1) * 30 }), refetchInterval: 5000, refetchIntervalInBackground: false });
  const rows = list.data?.tickets ?? [];
  const selectedRow = rows.find(row => row.id === selected);
  const draftKey = selected ? `${scope}:${selected}` : "";
  const hasDrafts = Object.values(drafts).some(draft => draft.body.trim());
  useEffect(() => {
    if (!hasDrafts) return;
    const handler = (event: BeforeUnloadEvent) => { event.preventDefault(); };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [hasDrafts]);
  return <div className="support-desk" data-unsaved={hasDrafts ? "true" : undefined}>
    <header className="desk-page-heading"><div className="desk-heading-copy"><span className="desk-heading-icon"><Icon name="chat" size={21}/></span><div><h1>客服接待</h1><p>围绕客户与订单，接续每一次对话</p></div></div>
      <div className="desk-heading-tools"><span className="desk-scope-label">{isPlatformAdmin ? "平台客服 · 全部店铺" : session?.accountType === "self_operated" ? "自营店接待" : "本店接待"}</span>
        <span className={`desk-sync ${list.isError ? "desk-sync-error" : ""}`}><i/>{list.isError ? "同步失败" : list.isFetching ? "正在同步" : "每 5 秒同步"}</span>
        <button className="desk-icon-button" title="刷新会话" aria-label="刷新会话" onClick={() => list.refetch()}><Icon name="refresh"/></button></div>
    </header>
    <div ref={layout} className="desk-layout" style={height ? { height } : undefined}>
      <aside className="desk-inbox" aria-label="客服会话列表">
        <div className="desk-inbox-top"><h2>会话<span>{list.data?.total ?? "—"}</span></h2><select aria-label="会话队列" value={queue} onChange={event => { setQueue(event.target.value); setPage(1); }}><option value="all">全部接待</option><option value="mine">我的接待</option><option value="unassigned">待认领</option><option value="unread">未读消息</option></select></div>
        <label className="desk-search"><Icon name="search" size={16}/><input value={search} onChange={event => setSearch(event.target.value)} placeholder="搜索主题、邮箱、订单号" aria-label="搜索会话"/>{search && <button title="清除搜索" aria-label="清除搜索" onClick={() => setSearch("")}>×</button>}</label>
        <div className="desk-status-tabs" role="group" aria-label="会话状态">{["open", "pending_customer", ""].map(value => <button key={value} aria-pressed={status === value} className={status === value ? "active" : ""} onClick={() => { setStatus(value); setPage(1); }}>{value === "" ? "全部" : STATUS[value]}<span>{list.data?.counts[value || "all"] ?? 0}</span></button>)}</div>
        <div className="desk-list-options"><select aria-label="更多状态" value={status} onChange={event => { setStatus(event.target.value); setPage(1); }}><option value="">全部状态</option>{Object.entries(STATUS).map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select><select aria-label="会话排序" value={sort} onChange={event => { setSort(event.target.value); setPage(1); }}><option value="recent">最近消息</option><option value="priority">优先级</option></select></div>
        {list.isError && <div className="desk-inline-error" role="alert">会话同步失败，当前记录可能不是最新。<button onClick={() => list.refetch()}>重试</button></div>}
        <div className="desk-conversation-list" aria-busy={list.isPending}>
          {list.isPending ? <div className="desk-list-empty">正在加载会话…</div> : !rows.length ? <div className="desk-list-empty"><Icon name="chat" size={30}/><strong>{query ? "没有匹配的会话" : "当前队列暂无会话"}</strong><p>{query ? "试试订单号、邮箱或其他关键词" : "新的买家咨询会出现在这里"}</p></div> : rows.map(row => <Conversation key={row.id} ticket={row} selected={selected === row.id} draft={drafts[`${scope}:${row.id}`]?.body} onClick={() => setSelected(row.id)}/>)}
        </div>
        <footer className="desk-list-footer"><span>第 {page} 页 · {list.data?.total ?? 0} 个会话</span><div><button aria-label="上一页会话" disabled={page <= 1} onClick={() => setPage(value => value - 1)}>‹</button><button aria-label="下一页会话" disabled={!list.data || page * 30 >= list.data.total} onClick={() => setPage(value => value + 1)}>›</button></div></footer>
      </aside>
      {selected ? <ActiveConversation key={`${scope}:${selected}`} id={selected} scope={scope} cacheScope={cacheScope} preview={selectedRow} draft={drafts[draftKey] ?? EMPTY_DRAFT} onDraft={draft => setDrafts(previous => ({ ...previous, [draftKey]: draft }))} onClearSent={body => setDrafts(previous => previous[draftKey]?.body.trim() === body ? { ...previous, [draftKey]: { ...EMPTY_DRAFT, kind: previous[draftKey].kind } } : previous)}/> : <>
        <section className="desk-welcome"><div className="desk-welcome-art"><span/><span/><Icon name="chat" size={45}/></div><p className="desk-eyebrow">MAP SERVICE DESK</p><h2>每一次咨询，都值得认真回应</h2><p>从左侧选择一个会话，查看上下文并开始接待。</p><div className="desk-welcome-features"><span><Icon name="box" size={16}/>关联真实订单</span><span><Icon name="note" size={16}/>团队内部备注</span><span><Icon name="clock" size={16}/>响应时限追踪</span></div><small>{scope === "platform" ? "当前为平台客服范围，可处理各店铺咨询。" : "当前仅展示本店可接待的会话。"}</small></section>
        <aside className="desk-context desk-context-empty"><h3><Icon name="person" size={17}/>客户与订单</h3><div className="desk-context-placeholder"><Icon name="box" size={28}/><p>选择会话后，在这里查看<br/>客户资料与关联订单</p></div><div className="desk-context-tip"><strong>接待提示</strong><p>公开回复会发送给买家；内部备注仅客服可见。请在发送前核对会话与店铺。</p></div></aside>
      </>}
    </div>
  </div>;
}

function Conversation({ ticket, selected, draft, onClick }: { ticket: DeskTicket; selected: boolean; draft?: string; onClick: () => void }) {
  return <button className={`desk-conversation ${selected ? "selected" : ""}`} onClick={onClick} aria-current={selected ? "true" : undefined}>
    <Avatar label={ticket.customer_name}/><div className="desk-conversation-copy"><div className="desk-conversation-line"><strong>{ticket.customer_name}</strong><time>{time(ticket.last_reply_at)}</time></div><p className="desk-conversation-subject">{ticket.subject}</p><p className="desk-conversation-preview">{draft ? <><em>[草稿]</em> {draft}</> : <>{ticket.last_author_kind === "event" ? "[处理记录] " : ticket.last_author_kind === "note" ? "[内部备注] " : ticket.last_author_kind === "agent" ? "客服：" : ""}{ticket.last_message || "暂无消息"}</>}</p><div className="desk-conversation-line desk-conversation-meta"><span>{ticket.order_no || (ticket.is_guest ? "访客咨询" : "买家咨询")}</span>{ticket.sla_breached ? <b className="desk-overdue">响应超时</b> : ticket.priority === "urgent" || ticket.priority === "high" ? <b>{PRIORITY[ticket.priority]}</b> : <span>{ticket.assigned_to_me ? "我在接待" : ticket.assignee_id ? "已分配" : "待认领"}</span>}</div></div>{ticket.unread_count > 0 && <span className="desk-unread" aria-label={`${ticket.unread_count} 条未读消息`}>{ticket.unread_count > 99 ? "99+" : ticket.unread_count}</span>}
  </button>;
}

function ActiveConversation({ id, scope, cacheScope, preview, draft, onDraft, onClearSent }: { id: string; scope: DeskScope; cacheScope: string[]; preview?: DeskTicket; draft: Draft; onDraft: (draft: Draft) => void; onClearSent: (body: string) => void }) {
  const { api, isPlatformAdmin } = useCommerceAuth();
  const desk = useMemo(() => supportDeskApi(api, scope), [api, scope]);
  const qc = useQueryClient();
  const toast = useToast();
  const [locale, setLocale] = useState("en");
  const [showTemplates, setShowTemplates] = useState(false);
  const [older, setOlder] = useState<DeskMessage[]>([]);
  const [olderCursor, setOlderCursor] = useState<string | null | undefined>();
  const [atBottom, setAtBottom] = useState(true);
  const [visible, setVisible] = useState(document.visibilityState === "visible");
  const scrollRef = useRef<HTMLDivElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const readCursor = useRef("");
  const latestCursor = useRef("");
  const detail = useQuery({ queryKey: [...cacheScope, "detail", id], queryFn: () => desk.detail(id), refetchInterval: 5000, refetchIntervalInBackground: false });
  const latest = useQuery({ queryKey: [...cacheScope, "messages", id], queryFn: async () => { const after = latestCursor.current; return { ...await desk.messages(id, undefined, after || undefined), initial: !after }; }, refetchInterval: 5000, refetchIntervalInBackground: false });
  const templates = useQuery({ queryKey: [...cacheScope, "templates", locale], queryFn: () => desk.templates(locale), enabled: showTemplates });
  useEffect(() => {
    if (!latest.data) return;
    const page = latest.data;
    if (page.initial) setOlderCursor(previous => previous === undefined ? page.next_cursor : previous);
    if (page.messages.length) {
      setOlder(previous => [...new Map([...previous, ...page.messages].map(message => [message.id, message])).values()]);
      latestCursor.current = page.messages[page.messages.length - 1].id;
    }
    // Drain bursts in bounded pages so messages arriving between polls are not skipped.
    if (!page.initial && page.has_more) { const timer = setTimeout(() => latest.refetch(), 0); return () => clearTimeout(timer); }
  }, [latest.data]);
  const ticket = detail.data;
  const messages = useMemo(() => [...new Map([...older, ...(latest.data?.messages ?? [])].map(message => [message.id, message])).values()].sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id)), [older, latest.data]);
  const last = messages[messages.length - 1];
  const [readError, setReadError] = useState(false);
  useEffect(() => { const change = () => setVisible(document.visibilityState === "visible"); document.addEventListener("visibilitychange", change); return () => document.removeEventListener("visibilitychange", change); }, []);
  useEffect(() => { if (atBottom) scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight }); }, [last?.id, atBottom]);
  useEffect(() => {
    if (!last || !atBottom || !visible || latest.isError || readCursor.current === last.id) return;
    readCursor.current = last.id;
    desk.read(id, last.id).then(() => { setReadError(false); qc.invalidateQueries({ queryKey: [...cacheScope, "list"] }); }).catch(() => { readCursor.current = ""; setReadError(true); });
  }, [last?.id, atBottom, visible, latest.dataUpdatedAt]); // retry on the next poll, never acknowledge an unseen future message
  const refresh = () => { qc.invalidateQueries({ queryKey: cacheScope }); };
  const action = useMutation({ mutationFn: ({ action, value }: { action: "claim" | "release" | "status" | "priority"; value?: string }) => desk.action(id, action, value ? { [action]: value } : {}), onSuccess: () => { refresh(); toast.ok("会话已更新"); }, onError: error => toast.err(errorText(error)) });
  const send = useMutation({ mutationFn: (payload: { body: string; kind: "reply" | "note"; client_message_id: string }) => desk.send(id, payload), onSuccess: (result, payload) => {
    setOlder(previous => [...previous.filter(message => message.id !== result.message.id), result.message]);
    onClearSent(payload.body); setAtBottom(true); refresh(); textarea.current?.focus();
  } });
  const loadMore = useMutation({ mutationFn: () => desk.messages(id, olderCursor === undefined ? latest.data?.next_cursor ?? undefined : olderCursor ?? undefined), onSuccess: result => {
    const el = scrollRef.current; const previousHeight = el?.scrollHeight ?? 0; const previousTop = el?.scrollTop ?? 0;
    setOlder(previous => [...result.messages, ...previous]); setOlderCursor(result.next_cursor); setAtBottom(false);
    requestAnimationFrame(() => { if (el) el.scrollTop = previousTop + el.scrollHeight - previousHeight; });
  } });
  const busyElsewhere = !!ticket?.assignee_id && !ticket.assigned_to_me;
  const locked = !ticket || detail.isError || ticket.status === "closed" || busyElsewhere;
  const submit = () => {
    if (locked || send.isPending || !draft.body.trim() || draft.body.trim().length > 10000) return;
    const requestId = draft.requestId || crypto.randomUUID();
    onDraft({ ...draft, requestId });
    send.mutate({ body: draft.body.trim(), kind: draft.kind, client_message_id: requestId });
  };
  const updateDraft = (body: string, kind = draft.kind) => { onDraft({ body, kind }); send.reset(); };
  const canManage = !busyElsewhere || isPlatformAdmin;
  return <>
    <section className="desk-chat" aria-label="客服对话">
      <header className="desk-chat-header"><Avatar label={ticket?.customer.name || preview?.customer_name || "买家"}/><div className="desk-chat-title"><h2>{ticket?.customer.name || preview?.customer_name || "正在加载…"}{ticket && <Status value={ticket.status}/>}</h2><p>{ticket?.subject || preview?.subject || "读取会话详情"}</p></div><div className="desk-chat-header-actions">{ticket && !ticket.assignee_id && <button className="desk-small-action" disabled={action.isPending} onClick={() => action.mutate({ action: "claim" })}>认领接待</button>}{ticket && canManage && ticket.status !== "closed" && ticket.status !== "resolved" && <button className="desk-small-action" disabled={action.isPending} onClick={() => action.mutate({ action: "status", value: "resolved" })}><Icon name="check" size={15}/>标记解决</button>}</div></header>
      {ticket?.sla_breached && <div className="desk-alert desk-alert-warn"><Icon name="clock" size={15}/>已超过首次响应时限，请优先回复买家。</div>}
      {detail.isError && <div className="desk-inline-error" role="alert">会话信息加载失败：{errorText(detail.error)}<button onClick={() => detail.refetch()}>重试</button></div>}
      {latest.isError && <div className="desk-inline-error" role="alert">消息同步失败，保留上次记录。<button onClick={() => latest.refetch()}>重新同步</button></div>}
      <div ref={scrollRef} className="desk-message-scroll" onScroll={event => { const el = event.currentTarget; setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < 70); }}>
        {(olderCursor === undefined ? latest.data?.has_more : !!olderCursor) && <button className="desk-history" disabled={loadMore.isPending} onClick={() => loadMore.mutate()}>{loadMore.isPending ? "加载中…" : "查看更早的消息"}</button>}
        {loadMore.isError && <div className="desk-inline-error">历史消息加载失败，请重试。</div>}
        {latest.isPending ? <div className="desk-message-placeholder">正在加载聊天记录…</div> : !messages.length && !latest.isError ? <div className="desk-message-placeholder">这段会话还没有消息</div> : <div role="log" aria-label="聊天记录" aria-live="polite" aria-relevant="additions" className="desk-message-log">{messages.map((message, index) => <Message key={message.id} message={message} name={ticket?.customer.name || "买家"} showDate={index === 0 || message.created_at.slice(0, 10) !== messages[index - 1].created_at.slice(0, 10)}/>)}</div>}
      </div>
      {!atBottom && <button className="desk-to-latest" onClick={() => setAtBottom(true)}><Icon name="down" size={14}/>回到最新消息</button>}
      {readError && <div className="desk-read-warning">已读标记未同步，将自动重试。</div>}
      {ticket?.status === "closed" ? <div className="desk-closed"><Icon name="check" size={20}/><div><strong>会话已关闭</strong><p>重新开启后可以继续发送消息。</p></div><Button disabled={action.isPending} onClick={() => action.mutate({ action: "status", value: "open" })}>重新开启</Button></div> : <div className={`desk-composer ${draft.kind === "note" ? "desk-composer-note" : ""}`}>
        <div className="desk-composer-toolbar"><div role="group" aria-label="消息类型"><button className={draft.kind === "reply" ? "active" : ""} onClick={() => updateDraft(draft.body, "reply")} disabled={send.isPending}>回复买家</button><button className={draft.kind === "note" ? "active" : ""} onClick={() => updateDraft(draft.body, "note")} disabled={send.isPending}><Icon name="note" size={15}/>内部备注</button></div><button className="desk-template-toggle" aria-expanded={showTemplates} onClick={() => setShowTemplates(value => !value)}>快捷话术<Icon name="down" size={13}/></button></div>
        {showTemplates && <div className="desk-templates"><div className="desk-template-heading"><strong>跨境客服话术</strong><select aria-label="话术语言" value={locale} onChange={event => setLocale(event.target.value)}>{LANGUAGES.map(lang => <option key={lang.key} value={lang.key}>{lang.name}</option>)}</select><button aria-label="收起快捷话术" onClick={() => setShowTemplates(false)}>×</button></div><p>按实际情况修改后发送，勿承诺未经确认的物流或退款结果。</p>{templates.isPending ? <span>正在加载…</span> : templates.isError ? <button onClick={() => templates.refetch()}>话术加载失败，点击重试</button> : <div className="desk-template-list">{templates.data?.templates.map(template => <button key={template.id} disabled={send.isPending} onClick={() => { updateDraft(draft.body ? `${draft.body}\n${template.body}` : template.body); setShowTemplates(false); textarea.current?.focus(); }}><strong>{template.title}</strong><span>{template.body}</span></button>)}</div>}</div>}
        {draft.kind === "note" && <p className="desk-private-note">内部备注仅客服可见，不会发送给买家。</p>}
        {busyElsewhere && <p className="desk-private-note">{ticket?.assignee_name || "其他客服"}正在接待。请先协调释放会话，避免重复回复。</p>}
        <textarea ref={textarea} aria-label={draft.kind === "note" ? "内部备注内容" : "回复买家内容"} placeholder={draft.kind === "note" ? "记录处理进展、待核实事项，方便团队接续…" : "输入回复，和买家继续沟通…"} value={draft.body} onChange={event => updateDraft(event.target.value)} disabled={locked || send.isPending} maxLength={10000} onKeyDown={event => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) { event.preventDefault(); submit(); } }}/>
        {send.isError && <div className="desk-send-error" role="alert">发送未确认：{errorText(send.error)}。草稿已保留，重试不会重复发送。</div>}
        <div className="desk-composer-footer"><span>{draft.body.length > 9000 ? `${draft.body.length} / 10000` : "Enter 换行 · Ctrl / ⌘ + Enter 发送"}</span><button className="desk-send" onClick={submit} disabled={locked || send.isPending || !draft.body.trim()}><Icon name={draft.kind === "note" ? "note" : "send"} size={16}/>{send.isPending ? "正在发送…" : send.isError ? "重试发送" : draft.kind === "note" ? "保存备注" : "发送"}</button></div>
      </div>}
    </section>
    <aside className="desk-context" aria-label="会话资料">{ticket ? <>
      <div className="desk-customer-summary"><Avatar label={ticket.customer.name}/><h3>{ticket.customer.name}</h3><p>{ticket.is_guest ? "访客买家" : "注册买家"}</p>{ticket.customer.email && <a href={`mailto:${ticket.customer.email}`}>{ticket.customer.email}</a>}</div>
      {!!ticket.context_errors.length && <div className="desk-inline-error">部分关联资料暂不可用。<button onClick={() => detail.refetch()}>重试</button></div>}
      <ContextSection title="关联订单" icon="box">{ticket.order ? <div className="desk-order-card"><span>{ORDER_STATUS[ticket.order.status] ?? ticket.order.status}</span><strong>{ticket.order.order_no}</strong>{ticket.order.currency && ticket.order.total_cents != null && <b>{new Intl.NumberFormat("zh-CN", { style: "currency", currency: ticket.order.currency }).format(ticket.order.total_cents / 100)}</b>}<p>订单信息来自交易服务</p><button onClick={() => navigator.clipboard.writeText(ticket.order!.order_no).then(() => toast.ok("订单号已复制")).catch(() => toast.err("复制失败，请手动选择订单号"))}>复制订单号</button></div> : <p className="desk-context-muted">{ticket.order_id ? "关联订单暂不可用" : "当前会话未关联订单"}</p>}</ContextSection>
      <ContextSection title="接待信息" icon="person"><dl><dt>当前负责人</dt><dd>{ticket.assigned_to_me ? "我" : ticket.assignee_name || (ticket.assignee_id ? "其他客服" : "待认领")}</dd><dt>店铺归属</dt><dd className="desk-monospace" title={ticket.seller_tenant_id || ticket.tenant_id}>{ticket.shop_name || `${(ticket.seller_tenant_id || ticket.tenant_id).slice(0, 8)}…`}</dd><dt>买家时区</dt><dd>{ticket.timezone || "UTC"}</dd><dt>优先级</dt><dd><select aria-label="会话优先级" disabled={action.isPending || !canManage} value={ticket.priority} onChange={event => action.mutate({ action: "priority", value: event.target.value })}>{Object.entries(PRIORITY).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></dd></dl>{ticket.assignee_id && (ticket.assigned_to_me || isPlatformAdmin) && <button className="desk-context-action" disabled={action.isPending} onClick={() => action.mutate({ action: "release" })}>释放到待认领队列</button>}</ContextSection>
      <ContextSection title="响应与记录" icon="clock"><dl><dt>发起时间</dt><dd>{time(ticket.created_at, true)}</dd><dt>首次回复</dt><dd>{ticket.first_reply_at ? time(ticket.first_reply_at, true) : "尚未回复"}</dd><dt>首响截止</dt><dd className={ticket.sla_breached ? "desk-overdue" : ""}>{time(ticket.sla_due_at, true)}</dd><dt>公开消息</dt><dd>{ticket.message_count} 条</dd></dl><small>时间按当前电脑时区显示</small></ContextSection>
      <div className="desk-context-bottom"><span>会话编号</span><code>{ticket.id}</code>{ticket.status !== "closed" && canManage && <button disabled={action.isPending} onClick={() => { if (window.confirm("关闭后买家需要重新开启才能继续留言。确认关闭这个会话？")) action.mutate({ action: "status", value: "closed" }); }}>关闭会话</button>}</div>
    </> : <div className="desk-list-empty">{detail.isError ? "资料暂不可用" : "正在读取会话资料…"}</div>}</aside>
  </>;
}

function Message({ message, name, showDate }: { message: DeskMessage; name: string; showDate: boolean }) {
  const operator = message.author_kind === "agent";
  const note = message.author_kind === "note";
  if (message.author_kind === "event") return <div className="desk-activity"><Icon name="clock" size={12}/><span>{message.body}</span><time>{time(message.created_at)}</time></div>;
  return <>{showDate && <div className="desk-date-divider">{utcDate(message.created_at).toLocaleDateString("zh-CN", { year: "numeric", month: "long", day: "numeric" })}</div>}{note ? <article className="desk-internal-message"><div><Icon name="note" size={14}/><strong>{message.author_name || "客服"} · 内部备注</strong><time>{time(message.created_at)}</time></div><p>{message.body}</p></article> : <article className={`desk-message ${operator ? "desk-message-out" : ""}`}><Avatar label={name} operator={operator}/><div className="desk-message-content"><header><span>{operator ? message.author_name || "客服" : name}</span><time>{time(message.created_at)}</time></header><p>{message.body}</p></div></article>}</>;
}
function ContextSection({ title, icon, children }: { title: string; icon: "box" | "person" | "clock"; children: ReactNode }) { return <section className="desk-context-section"><h3><Icon name={icon} size={16}/>{title}</h3>{children}</section>; }
