import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { Link } from "react-router-dom";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ChannelConnection } from "../api";
import { Badge, Card, ErrorBox, Field, Loading, Modal, PageHeader, fmtTime, inputCls, useToast } from "../components/ui";

const CHANNEL_COPY: Record<string, { summary: string; requirements: string[] }> = {
  self: { summary: "商品、库存、订单和履约由 MAP 商城双向回流。", requirements: [] },
  amazon: { summary: "刊登、订单拉取和库存核对。", requirements: ["Amazon Selling Partner 授权", "卖家账号与目标站点", "平台密钥库中的应用凭据"] },
  shopify: { summary: "同步商品、订单和库存。", requirements: ["Shopify 店铺管理员授权", "目标店铺域名", "平台密钥库中的应用凭据"] },
  temu: { summary: "同步刊登、订单和库存。", requirements: ["Temu 开放平台授权", "商家主体信息", "平台密钥库中的应用凭据"] },
  tiktok: { summary: "同步刊登、订单和库存。", requirements: ["TikTok Shop 授权", "目标市场与店铺", "平台密钥库中的应用凭据"] },
  "1688": { summary: "拉取报价形成导入预览，确认后才会进入商品中心。", requirements: ["1688 开放平台授权", "采购主体信息", "平台密钥库中的应用凭据"] },
  alibaba: { summary: "拉取报价形成导入预览，确认后才会进入商品中心。", requirements: ["Alibaba.com 授权", "采购主体信息", "平台密钥库中的应用凭据"] },
  factory: { summary: "用于受控的供应商报价与跟进。", requirements: ["供应商接入信息", "平台确认的连接器"] },
  wholesaler: { summary: "用于受控的供应商报价与跟进。", requirements: ["批发商接入信息", "平台确认的连接器"] },
  manual: { summary: "仅接收供应商跟进回调，不同步商品、订单或库存。", requirements: ["供应商回调地址"] },
};
const STATUS_LABEL: Record<string, string> = { connected: "已验证", configured: "待验证", not_configured: "待配置", unavailable: "暂不可用" };
const statusTone = (status: string) => status === "connected" ? "accent" as const : status === "configured" ? "warn" as const : status === "unavailable" ? "err" as const : "neutral" as const;
const statusDetail = (status: string) => status === "connected" ? "已完成一次远端校验" : status === "configured" ? "接入信息已保存，等待验证" : status === "unavailable" ? "平台连接器尚未就绪" : "请完成接入配置";
const channelCopy = (channel: string) => CHANNEL_COPY[channel] ?? { summary: "按平台连接器能力完成接入与验证。", requirements: ["平台确认的连接器"] };

function ChannelRow({ connection, onConfigure, onSync, syncing }: { connection: ChannelConnection; onConfigure: (connection: ChannelConnection) => void; onSync: (channel: string) => void; syncing: boolean }) {
  const meta = channelCopy(connection.channel);
  const isSelf = connection.channel === "self";
  return <article className="flex flex-wrap items-center gap-4 border-t border-border/70 px-5 py-4 first:border-t-0">
    <div className="min-w-[180px] flex-1"><div className="flex items-center gap-2"><h3 className="font-medium text-main">{connection.display_name || connection.channel}</h3><Badge tone={statusTone(connection.status)}>{STATUS_LABEL[connection.status] ?? connection.status}</Badge></div><p className="mt-1 text-sm text-dim">{meta.summary}</p></div>
    <div className="min-w-[150px] text-sm"><p className="text-dim">连接状态</p><p className="mt-1 font-medium text-main">{statusDetail(connection.status)}</p></div>
    <div className="min-w-[140px] text-sm"><p className="text-dim">最近验证</p><p className="mt-1 font-medium text-main">{connection.last_sync_at ? fmtTime(connection.last_sync_at) : "尚无记录"}</p></div>
    <div className="flex shrink-0 items-center gap-2">{!isSelf && <Button variant="ghost" onClick={() => onConfigure(connection)}>配置接入</Button>}{connection.sync_enabled && <Button variant={isSelf ? "primary" : "ghost"} disabled={syncing} onClick={() => onSync(connection.channel)}>{syncing ? "验证中…" : isSelf ? "立即核对" : "验证并同步"}</Button>}</div>
  </article>;
}

export function ChannelsPage() {
  const { api } = useAuth(); const qc = useQueryClient(); const toast = useToast();
  const [selected, setSelected] = useState<ChannelConnection | null>(null);
  const [form, setForm] = useState({ display_name: "", merchant_reference: "", follow_up_url: "" });
  const { data, isLoading, isError, refetch } = useQuery({ queryKey: ["erp", "channels"], queryFn: () => erpApi(api).channelConnections() });
  const conns = (data?.connections ?? []) as ChannelConnection[];
  const syncOne = useMutation({ mutationFn: (channel: string) => erpApi(api).syncChannel(channel), onSuccess: (r) => { qc.invalidateQueries({ queryKey: ["erp", "channels"] }); if (!r.ok) return toast.err(`${r.channel} 未完成验证：${(r.result as { error?: string })?.error ?? "请检查接入配置"}`); toast.ok(`${r.channel} 已完成验证`); }, onError: (e: Error) => toast.err(e.message || "验证失败") });
  const saveConnection = useMutation({ mutationFn: () => erpApi(api).saveChannelConnection(selected!.channel, { provider: selected!.channel, display_name: form.display_name, config: { merchant_reference: form.merchant_reference, ...(selected?.kind === "service" ? { follow_up_url: form.follow_up_url } : {}) } }), onSuccess: () => { qc.invalidateQueries({ queryKey: ["erp", "channels"] }); setSelected(null); toast.ok("接入信息已保存。完成平台授权后，点击“验证并同步”。"); }, onError: (e: Error) => toast.err(e.message || "保存失败") });
  useEffect(() => { if (selected) setForm({ display_name: selected.display_name || "", merchant_reference: "", follow_up_url: "" }); }, [selected]);
  const byKind = (kind: string) => conns.filter((connection) => connection.kind === kind);
  const self = conns.find((connection) => connection.channel === "self"); const external = byKind("external"); const supply = byKind("supply"); const other = conns.filter((connection) => !["self", "external", "supply"].includes(connection.kind)); const selectedMeta = selected && channelCopy(selected.channel);
  const rows = (items: ChannelConnection[]) => items.map((connection) => <ChannelRow key={connection.channel} connection={connection} onConfigure={setSelected} onSync={(channel) => syncOne.mutate(channel)} syncing={syncOne.isPending && syncOne.variables === connection.channel} />);
  return <div className="space-y-5">
    <PageHeader title="销售渠道" desc="配置渠道、完成一次远端验证后，才会启用刊登、订单或库存同步。" actions={<Link className="inline-flex items-center rounded-lg bg-accent px-3 py-2 text-sm font-medium text-white hover:opacity-90" to="/sourcing?tab=listing">进入刊登上货</Link>} />
    {isLoading ? <Card><Loading label="正在读取渠道状态…" /></Card> : isError ? <Card><ErrorBox msg="渠道加载失败" onRetry={() => refetch()} /></Card> : <>
      {self && <Card title="当前销售阵地" desc="自有商城由平台维护；可随时执行订单和库存核对。">{rows([self])}</Card>}
      <Card title="外部销售平台" desc="将商品刊登到第三方平台，并在验证后启用订单与库存同步。" actions={<span className="text-xs text-dim">{external.filter((c) => c.status === "connected").length}/{external.length} 已验证</span>}>{external.length ? rows(external) : <p className="py-3 text-sm text-dim">暂无可用的外部销售平台。</p>}</Card>
      <Card title="供货渠道" desc="先取得报价或商品预览；确认后才写入商品中心，不会自动上架。" actions={<Link className="text-sm text-accent hover:underline" to="/sourcing">进入货源采集</Link>}>{supply.length ? rows(supply) : <p className="py-3 text-sm text-dim">暂无供货渠道。</p>}</Card>
      {other.length > 0 && <Card title="服务与其他连接" desc="这类连接不会被当作销售渠道，也不会触发商品或订单同步。">{rows(other)}</Card>}
    </>}
    <Modal open={!!selected} onClose={() => setSelected(null)} title={selected ? `配置 ${selected.display_name || selected.channel}` : "配置渠道"}>{selected && selectedMeta && <div className="space-y-4"><div className="rounded-xl bg-surface p-3"><div className="flex items-center gap-2"><Badge tone={statusTone(selected.status)}>{STATUS_LABEL[selected.status] ?? selected.status}</Badge><span className="text-sm text-dim">{statusDetail(selected.status)}</span></div><p className="mt-2 text-sm text-main">{selectedMeta.summary}</p></div><div><p className="text-sm font-medium text-main">接入前请准备</p><ol className="mt-2 list-decimal space-y-1 pl-5 text-sm text-dim">{selectedMeta.requirements.map((item) => <li key={item}>{item}</li>)}</ol></div><div className="rounded-lg border border-border bg-surface/60 p-3 text-xs leading-5 text-dim">密钥、令牌和 Client Secret 仅能由平台密钥库配置；此页只保存店铺识别信息和安全的连接参数。保存不代表已接通，仍须完成远端验证。</div><Field label="本系统显示名称"><input className={inputCls} value={form.display_name} onChange={(event) => setForm({ ...form, display_name: event.target.value })} placeholder={selected.display_name || selected.channel} /></Field><Field label="商家账号 / 内部识别号"><input className={inputCls} value={form.merchant_reference} onChange={(event) => setForm({ ...form, merchant_reference: event.target.value })} placeholder="用于运营人员核对，不要填写令牌或密码" /></Field>{selected.kind === "service" && <Field label="供应商跟进回调地址 *"><input className={inputCls} type="url" value={form.follow_up_url} onChange={(event) => setForm({ ...form, follow_up_url: event.target.value })} placeholder="https://supplier.example.com/callback" /></Field>}<div className="flex justify-end gap-2 pt-2"><Button variant="ghost" onClick={() => setSelected(null)}>取消</Button><Button disabled={saveConnection.isPending || (selected.kind === "service" && !form.follow_up_url)} onClick={() => saveConnection.mutate()}>{saveConnection.isPending ? "保存中…" : "保存接入信息"}</Button></div></div>}</Modal>
  </div>;
}
