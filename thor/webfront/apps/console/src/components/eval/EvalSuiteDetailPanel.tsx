import { useQuery } from "@tanstack/react-query";
import { ApiClientError, Spinner, useAuth } from "@thor/shared";
import { EvalScoreTrendChart } from "./EvalScoreTrendChart";
import { EvalRunTriggerForm } from "./EvalRunTriggerForm";
import {
  DIVERGENCE_STATUS_LABEL,
  GATE_STATUS_LABEL,
  REGRESSION_STATUS_LABEL,
  divergenceTone,
  formatDateTime,
  formatGatePassed,
  formatRate,
  gatePassedTone,
  gateStatusTone,
  rateTone,
  regressionTone,
} from "./evalFormat";

const RUN_LIMIT = 20;

/** suite 详情 slide-over：版本历史 / case_refs / threshold（只读）/ run
 * 历史 / 分数趋势 / gate 面板（gate 红绿 + divergence 四态 + regression
 * 三态）/ 触发 run。三个通过率与 gate_passed 的 null 语义全部走
 * ./evalFormat 统一格式化，不在这里另开一套兜底。 */
export function EvalSuiteDetailPanel({
  suiteKey,
  onClose,
}: {
  suiteKey: string;
  onClose: () => void;
}) {
  const { admin } = useAuth();

  const suiteQ = useQuery({
    queryKey: ["eval-suite", suiteKey],
    queryFn: () => admin.getEvalSuite(suiteKey),
  });
  const runsQ = useQuery({
    queryKey: ["eval-runs", suiteKey],
    queryFn: () => admin.listEvalRuns(suiteKey, { limit: RUN_LIMIT }),
  });
  const gateQ = useQuery({
    queryKey: ["eval-gate", suiteKey],
    queryFn: () => admin.evalGateStatus(suiteKey),
  });
  // regression 端点在 suite 还没有任何 run 时报 404——这是合法状态（还
  // 判不出来），不是需要重试的瞬时错误。
  const regressionQ = useQuery({
    queryKey: ["eval-regression", suiteKey],
    queryFn: () => admin.evalRegression(suiteKey),
    retry: false,
  });
  const divergenceQ = useQuery({
    queryKey: ["eval-divergence", suiteKey],
    queryFn: () => admin.evalDivergence(suiteKey),
  });

  const versions = suiteQ.data?.versions ?? [];
  const latestVersion = versions[versions.length - 1];
  const runs = runsQ.data?.runs ?? [];
  // 图表要旧 → 新；list 接口按 started_at desc 返回（最新在前）。
  const trendRuns = [...runs].reverse();

  return (
    <div className="fixed inset-0 z-40 animate-fade-in bg-black/40" onClick={onClose}>
      <div
        className="absolute inset-y-0 right-0 flex max-h-full w-full max-w-3xl animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/95 shadow-2xl backdrop-blur-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex shrink-0 items-center justify-between gap-3 border-b border-border px-6 py-4">
          <div className="min-w-0">
            <h3 className="truncate text-base font-semibold">{suiteKey}</h3>
            <p className="mt-0.5 truncate text-xs text-dim">
              最新版本 v{suiteQ.data?.latest_version ?? "—"}
              {latestVersion?.domain ? ` · ${latestVersion.domain}` : " · （无 domain）"}
            </p>
          </div>
          <button
            onClick={onClose}
            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-dim transition-colors hover:bg-surface hover:text-text"
            title="关闭"
          >
            ✕
          </button>
        </header>

        <div className="flex-1 space-y-6 overflow-y-auto px-6 py-4">
          {suiteQ.error instanceof ApiClientError && (
            <p className="text-sm text-err">{suiteQ.error.message}</p>
          )}

          {/* Gate 面板：gate 红绿 + divergence 四态 + regression 三态 */}
          <section>
            <h4 className="mb-2 text-sm font-semibold">Gate 面板</h4>
            {gateQ.isLoading ? (
              <Spinner />
            ) : gateQ.error instanceof ApiClientError ? (
              <p className="text-sm text-err">{gateQ.error.message}</p>
            ) : gateQ.data ? (
              <div className="rounded-lg border border-border bg-panel p-4">
                <div className="grid gap-4 sm:grid-cols-3">
                  <div>
                    <p className="text-xs text-dim">gate_status</p>
                    <p className={`text-base font-semibold ${gateStatusTone(gateQ.data.gate_status)}`}>
                      {GATE_STATUS_LABEL[gateQ.data.gate_status ?? ""] ?? gateQ.data.gate_status}
                    </p>
                    {gateQ.data.gate_status === "frozen" && gateQ.data.frozen_reason && (
                      <p className="mt-1 text-xs text-err">冻结原因：{gateQ.data.frozen_reason}</p>
                    )}
                  </div>
                  <div>
                    <p className="text-xs text-dim">最近一次 run 门禁结果</p>
                    <p
                      className={`text-base font-semibold ${gatePassedTone(gateQ.data.latest_run?.gate_passed)}`}
                    >
                      {gateQ.data.latest_run ? formatGatePassed(gateQ.data.latest_run.gate_passed) : "尚未运行"}
                    </p>
                  </div>
                  <div>
                    <p className="text-xs text-dim">回归检测（regression）</p>
                    {regressionQ.isLoading ? (
                      <Spinner />
                    ) : regressionQ.error instanceof ApiClientError ? (
                      <p className="text-xs text-dim">{regressionQ.error.message}</p>
                    ) : regressionQ.data ? (
                      <p className={`text-base font-semibold ${regressionTone(regressionQ.data.status)}`}>
                        {REGRESSION_STATUS_LABEL[regressionQ.data.status] ?? regressionQ.data.status}
                      </p>
                    ) : (
                      <p className="text-xs text-dim">—</p>
                    )}
                  </div>
                </div>

                {regressionQ.data && (
                  <div className="mt-3 overflow-hidden rounded-md border border-border">
                    <table className="w-full text-xs">
                      <thead className="bg-bg text-dim">
                        <tr>
                          <th className="px-3 py-2 text-left font-normal">率</th>
                          <th className="px-3 py-2 text-left font-normal">状态</th>
                          <th className="px-3 py-2 text-left font-normal">candidate_value</th>
                          <th className="px-3 py-2 text-left font-normal">baseline（n / mean / std）</th>
                          <th className="px-3 py-2 text-left font-normal">cutoff</th>
                          <th className="px-3 py-2 text-left font-normal">detail</th>
                        </tr>
                      </thead>
                      <tbody>
                        {Object.values(regressionQ.data.metrics).map((m) => (
                          <tr key={m.metric} className="border-t border-border">
                            <td className="px-3 py-2 font-mono">{m.metric}</td>
                            <td className={`px-3 py-2 ${regressionTone(m.status)}`}>
                              {REGRESSION_STATUS_LABEL[m.status] ?? m.status}
                            </td>
                            <td className="px-3 py-2 tnum">{formatRate(m.candidate_value)}</td>
                            <td className="px-3 py-2 tnum text-dim">
                              {m.baseline_n} / {m.baseline_mean != null ? formatRate(m.baseline_mean) : "—"} /{" "}
                              {m.baseline_std != null ? m.baseline_std.toFixed(3) : "—"}
                            </td>
                            <td className="px-3 py-2 tnum text-dim">
                              {m.cutoff != null ? formatRate(m.cutoff) : "—"}
                            </td>
                            <td className="max-w-[220px] px-3 py-2 text-dim">{m.detail}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                <div className="mt-4 border-t border-border pt-3">
                  <p className="mb-1 text-xs text-dim">背离监控（divergence，最近一份周报）</p>
                  {divergenceQ.isLoading ? (
                    <Spinner />
                  ) : divergenceQ.error instanceof ApiClientError ? (
                    <p className="text-sm text-err">{divergenceQ.error.message}</p>
                  ) : divergenceQ.data ? (
                    <div>
                      <p className={`text-base font-semibold ${divergenceTone(divergenceQ.data.status)}`}>
                        {DIVERGENCE_STATUS_LABEL[divergenceQ.data.status] ?? divergenceQ.data.status}
                      </p>
                      {divergenceQ.data.status !== "no_report_yet" && (
                        <div className="mt-2 grid gap-x-4 gap-y-1 text-xs text-dim sm:grid-cols-3">
                          <span>eval_pass_rate：{formatRate(divergenceQ.data.eval_pass_rate)}</span>
                          <span>prod_hit_rate：{formatRate(divergenceQ.data.prod_hit_rate)}</span>
                          <span>gap：{divergenceQ.data.gap != null ? formatRate(divergenceQ.data.gap) : "—"}</span>
                          <span>eval_run_count：{divergenceQ.data.eval_run_count ?? "—"}</span>
                          <span>prod_settled_count：{divergenceQ.data.prod_settled_count ?? "—"}</span>
                          <span>
                            correlation：
                            {divergenceQ.data.correlation != null
                              ? divergenceQ.data.correlation.toFixed(3)
                              : "—"}
                            （{divergenceQ.data.correlation_n_buckets ?? 0} 天配对）
                          </span>
                          <span>alerted：{divergenceQ.data.alerted ? "是" : "否"}</span>
                          <span>gate_frozen：{divergenceQ.data.gate_frozen ? "是" : "否"}</span>
                          <span>generated_at：{formatDateTime(divergenceQ.data.generated_at)}</span>
                        </div>
                      )}
                      {divergenceQ.data.detail && (
                        <p className="mt-2 text-xs text-dim">{divergenceQ.data.detail}</p>
                      )}
                    </div>
                  ) : null}
                </div>
              </div>
            ) : null}
          </section>

          {/* 分数趋势 */}
          <section>
            <h4 className="mb-2 text-sm font-semibold">分数趋势（近 {RUN_LIMIT} 次 run 的 pass_rate）</h4>
            <div className="rounded-lg border border-border bg-panel p-4">
              {runsQ.isLoading ? <Spinner /> : <EvalScoreTrendChart runs={trendRuns} />}
            </div>
          </section>

          {/* 触发 run */}
          <section>
            <EvalRunTriggerForm suiteKey={suiteKey} />
          </section>

          {/* Run 历史 */}
          <section>
            <h4 className="mb-2 text-sm font-semibold">Run 历史</h4>
            {runsQ.isLoading ? (
              <Spinner />
            ) : runsQ.error instanceof ApiClientError ? (
              <p className="text-sm text-err">{runsQ.error.message}</p>
            ) : runs.length ? (
              <div className="overflow-x-auto rounded-lg border border-border">
                <table className="w-full text-xs">
                  <thead className="bg-panel text-dim">
                    <tr>
                      <th className="px-3 py-2 text-left font-normal">触发时间</th>
                      <th className="px-3 py-2 text-left font-normal">trigger</th>
                      <th className="px-3 py-2 text-left font-normal">change_type</th>
                      <th className="px-3 py-2 text-left font-normal">gate_passed</th>
                      <th className="px-3 py-2 text-left font-normal">pass_rate</th>
                      <th className="px-3 py-2 text-left font-normal">visible</th>
                      <th className="px-3 py-2 text-left font-normal">held_out</th>
                      <th className="px-3 py-2 text-left font-normal">candidate_id</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((r) => (
                      <tr key={r.id} className="border-t border-border">
                        <td className="px-3 py-2 text-dim">{formatDateTime(r.started_at)}</td>
                        <td className="px-3 py-2">{r.trigger}</td>
                        <td className="px-3 py-2 text-dim">{r.change_type ?? "—"}</td>
                        <td className={`px-3 py-2 ${gatePassedTone(r.gate_passed)}`}>
                          {formatGatePassed(r.gate_passed)}
                        </td>
                        <td className={`px-3 py-2 tnum ${rateTone(r.pass_rate)}`}>{formatRate(r.pass_rate)}</td>
                        <td className={`px-3 py-2 tnum ${rateTone(r.visible_pass_rate)}`}>
                          {formatRate(r.visible_pass_rate)}
                        </td>
                        <td className={`px-3 py-2 tnum ${rateTone(r.held_out_pass_rate)}`}>
                          {formatRate(r.held_out_pass_rate)}
                        </td>
                        <td className="max-w-[140px] truncate px-3 py-2 text-dim">{r.candidate_id ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="text-sm text-dim">还没有运行记录。</p>
            )}
          </section>

          {/* Threshold 配置（只读） */}
          <section>
            <h4 className="mb-2 text-sm font-semibold">Threshold 配置</h4>
            {gateQ.data?.configured ? (
              <div className="grid gap-3 rounded-lg border border-border bg-panel p-4 text-sm sm:grid-cols-2">
                <div><p className="text-xs text-dim">baseline_score</p><p className="tnum">{gateQ.data.baseline_score ?? "—"}</p></div>
                <div><p className="text-xs text-dim">gate_threshold</p><p className="tnum">{gateQ.data.gate_threshold ?? "—"}</p></div>
                <div><p className="text-xs text-dim">variance_ceiling</p><p className="tnum">{gateQ.data.variance_ceiling ?? "—"}</p></div>
                <div><p className="text-xs text-dim">held_out_ratio</p><p className="tnum">{gateQ.data.held_out_ratio ?? "—"}</p></div>
                <div><p className="text-xs text-dim">approved_by</p><p>{gateQ.data.approved_by ?? "—"}</p></div>
                <div><p className="text-xs text-dim">approved_at</p><p className="text-dim">{formatDateTime(gateQ.data.approved_at)}</p></div>
                {gateQ.data.gate_status === "frozen" && (
                  <div className="sm:col-span-2">
                    <p className="text-xs text-dim">frozen_at</p>
                    <p className="text-err">{formatDateTime(gateQ.data.frozen_at)}（{gateQ.data.frozen_reason || "无记录原因"}）</p>
                  </div>
                )}
              </div>
            ) : (
              <p className="text-sm text-dim">该 suite 还未配置 gate threshold。</p>
            )}
            <p className="mt-2 text-xs text-dim">
              阈值修改需要 L-X 审批凭据（approved_by / proposal_ref），本页只做只读展示，变更走审批流。
            </p>
          </section>

          {/* case_refs（最新版本） */}
          <section>
            <h4 className="mb-2 text-sm font-semibold">case_refs（v{latestVersion?.version ?? "—"}）</h4>
            {latestVersion?.case_refs.length ? (
              <div className="flex flex-wrap gap-1.5">
                {latestVersion.case_refs.map((c) => (
                  <span
                    key={`${c.case_key}@${c.version}`}
                    className="rounded-md border border-border bg-panel px-2 py-1 font-mono text-xs text-dim"
                  >
                    {c.case_key}@v{c.version}
                  </span>
                ))}
              </div>
            ) : (
              <p className="text-sm text-dim">无 case_refs。</p>
            )}
          </section>

          {/* 版本历史 */}
          <section>
            <h4 className="mb-2 text-sm font-semibold">版本历史</h4>
            {suiteQ.isLoading ? (
              <Spinner />
            ) : versions.length ? (
              <div className="overflow-hidden rounded-lg border border-border">
                <table className="w-full text-xs">
                  <thead className="bg-panel text-dim">
                    <tr>
                      <th className="px-3 py-2 text-left font-normal">版本</th>
                      <th className="px-3 py-2 text-left font-normal">描述</th>
                      <th className="px-3 py-2 text-left font-normal">case 数</th>
                      <th className="px-3 py-2 text-left font-normal">状态</th>
                      <th className="px-3 py-2 text-left font-normal">创建人</th>
                      <th className="px-3 py-2 text-left font-normal">创建时间</th>
                    </tr>
                  </thead>
                  <tbody>
                    {[...versions].reverse().map((v) => (
                      <tr key={v.id} className="border-t border-border">
                        <td className="px-3 py-2 font-medium">v{v.version}</td>
                        <td className="max-w-[220px] truncate px-3 py-2 text-dim">{v.description || "—"}</td>
                        <td className="px-3 py-2 tnum">{v.case_refs.length}</td>
                        <td className="px-3 py-2 text-dim">{v.status}</td>
                        <td className="px-3 py-2 text-dim">{v.created_by ?? "—"}</td>
                        <td className="px-3 py-2 text-dim">{formatDateTime(v.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="text-sm text-dim">没有版本记录。</p>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
