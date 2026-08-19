import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button, useAuth } from "@map/shared";
import { erpApi } from "../api";
import { Card, PageHeader, inputCls, useToast } from "../components/ui";

export function DataTransferPage() {
  const { api } = useAuth();
  const toast = useToast();
  const [shopId, setShopId] = useState("");
  const [siteId, setSiteId] = useState("");
  const [importText, setImportText] = useState(
    JSON.stringify([{ external_id: "shopify-1", name: "Mug", price_cents: 1200 }], null, 2),
  );
  const importData = useMutation({
    mutationFn: () => erpApi(api).importData({
      source: "shopify", shop_id: shopId,
      rows: JSON.parse(importText),
    }),
    onSuccess: (r) => toast.ok(`导入完成：${JSON.stringify(r)}`),
    onError: (error: any) => toast.err(error?.message ?? "导入失败"),
  });
  const exportData = useMutation({
    mutationFn: () => erpApi(api).exportData({
      entity_type: "products", shop_id: shopId, format: "json", version: "v1",
    }),
    onSuccess: (r) => toast.ok(`导出任务已创建：${JSON.stringify(r)}`),
    onError: (error: any) => toast.err(error?.message ?? "导出失败"),
  });
  const bindSite = useMutation({
    mutationFn: () => erpApi(api).bindSite({
      shop_id: shopId, site_id: siteId, is_default: true,
    }),
    onSuccess: () => toast.ok("站点绑定已保存"),
    onError: (error: any) => toast.err(error?.message ?? "绑定失败"),
  });
  return (
    <div className="space-y-4">
      <PageHeader title="数据迁入迁出" desc="Shopify/Amazon 导入、全量导出、店铺站点绑定。" />
      <Card title="店铺与站点">
        <div className="grid gap-3 md:grid-cols-2">
          <input className={inputCls} value={shopId} onChange={(e) => setShopId(e.target.value)} placeholder="店铺 ID" />
          <input className={inputCls} value={siteId} onChange={(e) => setSiteId(e.target.value)} placeholder="站点 ID" />
        </div>
        <Button className="mt-3" disabled={bindSite.isPending} onClick={() => bindSite.mutate()}>绑定默认站点</Button>
      </Card>
      <Card title="导入商品">
        <textarea className={`${inputCls} min-h-[200px] font-mono text-xs`} value={importText} onChange={(e) => setImportText(e.target.value)} />
        <Button className="mt-3" disabled={importData.isPending} onClick={() => importData.mutate()}>执行导入</Button>
        <Button className="mt-3 ml-2" disabled={exportData.isPending} onClick={() => exportData.mutate()}>导出商品</Button>
      </Card>
    </div>
  );
}
