import { useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ApiClientError, EmptyState, Spinner, useAuth } from "@thor/shared";
import { EvalSuiteDetailPanel } from "../components/eval/EvalSuiteDetailPanel";
import { GATE_STATUS_LABEL, gateStatusTone, formatDateTime } from "../components/eval/evalFormat";

/** Eval Registry 操作面（3B0-4）：suite 列表 + 详情（版本历史/case_refs/
 * threshold 只读/run 历史/分数趋势/gate 面板/触发 run）。消费
 * backend/app/api/routes_eval.py（/v1/eval/*，platform_admin 鉴权）。 */
export function EvalPage() {
  const { admin } = useAuth();
  const navigate = useNavigate();
  const { suiteKey } = useParams();
  const [domain, setDomain] = useState("");

  const suitesQ = useQuery({
    queryKey: ["eval-suites", domain],
    queryFn: () => admin.listEvalSuites({ domain: domain || undefined }),
  });

  // GET /v1/eval/suites 已经是「每个 suite_key 只回最新版本一行」
  // （service.list_suites docstring），这里只需要排个序，不用再聚合。
  const rows = [...(suitesQ.data?.suites ?? [])].sort((a, b) =>
    a.suite_key.localeCompare(b.suite_key),
  );

  return (
    <div className="mx-auto max-w-6xl overflow-y-auto p-6">
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold">Eval Registry</h2>
          <p className="mt-1 text-sm text-dim">
            Suite / run / gate 只读操作面 + 触发 run。阈值修改走审批流，本页不提供修改入口。
          </p>
        </div>
        <input
          value={domain}
          onChange={(e) => setDomain(e.target.value)}
          placeholder="按 domain 过滤"
          className="w-48 rounded-md border border-border bg-bg px-3 py-1.5 text-sm outline-none focus:border-accent"
        />
      </div>

      {suitesQ.error instanceof ApiClientError && (
        <p className="mb-3 text-sm text-err">{suitesQ.error.message}</p>
      )}

      {suitesQ.isLoading ? (
        <Spinner />
      ) : rows.length ? (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-4 py-3 text-left">suite_key</th>
                <th className="px-4 py-3 text-left">domain</th>
                <th className="px-4 py-3 text-left">最新版本</th>
                <th className="px-4 py-3 text-left">gate_status</th>
                <th className="px-4 py-3 text-left">创建时间</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((s) => (
                <tr
                  key={s.suite_key}
                  className="cursor-pointer border-t border-border hover:bg-surface"
                  onClick={() => navigate(`/eval/${encodeURIComponent(s.suite_key)}`)}
                >
                  <td className="px-4 py-3 font-medium text-accent">{s.suite_key}</td>
                  <td className="px-4 py-3 text-dim">{s.domain || "—"}</td>
                  <td className="px-4 py-3 tnum">v{s.version}</td>
                  <td className="px-4 py-3">
                    <SuiteGateBadge suiteKey={s.suite_key} />
                  </td>
                  <td className="px-4 py-3 text-dim">{formatDateTime(s.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="暂无 eval suite" hint="通过后端 API 创建 suite 后会显示在这里。" />
      )}

      {suiteKey && (
        <EvalSuiteDetailPanel
          suiteKey={decodeURIComponent(suiteKey)}
          onClose={() => navigate("/eval")}
        />
      )}
    </div>
  );
}

/** 列表行内的 gate 红绿/frozen 徽标——单独发一次轻量请求，不把整页
 * suite 列表接口拖成「顺带把所有 gate 都查一遍」的重接口。 */
function SuiteGateBadge({ suiteKey }: { suiteKey: string }) {
  const { admin } = useAuth();
  const { data, isLoading } = useQuery({
    queryKey: ["eval-gate-badge", suiteKey],
    queryFn: () => admin.evalGateStatus(suiteKey),
  });
  if (isLoading) return <Spinner className="h-3 w-3" />;
  const status = data?.gate_status ?? "unconfigured";
  return (
    <span className={`rounded-full border border-border px-2 py-0.5 text-[11px] ${gateStatusTone(status)}`}>
      {GATE_STATUS_LABEL[status] ?? status}
    </span>
  );
}
