import { useMemo, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ApacSetupResult } from "../api";
import { Card, PageHeader, inputCls, useToast } from "../components/ui";

const DEFAULT_CONFIG = {
  mode: "preview",
  request_id: "apac-setup-1",
  providers: [],
  preferences: [],
  customer_profiles: [],
  price_tiers: [],
  payment_methods: [],
  tax_rules: [],
  carrier_routes: [],
};

export function ApacSetupPage() {
  const { api } = useAuth();
  const toast = useToast();
  const [configText, setConfigText] = useState(
    JSON.stringify(DEFAULT_CONFIG, null, 2),
  );
  const [result, setResult] = useState<ApacSetupResult | null>(null);
  const schema = useQuery({
    queryKey: ["erp", "apac-setup-schema"],
    queryFn: () => erpApi(api).apacSetupSchema(),
    staleTime: 5 * 60_000,
  });
  const parsed = useMemo(() => {
    try {
      return { value: JSON.parse(configText), error: "" };
    } catch (error) {
      return { value: null, error: error instanceof Error ? error.message : "JSON 格式错误" };
    }
  }, [configText]);
  const setup = useMutation({
    mutationFn: (mode: "preview" | "apply") => {
      if (!parsed.value || typeof parsed.value !== "object") {
        throw new Error("请输入有效 JSON 配置");
      }
      return erpApi(api).apacSetup({ ...parsed.value, mode });
    },
    onSuccess: (next) => {
      setResult(next);
      if (next.ok) toast.ok(next.mode === "apply" ? "亚太配置已应用" : "配置预览通过");
      else toast.err("配置校验未通过，请查看结果");
    },
    onError: (error: any) => toast.err(error?.message ?? "配置请求失败"),
  });

  return (
    <div className="space-y-4">
      <PageHeader
        title="亚太一键配置"
        desc="同一份配置同时覆盖通知、客户会员、B2B、支付、税务和承运商；先预览，再应用。"
      />
      <Card title="配置契约" desc={schema.data?.idempotency ?? "正在读取 schema…"}>
        <div className="flex flex-wrap gap-2 text-xs text-dim">
          <span>schema v{schema.data?.version ?? "—"}</span>
          <span>•</span>
          <span>{Object.keys(schema.data?.properties ?? {}).length} 个配置分组</span>
          <span>•</span>
          <span>密钥字段：{schema.data?.secrets.join(", ") || "无"}</span>
        </div>
      </Card>
      <Card title="声明式配置" desc="电商工作台通过统一服务端契约提交 JSON；mode 由预览或应用按钮覆盖。">
        <textarea
          className={`${inputCls} min-h-[420px] resize-y font-mono text-xs leading-5`}
          value={configText}
          onChange={(event) => setConfigText(event.target.value)}
          spellCheck={false}
          aria-label="亚太配置 JSON"
        />
        {parsed.error && <p className="mt-2 text-xs text-err">{parsed.error}</p>}
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <Button
            variant="ghost"
            disabled={setup.isPending || !!parsed.error}
            onClick={() => setup.mutate("preview")}
          >
            {setup.isPending ? "校验中…" : "预览配置"}
          </Button>
          <Button
            disabled={setup.isPending || !!parsed.error}
            onClick={() => setup.mutate("apply")}
          >
            {setup.isPending ? "应用中…" : "应用配置"}
          </Button>
        </div>
      </Card>
      {result && (
        <Card title={`${result.mode === "apply" ? "应用" : "预览"}结果`}>
          <div className={`rounded-lg p-3 text-sm ${result.ok ? "bg-accent/10" : "bg-err/10"}`}>
            <b>{result.ok ? "成功" : "存在错误"}</b>
            <span className="ml-3 text-xs text-dim">request_id: {result.request_id}</span>
          </div>
          <pre className="mt-3 overflow-auto rounded-lg bg-surface p-3 text-xs leading-5">
            {JSON.stringify(result, null, 2)}
          </pre>
        </Card>
      )}
    </div>
  );
}
