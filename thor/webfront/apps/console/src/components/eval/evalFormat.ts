/** Eval Registry 页面共用的展示格式化工具（3B0-4）。
 *
 * 红线：pass_rate / visible_pass_rate / held_out_pass_rate 都是
 * float|null —— null 是「样本不足」（3B6-0 语义），不是 0 也不是 100%。
 * gate_passed 同样透传 null（held-out 样本不足时门禁判不出来）。这个
 * 文件是唯一的格式化入口，所有渲染 null 的地方都必须走这里，不能在
 * 各组件里各自发明一套「null → 0%」之类的兜底。
 */

export function formatRate(v: number | null | undefined): string {
  if (v === null || v === undefined) return "样本不足";
  return `${(v * 100).toFixed(1)}%`;
}

export function rateTone(v: number | null | undefined): string {
  if (v === null || v === undefined) return "text-dim";
  return v >= 0.5 ? "text-ok" : "text-err";
}

export function formatGatePassed(v: boolean | null | undefined): string {
  if (v === null || v === undefined) return "样本不足";
  return v ? "通过" : "未通过";
}

export function gatePassedTone(v: boolean | null | undefined): string {
  if (v === null || v === undefined) return "text-dim";
  return v ? "text-ok" : "text-err";
}

export function formatDateTime(v: string | null | undefined): string {
  if (!v) return "—";
  return new Date(v).toLocaleString();
}

// ── gate_status（EvalRegistryThreshold.gate_status）──

export const GATE_STATUS_LABEL: Record<string, string> = {
  active: "生效中",
  frozen: "已冻结",
  unconfigured: "未配置",
};

export function gateStatusTone(status: string | undefined): string {
  if (status === "frozen") return "text-err";
  if (status === "active") return "text-ok";
  return "text-dim";
}

// ── 回归三态（regression.RegressionVerdict.status）──

export const REGRESSION_STATUS_LABEL: Record<string, string> = {
  regressed: "已回退",
  no_regression: "未回退",
  insufficient_baseline: "基线样本不足",
};

export function regressionTone(status: string | undefined): string {
  if (status === "regressed") return "text-err";
  if (status === "no_regression") return "text-ok";
  return "text-dim";
}

// ── 背离四态（divergence.DivergenceVerdict.status + no_report_yet）──

export const DIVERGENCE_STATUS_LABEL: Record<string, string> = {
  diverged: "已背离",
  aligned: "一致",
  insufficient_samples: "样本不足",
  not_applicable: "不适用",
  no_report_yet: "尚无周报",
};

export function divergenceTone(status: string | undefined): string {
  if (status === "diverged") return "text-err";
  if (status === "aligned") return "text-ok";
  return "text-dim";
}
