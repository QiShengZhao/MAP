import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type TrendPoint } from "../api";
import { Badge, Card, PageHeader, Stat, fmtMoney, statusTone, useToast } from "../components/ui";

function TrendChart({ points }: { points: TrendPoint[] }) {
  const max = Math.max(...points.map((p) => p.gmv_cents), 1);
  const w = 640, h = 180, pad = 8;
  const bw = (w - pad * 2) / points.length;
  return (
    <div className="w-full">
      <svg viewBox={`0 0 ${w} ${h}`} className="w-full">
        {[0.25, 0.5, 0.75, 1].map((r) => (
          <line key={r} x1={pad} x2={w - pad} y1={h - pad - (h - pad * 2) * r}
            y2={h - pad - (h - pad * 2) * r} stroke="#2a3142" strokeWidth="1" />
        ))}
        {points.map((p, i) => {
          const bh = Math.max(((p.gmv_cents || 0) / max) * (h - pad * 2 - 24), 2);
          const x = pad + i * bw + bw * 0.18;
          const y = h - pad - bh;
          return (
            <g key={i}>
              <rect x={x} y={y} width={bw * 0.64} height={bh} rx="3" fill={p.gmv_cents > 0 ? "#4f8cff" : "#2a3142"} />
              <text x={x + bw * 0.32} y={h - pad + 12} textAnchor="middle" fontSize="10" fill="#8b93a7">
                {p.date}
              </text>
              {p.gmv_cents > 0 && (
                <text x={x + bw * 0.32} y={y - 4} textAnchor="middle" fontSize="10" fill="#8b93a7">
                  {(p.gmv_cents / 100).toFixed(0)}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      <p className="mt-1 text-center text-xs text-dim">近 7 日 GMV（USD）</p>
    </div>
  );
}

export function DashboardPage() {
  const { api } = useAuth();
  const { data: ov } = useQuery({ queryKey: ["erp", "overview"], queryFn: () => erpApi(api).statsOverview() });
  const { data: trend } = useQuery({ queryKey: ["erp", "trend"], queryFn: () => erpApi(api).statsTrend(7) });
  const { data: commerce } = useQuery({ queryKey: ["erp", "commerce-overview"], queryFn: () => erpApi(api).commerceOverview() });
  const { data: connections } = useQuery({ queryKey: ["erp", "channel-connections"], queryFn: () => erpApi(api).channelConnections() });
  const qc = useQueryClient();
  const toast = useToast();
  const sync = useMutation({
    mutationFn: (channel: string) => erpApi(api).syncChannel(channel),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["erp", "channel-connections"] }); toast.ok("同步请求已提交"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "同步请求失败"),
  });
  const top = ov?.top_products ?? [];

  return (
    <div className="space-y-4">
      <PageHeader title="运营总览" desc="一站式跨境电商运营工作台" />
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="30 日销量" value={ov?.sold_30d ?? 0} sub="近 30 天成交件数" to="/stats" />
        <Stat label="30 日 GMV" value={fmtMoney(ov?.gmv_cents ?? 0)} sub="近 30 天销售额" to="/stats" />
        <Stat label="30 日预估利润" value={fmtMoney(ov?.profit_cents ?? 0)} sub="GMV − 采购成本" to="/stats" />
        <Stat label="待处理刊登" value={ov?.pending_listing_tasks ?? 0} sub="排队中的刊登任务" to="/listing" />
      </div>

      <Card title="自有商店渠道" desc="商品、库存与订单实时汇总">
        <div className="grid grid-cols-2 gap-3 text-sm md:grid-cols-6">
          <div><p className="text-dim">在售商品</p><p className="mt-1 text-lg font-semibold">{commerce?.products.active ?? 0}</p></div>
          <div><p className="text-dim">可用库存</p><p className="mt-1 text-lg font-semibold">{commerce?.inventory.available ?? 0}</p></div>
          <div><p className="text-dim">预占库存</p><p className="mt-1 text-lg font-semibold text-accent">{commerce?.inventory.reserved ?? 0}</p></div>
          <div><p className="text-dim">待履约</p><p className="mt-1 text-lg font-semibold">{commerce?.orders.awaiting_fulfillment ?? 0}</p></div>
          <div><p className="text-dim">运输中</p><p className="mt-1 text-lg font-semibold">{commerce?.orders.in_transit ?? 0}</p></div>
          <div><p className="text-dim">异常任务</p><p className="mt-1 text-lg font-semibold text-err">{(commerce?.exceptions.failed_listing ?? 0) + (commerce?.exceptions.failed_collection ?? 0)}</p></div>
        </div>
      </Card>

      <Card title="渠道连接" desc="连接状态与能力声明">
        <div className="space-y-2">
          {(connections?.connections ?? []).map((c) => (
            <div key={c.channel} className="flex items-center justify-between rounded-lg bg-surface px-3 py-2 text-sm">
              <div><span className="font-medium">{c.display_name}</span><span className="ml-2 text-xs text-dim">{c.provider}</span><span className="ml-2 inline-flex gap-1">{Object.entries(c.capabilities).filter(([, enabled]) => enabled).map(([capability]) => <span key={capability} className="rounded-full bg-accent/10 px-1.5 py-0.5 text-[10px] text-accent">{capability}</span>)}</span></div>
              <div className="flex items-center gap-2"><Badge tone={statusTone(c.status)}>{c.status}</Badge><Button variant="ghost" onClick={() => sync.mutate(c.channel)}>同步</Button></div>
            </div>
          ))}
        </div>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="销售趋势" desc="本店铺订单按日聚合">
          {trend ? <TrendChart points={trend.trend} /> : <div className="py-12 text-center text-sm text-dim">加载中…</div>}
        </Card>
        <Card title="快捷入口">
          <div className="grid grid-cols-2 gap-2">
            {[
              ["补货建议", "/purchase"], ["打单发货", "/fulfillment"],
              ["刊登上货", "/listing"], ["数据采集", "/collection"],
              ["库存预警", "/inventory"], ["数据搬家", "/migration"],
              ["商品管理", "/products"], ["智能问数", "/stats"],
            ].map(([label, to]) => (
              <Link key={to} to={to}
                className="rounded-lg border border-border bg-surface px-4 py-3 text-sm transition hover:border-accent">
                {label}
              </Link>
            ))}
          </div>
        </Card>
      </div>

      <Card title="爆款 TOP 10" desc="近 30 日 GMV 排行">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border text-left text-xs text-dim">
              <th className="px-2 py-2">#</th><th className="px-2 py-2">商品</th>
              <th className="px-2 py-2">销量</th><th className="px-2 py-2">GMV</th><th className="px-2 py-2">预估利润</th>
            </tr>
          </thead>
          <tbody>
            {top.map((p, i) => (
              <tr key={i} className="border-b border-border last:border-0">
                <td className="px-2 py-2 text-dim">{i + 1}</td>
                <td className="px-2 py-2 font-medium">{p.name}</td>
                <td className="px-2 py-2">{p.sold}</td>
                <td className="px-2 py-2">{fmtMoney(p.gmv_cents)}</td>
                <td className="px-2 py-2">{fmtMoney(p.profit_cents)}</td>
              </tr>
            ))}
            {top.length === 0 && (
              <tr><td colSpan={5} className="px-2 py-8 text-center text-sm text-dim">暂无销售数据，先去上架商品吧</td></tr>
            )}
          </tbody>
        </table>
      </Card>
    </div>
  );
}
