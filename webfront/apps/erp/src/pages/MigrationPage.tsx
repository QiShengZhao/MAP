import { useState } from "react";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type CategoryRow, type ErpProduct, type TaskRow } from "../api";
import { Badge, Card, Field, PageHeader, Pagination, Table, fmtTime, inputCls, statusTone, useToast } from "../components/ui";

export function MigrationPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [picks, setPicks] = useState<Set<string>>(new Set());
  const [targetCategory, setTargetCategory] = useState("");
  const [name, setName] = useState("");
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(1);

  const productsQ = useInfiniteQuery({
    queryKey: ["erp", "products-inf"],
    initialPageParam: 1,
    queryFn: ({ pageParam }) => erpApi(api).products({ page: pageParam, page_size: 50 }),
    getNextPageParam: (last, all) => (all.flatMap((p) => p.items).length < last.total ? all.length + 1 : undefined),
  });
  const productItems = productsQ.data?.pages.flatMap((p) => p.items) ?? [];
  const { data: cats } = useQuery({ queryKey: ["erp", "categories"], queryFn: () => erpApi(api).categories() });
  const { data: tasks } = useQuery({ queryKey: ["erp", "migration", page], queryFn: () => erpApi(api).migrationTasks({ page, page_size: 20 }) });

  const create = useMutation({
    mutationFn: () => erpApi(api).createMigration({ name, source_product_ids: [...picks], target_category_id: targetCategory }),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: ["erp"] }); toast.ok(`搬家完成，复制 ${r.migrated_count} 个商品`); setOpen(false); setPicks(new Set()); setName(""); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "搬家失败"),
  });

  const toggle = (id: string) => {
    const n = new Set(picks);
    n.has(id) ? n.delete(id) : n.add(id);
    setPicks(n);
  };

  return (
    <div className="space-y-4">
      <PageHeader title="数据搬家" desc="把源商品复制到目标分类（复制品默认下架，需在刊登模块上架）"
        actions={<Button disabled={picks.size === 0} onClick={() => setOpen(true)}>搬家已选 {picks.size} 个</Button>} />
      <Card title="选择源商品" desc="勾选要复制的商品">
        <div className="grid max-h-96 gap-1 overflow-y-auto sm:grid-cols-2">
          {productItems.map((p: ErpProduct) => (
            <label key={p.id} className="flex cursor-pointer items-center gap-2 rounded-lg bg-surface px-3 py-2 text-sm transition hover:border-accent">
              <input type="checkbox" checked={picks.has(p.id)} onChange={() => toggle(p.id)} />
              <span className="truncate">{p.name}</span>
            </label>
          ))}
          {productItems.length === 0 && !productsQ.isLoading && (
            <p className="col-span-2 py-8 text-center text-sm text-dim">暂无商品</p>
          )}
        </div>
        {productsQ.hasNextPage && (
          <div className="mt-2 flex justify-center">
            <Button variant="ghost" disabled={productsQ.isFetchingNextPage} onClick={() => productsQ.fetchNextPage()}>
              {productsQ.isFetchingNextPage ? "加载中…" : "加载更多商品"}
            </Button>
          </div>
        )}
      </Card>
      <Table<TaskRow>
        rowKey={(t) => t.id}
        cols={[
          { key: "name", label: "任务", render: (t) => <span className="font-medium">{t.name}</span> },
          { key: "status", label: "状态", render: (t) => <Badge tone={statusTone(t.status)}>{t.status}</Badge> },
          { key: "count", label: "已复制", render: (t) => t.migrated_count ?? 0 },
          { key: "created", label: "时间", render: (t) => fmtTime(t.created_at) },
        ]}
        rows={tasks?.tasks ?? []}
        empty="暂无搬家记录"
      />
      <Pagination page={page} pageSize={20} total={tasks?.total ?? 0} onPage={setPage} />

      {open && (
        <div className="fixed inset-0 z-30 grid place-items-center bg-black/50 p-6" onClick={() => setOpen(false)}>
          <div className="w-full max-w-md rounded-xl border border-border bg-panel p-6" onClick={(e) => e.stopPropagation()}>
            <h2 className="mb-4 text-base font-semibold">确认搬家（{picks.size} 个商品）</h2>
            <Field label="任务名称"><input className={inputCls} value={name} placeholder="可选"
              onChange={(e) => setName(e.target.value)} /></Field>
            <Field label="目标分类">
              <select className={inputCls} value={targetCategory} onChange={(e) => setTargetCategory(e.target.value)}>
                <option value="">不迁移分类（保持原分类）</option>
                {(cats?.categories ?? []).map((c: CategoryRow) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </Field>
            <div className="mt-4 flex justify-end gap-2">
              <Button variant="ghost" onClick={() => setOpen(false)}>取消</Button>
              <Button onClick={() => create.mutate()}>确认搬家</Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
