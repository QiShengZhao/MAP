import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type IdentityLinkOffer } from "../api";
import { Card, ErrorBox, Loading } from "./ui";
import { Button } from "@shop/shared";

const emptyEvidence = { gtin: "", brand: "", mpn: "", binding_id: "", target_master_id: "", review_note: "" };

function evidenceFor(offer?: IdentityLinkOffer) {
  return offer?.match_evidence && Object.keys(offer.match_evidence).length
    ? JSON.stringify(offer.match_evidence, null, 2)
    : JSON.stringify(emptyEvidence, null, 2);
}

export function IdentityLinkGovernancePanel() {
  const { api } = useAuth();
  const client = erpApi(api);
  const queryClient = useQueryClient();
  const links = useQuery({ queryKey: ["identity-link-governance"], queryFn: client.identityLinks, retry: false });
  const [selectedId, setSelectedId] = useState("");
  const [targetId, setTargetId] = useState("");
  const [basis, setBasis] = useState<"gtin" | "brand_mpn" | "platform_binding">("gtin");
  const [evidence, setEvidence] = useState(evidenceFor());
  const [reason, setReason] = useState("");
  const [history, setHistory] = useState<unknown[] | null>(null);
  const [localError, setLocalError] = useState("");
  const selected = links.data?.offers.find(item => item.id === selectedId);

  useEffect(() => {
    const first = links.data?.offers[0];
    if (!selectedId && first) setSelectedId(first.id);
  }, [links.data?.offers, selectedId]);

  useEffect(() => {
    if (!selected) return;
    setTargetId(selected.catalog_product_id || links.data?.masters[0]?.id || "");
    setBasis(selected.match_basis || "gtin");
    setEvidence(evidenceFor(selected));
    setReason("");
    setHistory(null);
  }, [selected?.id, selected?.version]);

  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["identity-link-governance"] });
  const merge = useMutation({
    mutationFn: async () => {
      if (!selected || !targetId || !reason.trim()) throw new Error("请选择目标主档并填写归并原因");
      let parsed: Record<string, unknown>;
      try { parsed = JSON.parse(evidence); } catch { throw new Error("同款证据必须是合法 JSON"); }
      return client.mergeIdentityLink({ offer_id: selected.id, catalog_product_id: targetId,
        expected_version: selected.version, match_basis: basis, match_evidence: parsed, reason: reason.trim() });
    },
    onSuccess: () => { setLocalError(""); refresh(); },
    onError: error => setLocalError(error instanceof Error ? error.message : "归并失败；当前关联未改变，请重试。"),
  });
  const unmerge = useMutation({
    mutationFn: async () => {
      if (!selected || !reason.trim()) throw new Error("解除归并必须填写原因");
      return client.unmergeIdentityLink(selected.id, { expected_version: selected.version, reason: reason.trim() });
    },
    onSuccess: () => { setLocalError(""); refresh(); },
    onError: error => setLocalError(error instanceof Error ? error.message : "解除归并失败；当前关联未改变，请重试。"),
  });

  if (links.isLoading) return <Loading />;
  if (links.isError) return <ErrorBox msg="同款归并数据暂时无法加载；平台主档与 Offer 关联未改变。" onRetry={() => { void links.refetch(); }} />;
  const offers = links.data?.offers ?? [];
  return <section role="region" aria-label="同款归并治理" className="space-y-5">
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div><h2 className="text-lg font-semibold">同款归并治理</h2><p className="mt-1 max-w-3xl text-sm text-dim">仅平台管理员可操作。标题相似不会自动归并；必须提供 GTIN、品牌 + MPN 或平台人工绑定证据。每次归并/解除都保留操作者、原因、快照和版本。</p></div>
        <span className="rounded-full bg-amber-50 px-3 py-1 text-xs text-amber-800">平台范围 · 桌面 ERP</span>
      </div>
    </Card>
    <Card>
      {!offers.length ? <p className="text-sm text-dim">暂无 Offer 关联记录。</p> : <div className="grid gap-5 xl:grid-cols-[minmax(18rem,0.8fr)_minmax(28rem,1.2fr)]">
        <div>
          <label className="text-sm font-medium">选择精确卖家 SKU</label>
          <select className="mt-2 w-full rounded-lg border border-border bg-panel px-3 py-2 text-sm" value={selectedId} onChange={event => setSelectedId(event.target.value)}>
            {offers.map(item => <option key={item.id} value={item.id}>{item.seller_name || item.shop || item.seller_tenant_id} · {item.product_id} · {item.variant_id || "无变体"} · v{item.version}</option>)}
          </select>
          {selected && <dl className="mt-4 space-y-2 rounded-lg bg-surface p-4 text-sm">
            <div><dt className="text-dim">Seller / tenant</dt><dd className="break-all">{selected.shop || "未知店铺"} · {selected.seller_tenant_id}</dd></div>
            <div><dt className="text-dim">精确商品 / SKU</dt><dd className="break-all">{selected.product_id} / {selected.variant_id || "SPU 无变体"}</dd></div>
            <div><dt className="text-dim">当前主档</dt><dd className="break-all">{selected.master?.title || selected.catalog_product_id}</dd></div>
            <div><dt className="text-dim">当前证据</dt><dd>{selected.match_basis || "legacy approval · 未完成证据化归并"}</dd></div>
          </dl>}
        </div>
        {selected && <div className="space-y-4">
          <label className="block text-sm font-medium">目标平台主档<select className="mt-2 w-full rounded-lg border border-border bg-panel px-3 py-2" value={targetId} onChange={event => setTargetId(event.target.value)}>{(links.data?.masters ?? []).map(master => <option key={master.id} value={master.id}>{master.title} · {master.brand} {master.model} · {master.specification}</option>)}</select></label>
          <label className="block text-sm font-medium">同款依据<select className="mt-2 w-full rounded-lg border border-border bg-panel px-3 py-2" value={basis} onChange={event => setBasis(event.target.value as typeof basis)}><option value="gtin">GTIN / 条码</option><option value="brand_mpn">品牌 + MPN</option><option value="platform_binding">平台人工绑定</option></select></label>
          <label className="block text-sm font-medium">可审计证据 JSON<textarea className="mt-2 min-h-36 w-full rounded-lg border border-border bg-panel px-3 py-2 font-mono text-xs" value={evidence} onChange={event => setEvidence(event.target.value)} aria-label="可审计证据 JSON" /></label>
          <p className="text-xs text-dim">GTIN 必须匹配当前变体 barcode；品牌 + MPN 必须来自当前商品属性；人工绑定必须包含 `binding_id`、目标主档 ID 和复核说明。</p>
          <label className="block text-sm font-medium">操作原因<textarea className="mt-2 min-h-20 w-full rounded-lg border border-border bg-panel px-3 py-2" value={reason} onChange={event => setReason(event.target.value)} placeholder="必须填写归并或解除原因" maxLength={1000} aria-label="归并操作原因" /></label>
          {(localError || merge.isError || unmerge.isError) && <p role="alert" className="rounded-lg border border-err/30 bg-err/5 px-3 py-2 text-sm text-err">{localError || "操作失败；版本冲突时请刷新当前 Offer 后重试。"}</p>}
          <div className="flex flex-wrap gap-3"><Button disabled={!reason.trim() || !targetId || merge.isPending} onClick={() => merge.mutate()}>确认归并 / 更新关联</Button><Button variant="ghost" disabled={!selected.match_basis || !reason.trim() || unmerge.isPending} onClick={() => unmerge.mutate()}>解除归并</Button><Button variant="ghost" onClick={async () => { try { setHistory((await client.identityLinkHistory(selected.id)).history); } catch { setLocalError("归并治理历史加载失败；当前数据未改变。"); } }}>查看归并历史</Button></div>
          {history && <div className="max-h-72 overflow-auto rounded-lg border border-border bg-surface p-3 text-xs"><h3 className="font-semibold">归并治理历史</h3>{history.map((item: any) => <div key={item.id} className="border-b border-border py-3 last:border-0"><p><strong>{item.action === "merged" ? "归并" : "解除归并"}</strong> · {item.created_at} · 操作者 {item.reviewed_by}</p><p className="mt-1 text-dim">{item.reason} · {item.match_basis} · v{item.expected_version} → v{item.resulting_version}</p><details className="mt-1"><summary className="cursor-pointer">查看前后快照</summary><pre className="mt-2 whitespace-pre-wrap">{JSON.stringify({ before: item.before_snapshot, after: item.after_snapshot }, null, 2)}</pre></details></div>)}</div>}
        </div>}
      </div>}
    </Card>
  </section>;
}
