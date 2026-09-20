import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@thor/shared";

/** change_type 四个取值——见 backend/app/engine/eval/change_gate.py 的
 * ChangeType 枚举（prompt/model/playbook/tool）。留空传 undefined，
 * 后端字段本身是可选的（不是每次 run 都关联一次具体改动）。 */
const CHANGE_TYPES = [
  { value: "", label: "（不关联改动）" },
  { value: "prompt", label: "prompt" },
  { value: "model", label: "model" },
  { value: "playbook", label: "playbook" },
  { value: "tool", label: "tool" },
];

export function EvalRunTriggerForm({ suiteKey }: { suiteKey: string }) {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [changeType, setChangeType] = useState("");
  const [trigger, setTrigger] = useState("manual");
  const [candidateId, setCandidateId] = useState("");
  const [includeHeldOut, setIncludeHeldOut] = useState(true);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");

  const run = useMutation({
    mutationFn: () =>
      admin.triggerEvalRun(suiteKey, {
        trigger: trigger.trim() || "manual",
        include_held_out: includeHeldOut,
        change_type: changeType || undefined,
        candidate_id: candidateId.trim() || undefined,
      }),
    onSuccess: (run) => {
      setErr("");
      setOk(`已触发 run（${run.id}），gate_passed=${run.gate_passed === null ? "样本不足" : run.gate_passed}`);
      qc.invalidateQueries({ queryKey: ["eval-runs", suiteKey] });
      qc.invalidateQueries({ queryKey: ["eval-gate", suiteKey] });
      qc.invalidateQueries({ queryKey: ["eval-regression", suiteKey] });
    },
    onError: (e) => {
      setOk("");
      // 后端把 EvalNotFoundError/EvalGateFrozenError/EvalServiceError 映射成
      // 404/409/422，ApiClientError.message 直接透传 detail 字符串。
      setErr(e instanceof ApiClientError ? `${e.status}：${e.message}` : "触发失败");
    },
  });

  return (
    <div className="rounded-lg border border-border bg-panel p-4">
      <h4 className="mb-3 text-sm font-semibold">触发新 run</h4>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block">
          <span className="mb-1 block text-xs text-dim">change_type</span>
          <select
            value={changeType}
            onChange={(e) => setChangeType(e.target.value)}
            className="w-full rounded-md border border-border bg-bg px-3 py-2 text-sm outline-none focus:border-accent"
          >
            {CHANGE_TYPES.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="mb-1 block text-xs text-dim">trigger</span>
          <input
            value={trigger}
            onChange={(e) => setTrigger(e.target.value)}
            placeholder="manual / ci / scheduled"
            className="w-full rounded-md border border-border bg-bg px-3 py-2 text-sm outline-none focus:border-accent"
          />
        </label>
        <label className="block">
          <span className="mb-1 block text-xs text-dim">candidate_id（可选）</span>
          <input
            value={candidateId}
            onChange={(e) => setCandidateId(e.target.value)}
            className="w-full rounded-md border border-border bg-bg px-3 py-2 text-sm outline-none focus:border-accent"
          />
        </label>
        <label className="flex items-center gap-2 self-end pb-2 text-sm">
          <input
            type="checkbox"
            checked={includeHeldOut}
            onChange={(e) => setIncludeHeldOut(e.target.checked)}
          />
          包含 held-out 样本
        </label>
      </div>
      <div className="mt-3 flex items-center justify-end gap-3">
        {err && <p className="text-sm text-err">{err}</p>}
        {ok && <p className="text-sm text-ok">{ok}</p>}
        <Button onClick={() => run.mutate()} disabled={run.isPending}>
          {run.isPending ? "触发中…" : "触发 run"}
        </Button>
      </div>
    </div>
  );
}
