import { useState } from "react";
import { useInventoryCommand } from "../lib/inventory-command";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ErpInventoryRow, type ErpWarehouse } from "../api";
import { Badge, Card, Empty, Field, Loading, Modal, PageHeader, Pagination, Table, fmtTime, inputCls, selectCls, useToast } from "../components/ui";

export function InventoryPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const movementCommand = useInventoryCommand();
  const transferCommand = useInventoryCommand();
  const [mv, setMv] = useState({ product_id: "", variant_id: "", qty: 1, type: "in", reason: "" });
  const [transfer, setTransfer] = useState({ product_id: "", variant_id: "", qty: 1, from: "", to: "", reason: "" });
  const [transferOpen, setTransferOpen] = useState(false);
  const [showMovements, setShowMovements] = useState(false);
  const [whOpen, setWhOpen] = useState(false);
  const [whForm, setWhForm] = useState({ name: "", code: "", region: "", is_default: false });
  const [editingWh, setEditingWh] = useState<ErpWarehouse | null>(null);
  const [keyword, setKeyword] = useState("");
  const [warehouseId, setWarehouseId] = useState("");
  const [lowStockOnly, setLowStockOnly] = useState(false);
  const [page, setPage] = useState(1);
  const [mvPage, setMvPage] = useState(1);

  const { data: inv, isLoading, isError, refetch } = useQuery({
    queryKey: ["erp", "inventory", keyword, warehouseId, lowStockOnly, page],
    queryFn: () => erpApi(api).inventory({
      keyword: keyword || undefined, warehouse_id: warehouseId || undefined,
      low_stock_only: lowStockOnly, page, page_size: 20,
    }),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
  const productsQ = useInfiniteQuery({
    queryKey: ["erp", "products-inf"],
    initialPageParam: 1,
    queryFn: ({ pageParam }) => erpApi(api).products({ page: pageParam, page_size: 50 }),
    getNextPageParam: (last, all) => (all.flatMap((p) => p.items).length < last.total ? all.length + 1 : undefined),
  });
  const productItems = productsQ.data?.pages.flatMap((p) => p.items) ?? [];
  const { data: whs } = useQuery({ queryKey: ["erp", "warehouses"], queryFn: () => erpApi(api).warehouses() });
  const { data: low, isLoading: lowLoading, isError: lowError } = useQuery({
    queryKey: ["erp", "lowstock"], queryFn: () => erpApi(api).lowStock(),
    refetchInterval: 15_000, refetchIntervalInBackground: false,
  });
  const { data: moves } = useQuery({
    queryKey: ["erp", "movements", mvPage],
    queryFn: () => erpApi(api).movements({ page: mvPage, page_size: 20 }),
    enabled: showMovements,
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp"] });
  const mvProduct = useQuery({queryKey: ["erp", "product", mv.product_id], queryFn: () => erpApi(api).product(mv.product_id), enabled: !!mv.product_id});
  const transferProduct = useQuery({queryKey: ["erp", "product", transfer.product_id], queryFn: () => erpApi(api).product(transfer.product_id), enabled: !!transfer.product_id});
  const snapshot = useQuery({queryKey: ["erp", "inventory-snapshot", mv.product_id, mv.variant_id],
    queryFn: () => erpApi(api).inventorySnapshot({product_id: mv.product_id, variant_id: mv.variant_id || undefined}),
    enabled: !!mv.product_id && !!mvProduct.data && (!mvProduct.data.variants.length || !!mv.variant_id), retry: false, refetchOnWindowFocus: false});
  const doMv = useMutation({
    mutationFn: (b: Record<string, unknown>) => movementCommand.run({...b, ...(mv.type === "adjust" ? {expected_qty: snapshot.data?.qty, expected_locked_qty: snapshot.data?.locked_qty} : {})}, erpApi(api).movement),
    onSuccess: () => { invalidate(); setMv(old => ({...old, qty: 1, reason: ""})); toast.ok("库存已变更，商城同步处理中"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "操作失败"),
  });
  const doTransfer = useMutation({
    mutationFn: (b: Record<string, unknown>) => transferCommand.run(b, erpApi(api).transfer),
    onSuccess: () => { invalidate(); toast.ok("调拨完成"); setTransfer({ product_id: "", variant_id: "", qty: 1, from: "", to: "", reason: "" }); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "调拨失败"),
  });
  const saveWarehouse = useMutation({
    mutationFn: (b: Record<string, unknown>) => editingWh
      ? erpApi(api).updateWarehouse(editingWh.id, b)
      : erpApi(api).createWarehouse(b),
    onSuccess: () => { invalidate(); toast.ok(editingWh ? "仓库已更新" : "仓库已创建"); setWhOpen(false); setEditingWh(null); setWhForm({ name: "", code: "", region: "", is_default: false }); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "保存失败"),
  });

  const items = inv?.items ?? [];
  const lowProducts = (low?.products ?? []) as Array<{ name: string; stock: number; safety_stock: number }>;
  const lowVariants = low?.variants ?? [];
  const warehouses = whs?.warehouses ?? [];
  const productOptions = productItems.map((p) => ({ id: p.id, name: p.name }));

  return (
    <div className="space-y-4">
      <PageHeader title="库存管理" desc="多仓视图 · 出入库流水 · 调拨 · 预警"
        actions={
          <>
            <Button variant="ghost" onClick={() => setShowMovements((v) => !v)}>
              {showMovements ? "收起流水" : "查看流水"}
            </Button>
            <Button onClick={() => setTransferOpen(true)}>
              库存调拨
            </Button>
          </>
        } />

      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="出入库 / 调整" desc="出入库填写变动数量；盘点填写含订单占用的实存总数">
          <fieldset disabled={doMv.isPending} className="min-w-0 space-y-3">
          <Field label="商品 *"><select aria-label="商品 *" className={`${selectCls} w-full min-w-0 max-w-full`} value={mv.product_id}
            onChange={(e) => setMv({ ...mv, product_id: e.target.value, variant_id: "" })}>
            <option value="">选择商品…</option>
            {productOptions.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
          {productsQ.hasNextPage && (
            <button type="button" className="mt-1 text-xs text-accent hover:underline" onClick={() => productsQ.fetchNextPage()}>
              {productsQ.isFetchingNextPage ? "加载中…" : "加载更多商品"}
            </button>
          )}
          </Field>
          <Field label="SKU 规格"><select className={`${selectCls} w-full min-w-0 max-w-full`} value={mv.variant_id}
            onChange={(e) => setMv({ ...mv, variant_id: e.target.value })}>
            <option value="">{mvProduct.data?.variants.length ? "请选择 SKU" : "无规格商品"}</option>
            {mvProduct.data?.variants.map(v => <option key={v.id} value={v.id}>{v.sku} · {Object.values(v.options).join(" / ")}</option>)}
          </select></Field>
          {(mvProduct.isError || snapshot.isError) && <p role="alert">商品或库存读取失败，请刷新重试</p>}
          {snapshot.data && <p className="text-sm">实存 {snapshot.data.qty} · 占用 {snapshot.data.locked_qty} · 可用 {snapshot.data.available}</p>}
          <div className="grid grid-cols-2 gap-3">
            <Field label="类型"><select className={selectCls} value={mv.type}
              onChange={(e) => setMv({ ...mv, type: e.target.value })}>
              <option value="in">入库</option><option value="out">出库</option><option value="adjust">盘点调整</option>
            </select></Field>
            <Field label={mv.type === "adjust" ? "盘点后实存总数 *" : "变动数量 *"}><input type="number" min={mv.type === "adjust" ? 0 : 1} className={inputCls} value={mv.qty}
              onChange={(e) => setMv({ ...mv, qty: Number(e.target.value) })} /></Field>
          </div>
          <Field label="原因"><input className={inputCls} value={mv.reason} placeholder="如 采购入库 / 客退"
            onChange={(e) => setMv({ ...mv, reason: e.target.value })} /></Field>
          <Button className="w-full" disabled={doMv.isPending || !snapshot.data || !mvProduct.data || (!!mvProduct.data.variants.length && !mv.variant_id) || !Number.isSafeInteger(mv.qty) || mv.qty < (mv.type === "adjust" ? snapshot.data?.locked_qty ?? 0 : 1)}
            onClick={() => doMv.mutate(mv)}>执行</Button>
          </fieldset>
        </Card>

        <Card title="库存预警" desc="按实际销售单元（SKU 优先）判断">
          {lowLoading ? <Loading /> : lowError ? <p role="alert">库存预警加载失败，请刷新重试</p> : lowProducts.length + lowVariants.length === 0 ? <Empty label="暂无低库存预警" /> : (
            <div className="space-y-2">
              {lowProducts.map((p, i) => (
                <div key={i} className="flex items-center justify-between rounded-lg bg-err/10 px-3 py-2 text-sm">
                  <span className="truncate">{p.name}</span>
                  <span className="shrink-0 font-semibold text-err">{p.stock} / 安全 {p.safety_stock}</span>
                </div>
              ))}
              {lowVariants.map((v) => (
                <div key={v.id} className="flex items-center justify-between rounded-lg bg-err/10 px-3 py-2 text-sm">
                  <span className="truncate">SKU · {v.sku}</span>
                  <span className="shrink-0 font-semibold text-err">{v.stock} / 安全 {v.safety_stock}</span>
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card title={`仓库（${warehouses.length}）`} desc="默认仓用于出入库与发货"
          actions={<Button variant="ghost" onClick={() => { setEditingWh(null); setWhForm({ name: "", code: "", region: "", is_default: false }); setWhOpen(true); }}>管理仓库</Button>}>
          {warehouses.length === 0 ? <Empty label="暂无仓库，点右上角新建" /> : (
            <div className="space-y-2">
              {warehouses.map((w: ErpWarehouse) => (
                <div key={w.id} className="flex items-center justify-between rounded-lg bg-surface px-3 py-2 text-sm">
                  <span>{w.name} <small className="text-dim">({w.code})</small></span>
                  <span className="flex items-center gap-2">
                    {w.is_default && <Badge tone="accent">默认</Badge>}
                    <Badge tone={w.active ? "neutral" : "err"}>{w.active ? "启用" : "停用"}</Badge>
                  </span>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>

      <div className="flex flex-wrap items-end gap-3 rounded-xl border border-border bg-panel p-3">
        <Field label="搜索商品" className="mb-0 min-w-[220px]">
          <input className={inputCls} value={keyword} placeholder="按名称搜索…"
            onChange={(e) => { setKeyword(e.target.value); setPage(1); }} />
        </Field>
        <Field label="仓库" className="mb-0">
          <select className={selectCls} value={warehouseId}
            onChange={(e) => { setWarehouseId(e.target.value); setPage(1); }}>
            <option value="">全部仓库</option>
            {warehouses.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </Field>
        <label className="flex h-9 items-center gap-2 text-sm text-dim">
          <input type="checkbox" checked={lowStockOnly}
            onChange={(e) => { setLowStockOnly(e.target.checked); setPage(1); }} />
          仅看预警
        </label>
        {(keyword || warehouseId || lowStockOnly) && (
          <Button variant="ghost" onClick={() => { setKeyword(""); setWarehouseId(""); setLowStockOnly(false); setPage(1); }}>清除筛选</Button>
        )}
      </div>

      <Table<ErpInventoryRow>
        rowKey={(r) => r.id}
        cols={[
          { key: "product", label: "商品 / SKU", render: (r) => <span className="font-medium">{r.product_name}{r.sku && <small className="block text-dim">{r.sku}</small>}</span> },
          { key: "warehouse", label: "仓库", render: (r) => <span>{r.warehouse}{r.source === "catalog_unallocated" && <Badge tone="warn">待分仓</Badge>}</span> },
          { key: "qty", label: "可用", render: (r) => <span className={r.available <= r.safety_stock ? "font-semibold text-err" : ""}>{r.available}</span> },
          { key: "locked", label: "占用", render: (r) => r.locked_qty },
          { key: "safety", label: "安全库存", render: (r) => r.safety_stock },
          { key: "status", label: "状态", render: (r) => <Badge tone={r.available <= r.safety_stock ? "err" : "accent"}>{r.available <= r.safety_stock ? "需补货" : "充足"}</Badge> },
        ]}
        rows={items}
        loading={isLoading}
        error={isError ? "库存加载失败" : null}
        onRetry={() => refetch()}
        empty="暂无库存记录"
      />
      <Pagination page={page} pageSize={20} total={inv?.total ?? 0} onPage={setPage} />

      {showMovements && (
        <Card title="库存流水" desc="出入库/调拨/采购/发货审计">
          {moves ? (
            moves.items.length === 0 ? <Empty label="暂无流水" /> : (
              <div className="max-h-80 overflow-y-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-border text-left text-xs text-dim">
                      <th className="px-3 py-2">时间</th><th className="px-3 py-2">类型</th>
                      <th className="px-3 py-2">数量</th><th className="px-3 py-2">原因</th>
                    </tr>
                  </thead>
                  <tbody>
                    {moves.items.map((m) => (
                      <tr key={m.id} className="border-b border-border last:border-0">
                        <td className="px-3 py-2 text-dim">{fmtTime(m.created_at)}</td>
                        <td className="px-3 py-2"><Badge tone={m.type.startsWith("out") || m.type === "fulfill_out" ? "warn" : "accent"}>{m.type}</Badge></td>
                        <td className="px-3 py-2">{m.qty}</td>
                        <td className="px-3 py-2 text-dim">{m.reason || m.ref_id || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          ) : <Loading />}
          <Pagination page={mvPage} pageSize={20} total={moves?.total ?? 0} onPage={setMvPage} />
        </Card>
      )}

      <Modal open={transferOpen}
        onClose={() => setTransferOpen(false)}
        title="库存调拨">
        <Field label="商品 *"><select aria-label="调拨商品 *" className={`${selectCls} w-full min-w-0 max-w-full`} value={transfer.product_id}
          onChange={(e) => setTransfer({ ...transfer, product_id: e.target.value, variant_id: "" })}>
          <option value="">选择商品…</option>
          {productOptions.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
        {productsQ.hasNextPage && (
          <button type="button" className="mt-1 text-xs text-accent hover:underline" onClick={() => productsQ.fetchNextPage()}>
            {productsQ.isFetchingNextPage ? "加载中…" : "加载更多商品"}
          </button>
        )}
        </Field>
        <Field label="SKU 规格"><select className={`${selectCls} w-full min-w-0 max-w-full`} value={transfer.variant_id}
          onChange={(e) => setTransfer({ ...transfer, variant_id: e.target.value })}>
          <option value="">{transferProduct.data?.variants.length ? "请选择 SKU" : "无规格商品"}</option>
          {transferProduct.data?.variants.map(v => <option key={v.id} value={v.id}>{v.sku} · {Object.values(v.options).join(" / ")}</option>)}
        </select></Field>
        <div className="grid grid-cols-2 gap-3">
          <Field label="调出仓库 *"><select className={selectCls} value={transfer.from}
            onChange={(e) => setTransfer({ ...transfer, from: e.target.value })}>
            <option value="">选择…</option>
            {warehouses.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select></Field>
          <Field label="调入仓库 *"><select className={selectCls} value={transfer.to}
            onChange={(e) => setTransfer({ ...transfer, to: e.target.value })}>
            <option value="">选择…</option>
            {warehouses.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select></Field>
        </div>
        <Field label="数量 *"><input type="number" min={1} className={inputCls} value={transfer.qty}
          onChange={(e) => setTransfer({ ...transfer, qty: Number(e.target.value) })} /></Field>
        <Field label="原因"><input className={inputCls} value={transfer.reason}
          onChange={(e) => setTransfer({ ...transfer, reason: e.target.value })} /></Field>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setTransferOpen(false)}>取消</Button>
          <Button disabled={doTransfer.isPending || !transferProduct.data || (!!transferProduct.data.variants.length && !transfer.variant_id) || !transfer.product_id || !transfer.from || !transfer.to || transfer.from === transfer.to || !Number.isSafeInteger(transfer.qty) || transfer.qty <= 0}
            onClick={() => doTransfer.mutate({ product_id: transfer.product_id, variant_id: transfer.variant_id, qty: transfer.qty, from_warehouse_id: transfer.from, to_warehouse_id: transfer.to, reason: transfer.reason })}>
            执行调拨
          </Button>
        </div>
      </Modal>

      {/* 仓库管理弹窗 */}
      <Modal open={whOpen} onClose={() => { setWhOpen(false); setEditingWh(null); setWhForm({ name: "", code: "", region: "", is_default: false }); }}
        title="仓库管理" width="max-w-lg">
        <div className="mb-4 max-h-48 space-y-2 overflow-y-auto">
          {warehouses.length === 0 && <p className="py-4 text-center text-sm text-dim">暂无仓库</p>}
          {warehouses.map((w: ErpWarehouse) => (
            <div key={w.id} className="flex items-center justify-between rounded-lg bg-surface px-3 py-2 text-sm">
              <span>{w.name} <small className="text-dim">({w.code} · {w.region || "—"})</small></span>
              <span className="flex items-center gap-1.5">
                {w.is_default && <Badge tone="accent">默认</Badge>}
                <Button variant="ghost" onClick={() => {
                  setEditingWh(w);
                  setWhForm({ name: w.name, code: w.code, region: w.region, is_default: w.is_default });
                }}>编辑</Button>
                {!w.is_default && (
                  <Button variant="ghost" onClick={() => erpApi(api).updateWarehouse(w.id, { is_default: true }).then(() => { invalidate(); toast.ok(`已设为默认：${w.name}`); })}>设默认</Button>
                )}
                <Button variant="ghost" onClick={() => erpApi(api).updateWarehouse(w.id, { active: !w.active }).then(() => { invalidate(); toast.ok(w.active ? "已停用" : "已启用"); })}>
                  {w.active ? "停用" : "启用"}
                </Button>
              </span>
            </div>
          ))}
        </div>
        <div className="border-t border-border pt-3">
          <p className="mb-2 text-xs font-semibold text-dim">{editingWh ? `编辑 · ${editingWh.name}` : "新建仓库"}</p>
          <div className="grid grid-cols-2 gap-x-3">
            <Field label="名称 *"><input className={inputCls} value={whForm.name}
              onChange={(e) => setWhForm({ ...whForm, name: e.target.value })} /></Field>
            <Field label="编码 *"><input className={inputCls} value={whForm.code} disabled={!!editingWh}
              onChange={(e) => setWhForm({ ...whForm, code: e.target.value })} /></Field>
            <Field label="区域"><input className={inputCls} value={whForm.region} placeholder="CN / US / EU…"
              onChange={(e) => setWhForm({ ...whForm, region: e.target.value })} /></Field>
            <Field label="设为默认">
              <label className="flex h-9 items-center gap-2 text-sm text-dim">
                <input type="checkbox" checked={whForm.is_default}
                  onChange={(e) => setWhForm({ ...whForm, is_default: e.target.checked })} />
                默认仓库
              </label>
            </Field>
          </div>
          <div className="mt-2 flex justify-end gap-2">
            <Button variant="ghost" onClick={() => { setWhOpen(false); setEditingWh(null); setWhForm({ name: "", code: "", region: "", is_default: false }); }}>取消</Button>
            <Button disabled={!whForm.name.trim() || !whForm.code.trim()}
              onClick={() => saveWarehouse.mutate({ ...whForm })}>
              {editingWh ? "保存" : "创建"}
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
