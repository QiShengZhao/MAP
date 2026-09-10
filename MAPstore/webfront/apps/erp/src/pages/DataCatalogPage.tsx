import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi } from "../api";
import { Badge, Card, Empty, ErrorBox, Loading, PageHeader, Table } from "../components/ui";

type Asset = Record<string, unknown> & { asset_id: string; name: string; asset_type: string };

export function DataCatalogPage() {
  const { api } = useAuth();
  const client = erpApi(api);
  const [query, setQuery] = useState("");
  const [type, setType] = useState("");
  const [selected, setSelected] = useState<Asset | null>(null);
  const assets = useQuery({
    queryKey: ["data-catalog", query, type],
    queryFn: () => client.dataCatalog({ q: query || undefined, asset_type: type || undefined }),
  });
  const lineage = useQuery({
    queryKey: ["data-catalog-lineage", selected?.asset_id],
    queryFn: () => client.dataCatalogLineage(selected!.asset_id),
    enabled: !!selected,
  });
  const rows = (assets.data?.assets ?? []) as Asset[];
  return (
    <div>
      <PageHeader title="数据资产目录" desc="指标口径、数据表、数据集与质量分的统一只读视图" />
      <Card>
        <div className="mb-4 flex flex-wrap gap-2">
          <input className="min-w-[220px] rounded-lg border border-border bg-panel px-3 py-2 text-sm" value={query}
            onChange={(e) => setQuery(e.target.value)} placeholder="搜索资产名称或定义…" />
          <select className="rounded-lg border border-border bg-panel px-3 py-2 text-sm" value={type} onChange={(e) => setType(e.target.value)}>
            <option value="">全部类型</option><option value="table">数据表</option><option value="metric">指标</option><option value="dataset">数据集</option>
          </select>
        </div>
        {assets.isLoading ? <Loading /> : assets.isError ? <ErrorBox msg="目录加载失败" onRetry={() => assets.refetch()} /> : rows.length === 0 ? <Empty label="暂无资产" /> :
          <Table rowKey={(r) => r.asset_id} rows={rows} onRowClick={setSelected} cols={[
            { key: "name", label: "资产", render: (r) => <span className="font-medium">{r.name}</span> },
            { key: "asset_type", label: "类型", render: (r) => <Badge>{r.asset_type}</Badge> },
            { key: "source", label: "来源", render: (r) => <span className="text-dim">{String(r.source ?? "—")}</span> },
            { key: "quality_score", label: "质量分", render: (r) => r.quality_score == null ? <span className="text-dim">—</span> : <Badge tone={Number(r.quality_score) >= 90 ? "accent" : "warn"}>{String(r.quality_score)}</Badge> },
          ]} />}
      </Card>
      {selected && <Card className="mt-5" title={selected.name} desc={String(selected.description ?? "")}
        actions={<button className="text-sm text-dim" onClick={() => setSelected(null)}>关闭</button>}>
        <div className="grid gap-4 md:grid-cols-2 text-sm">
          <div><p className="text-dim">指标维度</p><p className="mt-1">{(selected.dimensions as string[] | undefined)?.join(" / ") || "未声明"}</p></div>
          <div><p className="text-dim">依赖</p><p className="mt-1">{(selected.dependencies as string[] | undefined)?.join(" / ") || "无"}</p></div>
        </div>
        <div className="mt-4 border-t border-border pt-4"><p className="mb-2 text-xs text-dim">血缘边</p>
          {lineage.isLoading ? <Loading label="加载血缘…" /> : (lineage.data?.edges ?? []).length === 0 ? <Empty label="暂无血缘记录" /> :
            <div className="space-y-2">{lineage.data!.edges.map((edge, i) => <div key={i} className="rounded-lg bg-surface px-3 py-2 text-xs">{String(edge.src_type)}:{String(edge.src_id)} → {String(edge.dst_type)}:{String(edge.dst_id)} <span className="text-dim">({String(edge.edge_type)})</span></div>)}</div>}
        </div>
      </Card>}
    </div>
  );
}
