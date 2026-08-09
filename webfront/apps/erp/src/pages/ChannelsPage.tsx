import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, useAuth } from "@map/shared";
import { Link } from "react-router-dom";
import { erpApi, type ChannelConnection } from "../api";
import {
  Badge, Card, PageHeader, Table, fmtTime, inputCls, selectCls, useToast,
} from "../components/ui";

const CHANNEL_KIND: Record<string, string> = {
  self: "自有商城 · 双向打通（上架/订单回流/库存核对）",
  "1688": "供货源 · 拉取 offer → AI 选品入库",
  alibaba: "供货源 · 拉取 offer → AI 选品入库",
  factory: "供货源 · 拉取 offer → AI 选品入库",
  wholesaler: "供货源 · 拉取 offer → AI 选品入库",
  amazon: "外部销售平台 · 刊登/拉单/库存同步（需配置 Amazon SP-API 凭据）",
  temu: "外部销售平台 · 刊登/拉单/库存同步（需配置 Temu 开放平台凭据）",
  tiktok: "外部销售平台 · 刊登/拉单/库存同步（需配置 TikTok Shop 凭据）",
};

export function ChannelsPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["erp", "channels"],
    queryFn: () => erpApi(api).channelConnections(),
  });

  const syncOne = useMutation({
    mutationFn: (channel: string) => erpApi(api).syncChannel(channel),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["erp", "channels"] });
      const cnt = (r.result as any)?.count ?? (r.result as any)?.runs?.length;
      toast.ok(`${r.channel} 同步完成（${r.status}）` +
        (cnt != null ? `，处理 ${cnt} 项` : ""));
    },
    onError: (e: any) => toast.err(e?.message ?? "同步失败"),
  });

  const [distChannel, setDistChannel] = useState("self");
  const [langs, setLangs] = useState("en");
  const [onlyInactive, setOnlyInactive] = useState(true);
  const [fromSource, setFromSource] = useState("");
  const [lastRun, setLastRun] = useState<string | null>(null);

  const runDist = useMutation({
    mutationFn: () => erpApi(api).runDistribution({
      channel: distChannel,
      langs: langs.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean),
      only_inactive: onlyInactive,
      from_source_channel: fromSource.trim() || undefined,
    }),
    onSuccess: (r) => {
      setLastRun(r.run_id);
      if (r.run_id) {
        toast.ok(`已生成分发任务 ${r.items} 件，待人工审批`);
      } else {
        toast.ok("没有匹配的商品需要分发");
      }
    },
    onError: (e: any) => toast.err(e?.message ?? "分发失败"),
  });

  const conns = (data?.connections ?? []) as ChannelConnection[];

  return (
    <div className="space-y-4">
      <PageHeader
        title="渠道与分发"
        desc="打通自有商城与各个供货/销售平台体系，AI 自动选品、生成 listing 并铺货（关键动作需人工审批）"
      />

      <Card title="已接入渠道" desc="点击「同步」触发对应连接器的双向打通或供货源拉取">
        <Table<ChannelConnection>
          rowKey={(c) => c.channel}
          loading={isLoading}
          error={isError ? "渠道加载失败" : null}
          onRetry={() => refetch()}
          empty="暂无渠道，先到供应商/采集页接入供货源"
          cols={[
            { key: "channel", label: "渠道", render: (c) => (
              <div>
                <b>{c.display_name || c.channel}</b>
                <div className="text-xs text-dim">{c.channel}</div>
              </div>
            ) },
            { key: "provider", label: "连接器", render: (c) => (
              <span className="text-xs">{c.provider || "—"}</span>
            ) },
            { key: "status", label: "状态", render: (c) => (
              <Badge tone={c.status === "connected" ? "accent"
                : c.status === "error" ? "err" : "neutral"}>{c.status}</Badge>
            ) },
            { key: "kind", label: "类型/能力", render: (c) => (
              <span className="text-xs text-dim">{CHANNEL_KIND[c.channel] ?? "—"}</span>
            ) },
            { key: "last_sync_at", label: "最近同步", render: (c) => (
              <span className="text-xs">{fmtTime(c.last_sync_at)}</span>
            ) },
            { key: "op", label: "操作", render: (c) => (
              <Button variant="ghost" disabled={syncOne.isPending}
                onClick={() => syncOne.mutate(c.channel)}>
                {syncOne.isPending && syncOne.variables === c.channel ? "同步中…" : "同步"}
              </Button>
            ) },
          ]}
          rows={conns}
        />
        {conns.some((c) => c.last_error) && (
          <div className="mt-3 space-y-1 text-xs text-err">
            {conns.filter((c) => c.last_error).map((c) => (
              <div key={c.channel}>{c.channel}：{c.last_error}</div>
            ))}
          </div>
        )}
      </Card>

      <Card title="AI 铺货分发" desc="选取商品 → AI 生成 listing → 产出待审批的铺货计划（审批后上架）">
        <div className="grid gap-3 md:grid-cols-2">
          <div>
            <label className="mb-1 block text-xs text-dim">目标渠道</label>
            <select className={selectCls} value={distChannel}
              onChange={(e) => setDistChannel(e.target.value)}>
              <option value="self">自有商城 self</option>
              <option value="1688">1688</option>
              <option value="alibaba">Alibaba</option>
              <option value="amazon">Amazon</option>
              <option value="temu">Temu</option>
              <option value="tiktok">TikTok Shop</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-xs text-dim">语种（逗号分隔）</label>
            <input className={inputCls} value={langs}
              onChange={(e) => setLangs(e.target.value)} placeholder="en,ja,ko" />
          </div>
          <div>
            <label className="mb-1 block text-xs text-dim">仅铺未上架商品</label>
            <label className="flex h-[38px] items-center gap-2 text-sm">
              <input type="checkbox" checked={onlyInactive}
                onChange={(e) => setOnlyInactive(e.target.checked)} />
              是（取消则包含已上架）
            </label>
          </div>
          <div>
            <label className="mb-1 block text-xs text-dim">仅取某供货源（可选）</label>
            <input className={inputCls} value={fromSource}
              onChange={(e) => setFromSource(e.target.value)}
              placeholder="如 1688，留空表示全部" />
          </div>
        </div>
        <div className="mt-3 flex items-center gap-3">
          <Button disabled={runDist.isPending} onClick={() => runDist.mutate()}>
            {runDist.isPending ? "生成中…" : "运行 AI 分发"}
          </Button>
          {lastRun && (
            <Link to="/agent" className="text-sm text-accent hover:underline">
              查看分发任务 {lastRun.slice(0, 8)}…（去审批）
            </Link>
          )}
        </div>
      </Card>
    </div>
  );
}
