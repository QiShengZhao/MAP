// 商家结算中心：可提现余额 / 分账台账流水 / 提现申请与记录（Shopify 式多商家）
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type IncomeReportRow, type LedgerEntry, type SellerPayout } from "../api";
import { Badge, Card, Modal, PageHeader, Table, fmtMoney, fmtTime, inputCls, selectCls, useToast } from "../components/ui";

const ENTRY_LABEL: Record<string, string> = {
  sale: "销售入账", commission: "平台抽成", refund: "退款冲回",
  commission_refund: "抽成返还", payout: "提现冻结", payout_reversal: "提现驳回退回",
};
const entryLabel = (t: string) => ENTRY_LABEL[t] ?? t;

const PAYOUT_STATUS: Record<string, { l: string; tone: "warn" | "accent" | "err" }> = {
  requested: { l: "审核中", tone: "warn" },
  paid: { l: "已打款", tone: "accent" },
  rejected: { l: "已驳回", tone: "err" },
};

export function SettlementPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [showApply, setShowApply] = useState(false);
  const [amount, setAmount] = useState("");
  const [selectedCurrency, setSelectedCurrency] = useState("");
  const [method, setMethod] = useState("bank");
  const [account, setAccount] = useState("");
  const [note, setNote] = useState("");
  const [period, setPeriod] = useState("month");
  const [preset, setPreset] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [reportOffset, setReportOffset] = useState(0);

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["erp", "settlement"],
    queryFn: () => erpApi(api).shopSettlement(),
  });
  const { data: ledger } = useQuery({
    queryKey: ["erp", "settlement", "ledger"],
    queryFn: () => erpApi(api).shopSettlementLedger({ page_size: 50 }),
  });
  const { data: payouts } = useQuery({
    queryKey: ["erp", "settlement", "payouts"],
    queryFn: () => erpApi(api).shopPayouts(),
  });
  const { data: income } = useQuery({
    queryKey: ["erp", "settlement", "report", period, preset, fromDate,
      toDate, reportOffset],
    queryFn: () => erpApi(api).shopIncomeReport({
      period, preset: preset || undefined, from_date: fromDate || undefined,
      to_date: toDate || undefined,
      limit: period === "day" ? 30 : undefined,
      offset: period === "day" ? reportOffset : 0,
    }),
  });

  const err = (e: unknown, fallback: string) => toast.err(e instanceof ApiClientError ? e.message : fallback);
  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "settlement"] });

  const balances = data?.available_by_currency ?? data?.currencies ?? {};
  const balanceCurrencies = Object.keys(balances).filter((code) => (balances[code] ?? 0) > 0).sort();
  const currency = selectedCurrency || balanceCurrencies[0]
    || data?.recent[0]?.currency || payouts?.payouts[0]?.currency || "USD";
  const balance = balances[currency]
    ?? (data?.mixed_currency ? 0 : data?.balance_cents ?? 0);
  const hasWithdrawableBalance = balanceCurrencies.length > 0 || balance > 0;

  const apply = useMutation({
    mutationFn: () => {
      const cents = Math.round((parseFloat(amount) || 0) * 100);
      return erpApi(api).requestShopPayout({
        amount_cents: cents, currency, method, account_info: account, note,
      });
    },
    onSuccess: () => {
      setShowApply(false); setAmount(""); setAccount(""); setNote("");
      invalidate();
      toast.ok("提现申请已提交，平台审核中");
    },
    onError: (e) => err(e, "提现申请失败"),
  });

  const exportCsv = useMutation({
    mutationFn: async () => {
      const url = erpApi(api).shopIncomeReportCsvUrl({
        period,
        preset: preset || undefined,
        from_date: fromDate || undefined,
        to_date: toDate || undefined,
      });
      const res = await fetch(url, {
        headers: api.accessToken() ? { Authorization: `Bearer ${api.accessToken()}` } : {},
      });
      if (!res.ok) throw new Error("导出失败");
      const blob = await res.blob();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `merchant_income_report_${period}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(a.href);
    },
    onSuccess: () => toast.ok("收入报表已导出 CSV"),
    onError: (e) => err(e, "导出失败"),
  });

  const metrics: Array<{ label: string; cents: number; tone?: "pos" | "neg" }> = [
    { label: "可提现余额", cents: data?.balance_cents ?? 0, tone: "pos" },
    { label: "累计销售", cents: data?.sales_cents ?? 0 },
    { label: "平台抽成", cents: data?.commission_cents ?? 0, tone: "neg" },
    { label: "退款冲回", cents: data?.refund_cents ?? 0, tone: "neg" },
    { label: "提现审核中", cents: data?.payout_pending_cents ?? 0 },
    { label: "已打款", cents: data?.payout_paid_cents ?? 0, tone: "pos" },
  ];

  const ledgerRows: LedgerEntry[] = useMemo(() => ledger?.entries ?? [], [ledger]);

  return (
    <div className="space-y-4">
      <PageHeader
        title="结算中心"
        desc={`可分账余额与提现管理 · 当前抽成 ${(data?.commission_rate_bps ?? 0) / 100}%`}
        actions={
          <>
            <select
              className="rounded-lg border border-border bg-white px-2 py-1.5 text-sm outline-none focus:border-accent"
              value={preset}
              onChange={(e) => { setPreset(e.target.value); setReportOffset(0); }}
              title="时间预设"
            >
              <option value="">自定义</option>
              <option value="7d">近 7 天</option>
              <option value="30d">近 30 天</option>
              <option value="90d">近 90 天</option>
              <option value="quarter">本季度</option>
            </select>
            <select
              className="rounded-lg border border-border bg-white px-2 py-1.5 text-sm outline-none focus:border-accent"
              value={period}
              onChange={(e) => { setPeriod(e.target.value); setReportOffset(0); }}
              title="统计周期"
            >
              <option value="month">按月</option>
              <option value="day">按日</option>
            </select>
            <input
              type="date" value={fromDate}
              onChange={(e) => setFromDate(e.target.value)}
              className="rounded-lg border border-border bg-white px-2 py-1.5 text-sm outline-none focus:border-accent"
              title="起始日期"
            />
            <input
              type="date" value={toDate}
              onChange={(e) => setToDate(e.target.value)}
              className="rounded-lg border border-border bg-white px-2 py-1.5 text-sm outline-none focus:border-accent"
              title="结束日期"
            />
            <Button variant="ghost" disabled={exportCsv.isPending} onClick={() => exportCsv.mutate()}>
              导出收入报表 CSV
            </Button>
            <Button variant="primary" disabled={!hasWithdrawableBalance} onClick={() => setShowApply(true)}>
              申请提现
            </Button>
          </>
        }
      />

      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
        {(data?.mixed_currency
          ? Object.entries(balances).map(([code, cents]) => ({ label: `${code} 可提现`, cents, currency: code, tone: "pos" as const }))
          : metrics.map((m) => ({ ...m, currency }))).map((m) => (
          <Card key={m.label} bodyClass="p-3">
            <p className="text-xs text-dim">{m.label}</p>
            <p className={`mt-1 text-lg font-semibold ${m.tone === "pos" ? "text-ok" : m.tone === "neg" ? "text-err" : "text-text"}`}>
              {fmtMoney(m.cents, m.currency)}
            </p>
          </Card>
        ))}
      </div>

      <Card bodyClass="p-0" title="分账台账">
        <Table<LedgerEntry>
          rowKey={(e) => e.id}
          loading={isLoading}
          error={isError ? "台账加载失败" : null}
          onRetry={() => refetch()}
          empty="暂无分账流水"
          cols={[
            { key: "type", label: "类型", render: (e) => <Badge tone="neutral">{entryLabel(e.entry_type)}</Badge> },
            { key: "order", label: "关联订单", render: (e) => e.order_no || "—" },
            { key: "amount", label: "金额", render: (e) => (
              <span className={e.amount_cents >= 0 ? "text-ok" : "text-err"}>
                {e.amount_cents >= 0 ? "+" : ""}{fmtMoney(e.amount_cents, e.currency)}
              </span>
            ) },
            { key: "memo", label: "说明", render: (e) => <span className="text-dim">{e.memo || "—"}</span> },
            { key: "time", label: "时间", render: (e) => fmtTime(e.created_at) },
          ]}
          rows={ledgerRows}
        />
      </Card>

      <Card bodyClass="p-0" title="收入报表"
        desc={income ? `${income.currency} · ${income.total_buckets} 个周期 · 净收入合计 ${fmtMoney(income.totals.net_cents, income.currency)}（净费率 ${(income.totals.net_rate * 100).toFixed(1)}%）` : ""}>
        <Table<IncomeReportRow>
          rowKey={(r) => r.period}
          loading={false}
          empty="暂无收入数据"
          cols={[
            { key: "period", label: "周期", render: (r) => r.period },
            { key: "sales", label: "销售额", render: (r) => fmtMoney(r.sales_cents, income?.currency) },
            { key: "commission", label: "平台抽成", render: (r) => <span className="text-err">{fmtMoney(r.commission_cents, income?.currency)}</span> },
            { key: "refund", label: "退款冲回", render: (r) => <span className="text-err">{fmtMoney(r.refund_cents, income?.currency)}</span> },
            { key: "payout", label: "提现冻结", render: (r) => fmtMoney(r.payout_cents, income?.currency) },
            { key: "net", label: "净收入", render: (r) => <b>{fmtMoney(r.net_cents, income?.currency)}</b> },
            { key: "netRate", label: "净费率", render: (r) => `${(r.net_rate * 100).toFixed(1)}%` },
            { key: "commRate", label: "抽成率", render: (r) => `${(r.commission_rate * 100).toFixed(1)}%` },
          ]}
          rows={income?.rows ?? []}
        />
        {period === "day" && (income?.total_buckets ?? 0) > 30 && (
          <div className="flex items-center justify-end gap-2 p-3 text-sm">
            <Button variant="ghost" disabled={reportOffset <= 0}
              onClick={() => setReportOffset((o) => Math.max(0, o - 30))}>上一页</Button>
            <span className="text-dim">第 {Math.floor(reportOffset / 30) + 1} 页</span>
            <Button variant="ghost" disabled={(income?.rows.length ?? 0) < 30}
              onClick={() => setReportOffset((o) => o + 30)}>下一页</Button>
          </div>
        )}
      </Card>

      <Card bodyClass="p-0" title="提现记录">
        <Table<SellerPayout>
          rowKey={(p) => p.id}
          loading={false}
          empty="暂无提现记录"
          cols={[
            { key: "amount", label: "金额", render: (p) => fmtMoney(p.amount_cents, p.currency) },
            { key: "method", label: "方式", render: (p) => p.method || "—" },
            { key: "account", label: "收款账户", render: (p) => <span className="font-mono text-xs">{p.account_info || "—"}</span> },
            { key: "status", label: "状态", render: (p) => {
              const s = PAYOUT_STATUS[p.status] ?? PAYOUT_STATUS.requested;
              return <Badge tone={s.tone}>{s.l}</Badge>;
            } },
            { key: "note", label: "备注", render: (p) => <span className="text-dim">{p.seller_note || p.admin_note || "—"}</span> },
            { key: "time", label: "申请时间", render: (p) => fmtTime(p.created_at) },
          ]}
          rows={payouts?.payouts ?? []}
        />
      </Card>

      <Modal open={showApply} onClose={() => setShowApply(false)} title="申请提现"
        width="max-w-md">
        <div className="space-y-3 text-sm">
          <div className="rounded-md bg-surface p-3 text-dim">
            当前可提现余额：<b className="text-text">{fmtMoney(balance, currency)}</b>
          </div>
          {balanceCurrencies.length > 1 && (
            <div>
              <label className="mb-1 block text-xs text-dim">提现币种</label>
              <select className={selectCls} value={currency}
                onChange={(e) => setSelectedCurrency(e.target.value)}>
                {balanceCurrencies.map((code) => (
                  <option key={code} value={code}>{code} · {fmtMoney(balances[code], code)}</option>
                ))}
              </select>
            </div>
          )}
          <div>
            <label className="mb-1 block text-xs text-dim">提现金额（{currency}）</label>
            <input className={inputCls} type="number" min="0" step="0.01"
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
              placeholder="0.00" />
          </div>
          <div>
            <label className="mb-1 block text-xs text-dim">收款方式</label>
            <select className={selectCls} value={method} onChange={(e) => setMethod(e.target.value)}>
              <option value="bank">银行电汇</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-xs text-dim">收款账户信息</label>
            <input className={inputCls} value={account}
              onChange={(e) => setAccount(e.target.value)}
              placeholder="如 HK****1234 / 邮箱 / 钱包地址" />
          </div>
          <div>
            <label className="mb-1 block text-xs text-dim">备注（可选）</label>
            <input className={inputCls} value={note}
              onChange={(e) => setNote(e.target.value)} placeholder="如：首次提现" />
          </div>
          <div className="flex justify-end gap-2 pt-1">
            <Button variant="ghost" onClick={() => setShowApply(false)}>取消</Button>
            <Button variant="primary" disabled={apply.isPending || !(parseFloat(amount) > 0)}
              onClick={() => apply.mutate()}>提交申请</Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
