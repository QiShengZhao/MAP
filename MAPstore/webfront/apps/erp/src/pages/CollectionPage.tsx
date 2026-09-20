import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type TaskRow } from "../api";
import { Badge, Card, Field, PageHeader, Pagination, Table, fmtTime, inputCls, statusTone, useToast } from "../components/ui";

export function CollectionPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [sourceUrl, setSourceUrl] = useState("");
  const [rawText, setRawText] = useState("");
  const [page, setPage] = useState(1);

  const { data, isLoading } = useQuery({ queryKey: ["erp", "collection", page], queryFn: () => erpApi(api).collectionTasks({ page, page_size: 20 }) });
  const create = useMutation({
    mutationFn: () => erpApi(api).createCollection({ source_channel: "self", source_url: sourceUrl, raw_text: rawText }),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["erp", "collection"] });
      if (r.product_id) toast.ok("采集成功，已生成商品草稿");
      else toast.err("未能解析商品字段，请补充更完整的商品文本");
    },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "采集失败"),
  });

  return (
    <div className="space-y-4">
      <PageHeader title="数据采集" desc="粘贴商品页文本 → AI 解析名称/价格/描述/图片/规格 → 生成商品草稿" />
      <Card title="新建采集任务" desc="来源链接可选，文本越完整解析越准">
        <Field label="来源链接"><input className={inputCls} value={sourceUrl} placeholder="https://…（可选）"
          onChange={(e) => setSourceUrl(e.target.value)} /></Field>
        <Field label="商品页文本 *">
          <textarea rows={5} className={inputCls} value={rawText} placeholder="粘贴商品标题、价格、描述、规格等文本…"
            onChange={(e) => setRawText(e.target.value)} />
        </Field>
        <Button disabled={!rawText.trim() || create.isPending} onClick={() => create.mutate()}>
          {create.isPending ? "解析中…" : "开始采集（AI 解析）"}
        </Button>
      </Card>
      <Table<TaskRow>
        rowKey={(t) => t.id}
        cols={[
          { key: "source", label: "来源", render: (t) => <span className="font-medium">{t.source_channel}</span> },
          { key: "url", label: "链接", render: (t) => <span className="max-w-[220px] truncate text-dim">{t.source_url || "—"}</span> },
          { key: "status", label: "状态", render: (t) => <Badge tone={statusTone(t.status)}>{t.status}</Badge> },
          { key: "result", label: "结果", render: (t) => (
            t.product_id
              ? <span className="text-accent">已生成商品 {t.product_id.slice(0, 8)}…</span>
              : <span className="text-dim">{t.error || "—"}</span>) },
          { key: "created", label: "时间", render: (t) => fmtTime(t.created_at) },
        ]}
        rows={data?.tasks ?? []}
        loading={isLoading}
        empty="暂无采集任务"
      />
      <Pagination page={page} pageSize={20} total={data?.total ?? 0} onPage={setPage} />
    </div>
  );
}
