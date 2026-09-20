import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type MerchantApiKey, type WebhookSubscription, type WebhookDelivery } from "../api";
import { Badge, Card, PageHeader, Table, inputCls, useToast } from "../components/ui";

const DEFAULT_SCOPES = ["product.read", "order.read"];

export function MerchantApiPage() {
  const { api } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState(DEFAULT_SCOPES.join(","));
  const [webhookUrl, setWebhookUrl] = useState("");
  const [webhookSecret, setWebhookSecret] = useState("");
  const keys = useQuery({
    queryKey: ["erp", "merchant-api-keys"],
    queryFn: () => erpApi(api).merchantApiKeys(),
  });
  const webhooks = useQuery({
    queryKey: ["erp", "webhooks"],
    queryFn: () => erpApi(api).webhookSubscriptions(),
  });
  const deliveries = useQuery({
    queryKey: ["erp", "webhook-deliveries"],
    queryFn: () => erpApi(api).webhookDeliveries(),
  });
  const createKey = useMutation({
    mutationFn: () => erpApi(api).createMerchantApiKey({
      name: name.trim(), scopes: scopes.split(",").map((s) => s.trim()).filter(Boolean),
    }),
    onSuccess: (key) => {
      qc.invalidateQueries({ queryKey: ["erp", "merchant-api-keys"] });
      setName("");
      toast.ok(`Key 已创建，请立即保存：${key.plain_key ?? "明文只返回一次"}`);
    },
    onError: (error: any) => toast.err(error?.message ?? "创建 Key 失败"),
  });
  const createWebhook = useMutation({
    mutationFn: () => erpApi(api).createWebhookSubscription({
      url: webhookUrl.trim(), events: [], secret: webhookSecret,
    }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["erp", "webhooks"] });
      setWebhookUrl("");
      setWebhookSecret("");
      toast.ok("Webhook 订阅已创建");
    },
    onError: (error: any) => toast.err(error?.message ?? "创建 Webhook 失败"),
  });
  const retryDelivery = useMutation({
    mutationFn: (id: string) => erpApi(api).retryWebhookDelivery(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["erp", "webhook-deliveries"] });
      toast.ok("已重新入队");
    },
    onError: (error: any) => toast.err(error?.message ?? "重试失败"),
  });

  return (
    <div className="space-y-4">
      <PageHeader title="开放 API / Webhook" desc="管理商户集成凭据和事件订阅；密钥只在创建时显示一次。" />
      <Card title="新建商户 API Key" desc="权限按 scope 最小化，停用后立即失效。">
        <div className="grid gap-3 md:grid-cols-3">
          <input className={inputCls} value={name} onChange={(e) => setName(e.target.value)} placeholder="名称，例如 shopify-prod" />
          <input className={inputCls} value={scopes} onChange={(e) => setScopes(e.target.value)} placeholder="product.read,order.read" />
          <Button disabled={!name.trim() || createKey.isPending} onClick={() => createKey.mutate()}>
            {createKey.isPending ? "创建中…" : "创建 Key"}
          </Button>
        </div>
      </Card>
      <Card title="API Key 列表" desc="数据库只保存 hash，页面只显示掩码。">
        <Table<MerchantApiKey>
          rowKey={(row) => row.id}
          loading={keys.isLoading}
          error={keys.isError ? "API Key 加载失败" : null}
          onRetry={() => keys.refetch()}
          empty="暂无商户 API Key"
          cols={[
            { key: "name", label: "名称", render: (row) => <b>{row.name}</b> },
            { key: "masked", label: "掩码", render: (row) => <code className="text-xs">{row.secret_masked}</code> },
            { key: "scopes", label: "权限范围", render: (row) => <span className="text-xs">{row.scopes.join(", ")}</span> },
            { key: "status", label: "状态", render: (row) => <Badge tone={row.enabled ? "accent" : "neutral"}>{row.enabled ? "启用" : "停用"}</Badge> },
          ]}
          rows={keys.data?.keys ?? []}
        />
      </Card>
      <Card title="Webhook 订阅" desc="事件失败会进入投递记录并按策略重试。">
        <div className="grid gap-3 md:grid-cols-[1fr_1fr_auto]">
          <input className={inputCls} value={webhookUrl} onChange={(e) => setWebhookUrl(e.target.value)} placeholder="https://example.com/webhook" />
          <input className={inputCls} type="password" value={webhookSecret} onChange={(e) => setWebhookSecret(e.target.value)} placeholder="签名 secret" />
          <Button disabled={!webhookUrl.trim() || createWebhook.isPending} onClick={() => createWebhook.mutate()}>
            {createWebhook.isPending ? "创建中…" : "添加订阅"}
          </Button>
        </div>
        <div className="mt-4">
          <Table<WebhookSubscription>
            rowKey={(row) => row.id}
            loading={webhooks.isLoading}
            error={webhooks.isError ? "Webhook 加载失败" : null}
            onRetry={() => webhooks.refetch()}
            empty="暂无 Webhook 订阅"
            cols={[
              { key: "url", label: "回调地址", render: (row) => <code className="text-xs">{row.url}</code> },
              { key: "events", label: "事件", render: (row) => <span className="text-xs">{row.events.length ? row.events.join(", ") : "全部事件"}</span> },
              { key: "status", label: "状态", render: (row) => <Badge tone={row.enabled ? "accent" : "neutral"}>{row.enabled ? "启用" : "停用"}</Badge> },
            ]}
            rows={webhooks.data?.subscriptions ?? []}
          />
        </div>
      </Card>
      <Card title="投递记录" desc="失败或死信可手动重新入队。">
        <Table<WebhookDelivery>
          rowKey={(row) => row.id}
          loading={deliveries.isLoading}
          error={deliveries.isError ? "投递记录加载失败" : null}
          onRetry={() => deliveries.refetch()}
          empty="暂无投递记录"
          cols={[
            { key: "event_type", label: "事件", render: (row) => <code className="text-xs">{row.event_type}</code> },
            { key: "status", label: "状态", render: (row) => <Badge tone={row.status === "success" ? "accent" : row.status === "dead" ? "err" : "warn"}>{row.status}</Badge> },
            { key: "attempts", label: "尝试次数" },
            { key: "action", label: "操作", action: true, render: (row) => row.status !== "success" ? (
              <Button variant="ghost" disabled={retryDelivery.isPending} onClick={() => retryDelivery.mutate(row.id)}>重试</Button>
            ) : "—" },
          ]}
          rows={deliveries.data?.deliveries ?? []}
        />
      </Card>
    </div>
  );
}
