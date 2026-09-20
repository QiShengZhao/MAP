import { useState } from "react";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ErpProduct, type TaskRow } from "../api";
import { Badge, Card, Field, PageHeader, Pagination, Table, fmtTime, selectCls, statusTone, useToast } from "../components/ui";

const LANGS: Array<[string, string]> = [
  ["en", "English"], ["zh-CN", "简体中文"], ["zh-TW", "繁體中文"],
  ["ja", "日本語"], ["ko", "한국어"], ["de", "Deutsch"], ["fr", "Français"],
  ["es", "Español"], ["pt", "Português"], ["it", "Italiano"],
  ["nl", "Nederlands"], ["ru", "Русский"], ["pl", "Polski"],
  ["sv", "Svenska"], ["tr", "Türkçe"], ["ar", "العربية"], ["th", "ไทย"],
  ["vi", "Tiếng Việt"], ["id", "Bahasa Indonesia"], ["hi", "हिन्दी"],
  ["ms", "Bahasa Melayu"], ["he", "עברית"],
];
type Texts = Record<string, { title?: string; bullets?: string[] }>;

export function ListingPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [productId, setProductId] = useState("");
  const [action, setAction] = useState("publish");
  const [langs, setLangs] = useState<Set<string>>(new Set(["en"]));
  const [batchMode, setBatchMode] = useState(false);
  const [preview, setPreview] = useState<{ texts: Texts; active: string } | null>(null);
  const [page, setPage] = useState(1);

  const productsQ = useInfiniteQuery({
    queryKey: ["erp", "products-inf"],
    initialPageParam: 1,
    queryFn: ({ pageParam }) => erpApi(api).products({ page: pageParam, page_size: 50 }),
    getNextPageParam: (last, all) => (all.flatMap((p) => p.items).length < last.total ? all.length + 1 : undefined),
  });
  const productItems = productsQ.data?.pages.flatMap((p) => p.items) ?? [];
  const { data: tasks, isLoading: tLoading } = useQuery({ queryKey: ["erp", "listing", page], queryFn: () => erpApi(api).listingTasks({ page, page_size: 20 }) });

  const create = useMutation({
    mutationFn: () => erpApi(api).createListing({ product_id: productId, action, languages: [...langs] }),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["erp"] });
      const texts: Texts = {};
      if (r.listing?.title) texts[String(r.languages?.[0] ?? "en")] = r.listing;
      setPreview({ texts, active: String(r.languages?.[0] ?? "en") });
      toast.ok(`刊登完成（${r.status}）· ${r.languages?.length ?? 1} 语种`);
    },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "刊登失败"),
  });
  const retry = useMutation({
    mutationFn: (id: string) => erpApi(api).retryListing(id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["erp"] }); toast.ok("已重新提交刊登任务"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "重试失败"),
  });

  const toggle = (l: string) => {
    if (batchMode) return;
    const n = new Set(langs);
    n.has(l) ? n.delete(l) : n.add(l);
    if (n.size === 0) n.add("en");
    setLangs(n);
  };
  const toggleBatch = () => {
    const next = !batchMode;
    setBatchMode(next);
    setLangs(next ? new Set(LANGS.map(([c]) => c)) : new Set(["en"]));
  };
  const rows = tasks?.tasks ?? [];

  return (
    <div className="space-y-4">
      <PageHeader title="刊登上货" desc="由电商服务端处理多语种 Listing 与渠道上架；内容增强为可选能力" />
      <Card title="新建刊登任务" desc="勾选语种后由服务端逐语种处理；未配置内容增强时沿用商品原始字段，不标记为智能生成成功">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="商品 *" className="mb-0 min-w-[240px]">
            <select className={selectCls} value={productId} onChange={(e) => setProductId(e.target.value)}>
              <option value="">选择商品…</option>
              {productItems.map((p: ErpProduct) => (
                <option key={p.id} value={p.id}>{p.name}</option>
              ))}
            </select>
            {productsQ.hasNextPage && (
              <button type="button" className="mt-1 text-xs text-accent hover:underline" onClick={() => productsQ.fetchNextPage()}>
                {productsQ.isFetchingNextPage ? "加载中…" : "加载更多商品"}
              </button>
            )}
          </Field>
          <Field label="动作" className="mb-0">
            <select className={selectCls} value={action} onChange={(e) => setAction(e.target.value)}>
              <option value="publish">上架</option>
              <option value="update">更新</option>
              <option value="unpublish">下架</option>
            </select>
          </Field>
          <Field label="语种（可多选）" className="mb-0">
            <label className={`mb-2 flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-sm transition ${
              batchMode ? "border-accent bg-accent/5 text-accent" : "border-border bg-surface text-text"
            }`}>
              <span className={`flex h-4 w-4 items-center justify-center rounded-full border-2 ${batchMode ? "border-accent" : "border-dim"}`}>
                {batchMode && <span className="h-2 w-2 rounded-full bg-accent" />}
              </span>
              <input type="radio" className="sr-only" checked={batchMode} onChange={toggleBatch} />
              <span className="font-medium">多语言 Listing 批量处理</span>
              {batchMode && <span className="text-xs opacity-70">· 全部 {LANGS.length} 语种</span>}
            </label>
            <div className={`flex flex-wrap gap-1.5 ${batchMode ? "opacity-50" : ""}`}>
              {LANGS.map(([code, name]) => (
                <button key={code} type="button" onClick={() => toggle(code)}
                  className={`rounded-full px-2.5 py-1 text-xs transition ${
                    langs.has(code) ? "bg-accent text-white" : "bg-surface text-dim hover:text-text"
                  } ${batchMode ? "cursor-default" : ""}`}>
                  {name}
                </button>
              ))}
            </div>
          </Field>
          <Button disabled={!productId || create.isPending} onClick={() => create.mutate()}>
            {create.isPending ? "生成中…" : batchMode ? `批量生成全部 ${langs.size} 语种 Listing` : `执行刊登（${langs.size} 语种）`}
          </Button>
        </div>

        {preview && (
          <div className="mt-4 rounded-lg bg-accent/10 p-4">
            <div className="mb-2 flex items-center gap-1.5">
              <span className="text-xs text-dim">服务端返回预览</span>
              {Object.keys(preview.texts).map((l) => (
                <button key={l} onClick={() => setPreview({ ...preview, active: l })}
                  className={`rounded-full px-2 py-0.5 text-[11px] ${preview.active === l ? "bg-accent text-white" : "bg-surface text-dim"}`}>
                  {l}
                </button>
              ))}
            </div>
            {preview.texts[preview.active]?.title && (
              <>
                <p className="mb-2 text-sm font-semibold">{preview.texts[preview.active]!.title}</p>
                <ul className="list-inside list-disc text-xs text-dim">
                  {(preview.texts[preview.active]!.bullets ?? []).map((b, i) => <li key={i}>{b}</li>)}
                </ul>
              </>
            )}
          </div>
        )}
      </Card>

      <Table<TaskRow>
        rowKey={(t) => t.id}
        cols={[
          { key: "product", label: "商品 ID", render: (t) => <span className="text-dim">{t.product_id?.slice(0, 8)}…</span> },
          { key: "action", label: "动作", render: (t) => <Badge tone="neutral">{t.action}</Badge> },
           { key: "status", label: "状态", render: (t) => <Badge tone={statusTone(t.status)}>{t.status}</Badge> },
           { key: "attempts", label: "执行", render: (t) => t.status === "failed"
             ? <Button variant="ghost" disabled={retry.isPending || (t.attempts ?? 0) >= (t.max_attempts ?? 3)} onClick={() => retry.mutate(t.id)}>重试 {t.attempts ?? 0}/{t.max_attempts ?? 3}</Button>
             : <span className="text-dim">{t.attempts ?? 0} 次</span> },
          { key: "published", label: "上架", render: (t) => t.published
            ? <Badge tone="accent">已上架 {t.target_channel === "self" || t.target_channel === "own_shop" ? "自有 shop" : (t.target_channel ?? "")}</Badge>
            : <span className="text-dim">—</span> },
          { key: "langs", label: "语种", render: (t) => {
            const res = t.result_json as Texts | undefined;
            const ls = Object.keys(res ?? {});
            return ls.length > 0 ? <span className="text-dim">{ls.join(", ")}</span> : <span className="text-dim">—</span>;
          } },
          { key: "title", label: "生成标题（首语种）", render: (t) => {
            const res = t.result_json as Texts | undefined;
            const first = res && Object.values(res)[0] as { title?: string } | undefined;
            return <span className="max-w-[240px] truncate text-dim">{first?.title ?? "—"}</span>;
          } },
          { key: "created", label: "时间", render: (t) => fmtTime(t.created_at) },
        ]}
        rows={rows}
        loading={tLoading}
        empty="暂无刊登任务"
      />
      <Pagination page={page} pageSize={20} total={tasks?.total ?? 0} onPage={setPage} />
    </div>
  );
}
