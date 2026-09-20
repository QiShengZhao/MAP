import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  Card,
  EmptyState,
  Spinner,
  decodeJwt,
  useAuth,
  type AnnotationTask,
  type AnnotationTaskStatus,
  type AnnotationTaskType,
} from "@thor/shared";

const TASK_TYPES: AnnotationTaskType[] = ["score", "label", "preference_pair"];

const TYPE_LABEL: Record<AnnotationTaskType, string> = {
  score: "评分",
  label: "标签",
  preference_pair: "偏好对比",
};

const STATUS_LABEL: Record<AnnotationTaskStatus, string> = {
  pending: "待领取",
  claimed: "已领取",
  submitted: "已提交",
  expired: "已过期",
};

const STATUS_COLOR: Record<AnnotationTaskStatus, string> = {
  pending: "text-dim border-border",
  claimed: "text-warn border-warn",
  submitted: "text-ok border-ok",
  expired: "text-err border-err",
};

const fieldCls =
  "w-full rounded-md border border-border bg-bg px-3 py-2 text-sm outline-none focus:border-accent";
const smallFieldCls =
  "rounded-md border border-border bg-bg px-2 py-1 text-xs outline-none focus:border-accent";

function shortId(id: string | null | undefined): string {
  return id ? id.slice(0, 8) : "—";
}

function TaskTypeBadge({ type }: { type: AnnotationTaskType }) {
  return (
    <span className="rounded-full border border-border px-2 py-0.5 text-[11px] text-dim">
      {TYPE_LABEL[type]}
    </span>
  );
}

function TaskStatusBadge({ status }: { status: AnnotationTaskStatus }) {
  return (
    <span className={`rounded-full border px-2 py-0.5 text-[11px] ${STATUS_COLOR[status]}`}>
      {STATUS_LABEL[status]}
    </span>
  );
}

/** 待标对象引用的紧凑展示：run/case（score/label 类）或 decision（preference_pair 类）。 */
function TargetRefs({ task }: { task: AnnotationTask }) {
  const refs: string[] = [];
  if (task.target_run_id) refs.push(`run:${shortId(task.target_run_id)}`);
  if (task.target_case_id) refs.push(`case:${shortId(task.target_case_id)}`);
  if (task.target_decision_id) refs.push(`decision:${shortId(task.target_decision_id)}`);
  return (
    <p className="truncate font-mono text-[11px] text-dim" title={refs.join(" · ") || "—"}>
      {refs.length ? refs.join(" · ") : "—"}
    </p>
  );
}

// ---------------------------------------------------------------- 创建任务

function CreateTaskForm({ onCreated }: { onCreated: () => void }) {
  const { admin } = useAuth();
  const [taskType, setTaskType] = useState<AnnotationTaskType>("score");
  const [runId, setRunId] = useState("");
  const [caseId, setCaseId] = useState("");
  const [decisionId, setDecisionId] = useState("");
  const [instructions, setInstructions] = useState("");
  const [err, setErr] = useState("");

  const create = useMutation({
    mutationFn: () =>
      admin.createAnnotationTask({
        task_type: taskType,
        run_id: runId.trim() || undefined,
        case_id: caseId.trim() || undefined,
        decision_id: decisionId.trim() || undefined,
        instructions: instructions.trim(),
      }),
    onSuccess: () => {
      setErr("");
      setRunId("");
      setCaseId("");
      setDecisionId("");
      setInstructions("");
      onCreated();
    },
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "创建失败"),
  });

  const needsRunCase = taskType === "score" || taskType === "label";
  const hasAnyRef = !!(runId.trim() || caseId.trim() || decisionId.trim());
  const canCreate = needsRunCase
    ? !!runId.trim() && !!caseId.trim()
    : hasAnyRef;

  return (
    <Card>
      <div className="grid gap-3 sm:grid-cols-4">
        <label className="block">
          <span className="mb-1 block text-xs text-dim">任务类型</span>
          <select
            value={taskType}
            onChange={(e) => setTaskType(e.target.value as AnnotationTaskType)}
            className={fieldCls}
          >
            {TASK_TYPES.map((t) => (
              <option key={t} value={t}>
                {TYPE_LABEL[t]}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="mb-1 block text-xs text-dim">
            run_id{needsRunCase ? "（必填）" : ""}
          </span>
          <input
            value={runId}
            onChange={(e) => setRunId(e.target.value)}
            placeholder="eval_registry_runs.id"
            className={fieldCls}
          />
        </label>
        <label className="block">
          <span className="mb-1 block text-xs text-dim">
            case_id{needsRunCase ? "（必填）" : ""}
          </span>
          <input
            value={caseId}
            onChange={(e) => setCaseId(e.target.value)}
            placeholder="eval_registry_cases.id"
            className={fieldCls}
          />
        </label>
        <label className="block">
          <span className="mb-1 block text-xs text-dim">decision_id（可选）</span>
          <input
            value={decisionId}
            onChange={(e) => setDecisionId(e.target.value)}
            placeholder="agent_decisions.id"
            className={fieldCls}
          />
        </label>
      </div>
      <label className="mt-3 block">
        <span className="mb-1 block text-xs text-dim">标注说明（可选）</span>
        <textarea
          value={instructions}
          onChange={(e) => setInstructions(e.target.value)}
          rows={2}
          placeholder="给标注员的额外说明"
          className={fieldCls}
        />
      </label>
      {!needsRunCase && (
        <p className="mt-2 text-xs text-dim">
          preference_pair 类至少需要 run_id / case_id / decision_id 三者之一。
        </p>
      )}
      {err && <p className="mt-2 text-sm text-err">{err}</p>}
      <div className="mt-3 flex justify-end">
        <Button disabled={create.isPending || !canCreate} onClick={() => create.mutate()}>
          创建任务
        </Button>
      </div>
    </Card>
  );
}

// ---------------------------------------------------------------- 提交表单（按类型三选一）

interface SubmitFormProps {
  onSubmit: (payload: Record<string, unknown>) => void;
  submitting: boolean;
  error: string;
}

function ScoreForm({ onSubmit, submitting, error }: SubmitFormProps) {
  const [score, setScore] = useState("0.5");
  const [passed, setPassed] = useState(true);
  const [notes, setNotes] = useState("");

  const num = Number(score);
  const inRange = Number.isFinite(num) && num >= 0 && num <= 1;

  return (
    <div className="space-y-2">
      <label className="block">
        <span className="mb-1 block text-xs text-dim">soft_score（0 ~ 1）</span>
        <input
          type="number"
          min={0}
          max={1}
          step={0.01}
          value={score}
          onChange={(e) => setScore(e.target.value)}
          className={smallFieldCls + " w-full"}
        />
        {!inRange && <span className="text-[11px] text-err">必须是 0 到 1 之间的数值</span>}
      </label>
      <label className="flex items-center gap-2 text-xs text-dim">
        <input type="checkbox" checked={passed} onChange={(e) => setPassed(e.target.checked)} />
        通过（passed）
      </label>
      <input
        value={notes}
        onChange={(e) => setNotes(e.target.value)}
        placeholder="备注（可选）"
        className={smallFieldCls + " w-full"}
      />
      {error && <p className="text-[11px] text-err">{error}</p>}
      <Button
        className="w-full"
        disabled={submitting || !inRange}
        onClick={() => onSubmit({ soft_score: num, passed, notes })}
      >
        提交评分
      </Button>
    </div>
  );
}

function LabelForm({ onSubmit, submitting, error }: SubmitFormProps) {
  const PRESETS = ["合格", "不合格", "需复核"];
  const [label, setLabel] = useState("");
  const [passed, setPassed] = useState(true);

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1">
        {PRESETS.map((p) => (
          <button
            key={p}
            type="button"
            onClick={() => setLabel(p)}
            className={`rounded-full border px-2 py-0.5 text-[11px] ${
              label === p ? "border-accent text-accent" : "border-border text-dim"
            }`}
          >
            {p}
          </button>
        ))}
      </div>
      <input
        value={label}
        onChange={(e) => setLabel(e.target.value)}
        placeholder="标签内容（或点击上方预设）"
        className={smallFieldCls + " w-full"}
      />
      <label className="flex items-center gap-2 text-xs text-dim">
        <input type="checkbox" checked={passed} onChange={(e) => setPassed(e.target.checked)} />
        通过（passed）
      </label>
      {error && <p className="text-[11px] text-err">{error}</p>}
      <Button
        className="w-full"
        disabled={submitting || !label.trim()}
        onClick={() => onSubmit({ label: label.trim(), passed })}
      >
        提交标签
      </Button>
    </div>
  );
}

function PreferencePairForm({ onSubmit, submitting, error }: SubmitFormProps) {
  const [a, setA] = useState("");
  const [b, setB] = useState("");
  const [preferred, setPreferred] = useState<"a" | "b" | null>(null);

  const canSubmit = !!a.trim() && !!b.trim() && preferred !== null;

  function submit() {
    if (!canSubmit) return;
    const chosen = preferred === "a" ? a.trim() : b.trim();
    const rejected = preferred === "a" ? b.trim() : a.trim();
    onSubmit({ chosen, rejected });
  }

  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 gap-2">
        <div
          className={`rounded-md border p-2 ${
            preferred === "a" ? "border-accent bg-accent/5" : "border-border"
          }`}
        >
          <p className="mb-1 text-[11px] text-dim">候选 A</p>
          <textarea
            value={a}
            onChange={(e) => setA(e.target.value)}
            rows={2}
            placeholder="A 侧内容 / 决策引用"
            className={smallFieldCls + " w-full"}
          />
          <button
            type="button"
            onClick={() => setPreferred("a")}
            className={`mt-1 w-full rounded-md border px-2 py-1 text-[11px] ${
              preferred === "a" ? "border-accent text-accent" : "border-border text-dim"
            }`}
          >
            A 更优
          </button>
        </div>
        <div
          className={`rounded-md border p-2 ${
            preferred === "b" ? "border-accent bg-accent/5" : "border-border"
          }`}
        >
          <p className="mb-1 text-[11px] text-dim">候选 B</p>
          <textarea
            value={b}
            onChange={(e) => setB(e.target.value)}
            rows={2}
            placeholder="B 侧内容 / 决策引用"
            className={smallFieldCls + " w-full"}
          />
          <button
            type="button"
            onClick={() => setPreferred("b")}
            className={`mt-1 w-full rounded-md border px-2 py-1 text-[11px] ${
              preferred === "b" ? "border-accent text-accent" : "border-border text-dim"
            }`}
          >
            B 更优
          </button>
        </div>
      </div>
      {error && <p className="text-[11px] text-err">{error}</p>}
      <Button className="w-full" disabled={submitting || !canSubmit} onClick={submit}>
        提交偏好
      </Button>
    </div>
  );
}

// ---------------------------------------------------------------- 任务卡片

function TaskCard({
  task,
  myUserId,
  onClaim,
  onSubmit,
  claiming,
  submitting,
  submitError,
}: {
  task: AnnotationTask;
  myUserId: string;
  onClaim: (id: string) => void;
  onSubmit: (id: string, payload: Record<string, unknown>) => void;
  claiming: boolean;
  submitting: boolean;
  submitError: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const isMine = task.claimed_by === myUserId;

  return (
    <div className="rounded-md border border-border bg-panel p-3 text-xs">
      <div className="mb-1 flex items-center justify-between gap-2">
        <div className="flex items-center gap-1">
          <TaskTypeBadge type={task.task_type} />
          <TaskStatusBadge status={task.status} />
        </div>
        <span className="font-mono text-dim">{shortId(task.id)}</span>
      </div>
      <TargetRefs task={task} />
      {task.instructions && (
        <p className="mt-1 truncate text-dim" title={task.instructions}>
          {task.instructions}
        </p>
      )}

      {task.status === "pending" && (
        <Button
          className="mt-2 w-full px-2 py-1 text-xs"
          variant="ghost"
          disabled={claiming}
          onClick={() => onClaim(task.id)}
        >
          领取
        </Button>
      )}

      {task.status === "claimed" && (
        <>
          <p className="mt-2 text-dim">
            领取人：{isMine ? <span className="text-accent">我</span> : shortId(task.claimed_by)}
          </p>
          {isMine ? (
            <>
              <Button
                className="mt-1 w-full px-2 py-1 text-xs"
                variant="ghost"
                onClick={() => setExpanded((v) => !v)}
              >
                {expanded ? "收起" : "填写并提交"}
              </Button>
              {expanded && (
                <div className="mt-2 border-t border-border pt-2">
                  {task.task_type === "score" && (
                    <ScoreForm
                      submitting={submitting}
                      error={submitError}
                      onSubmit={(payload) => onSubmit(task.id, payload)}
                    />
                  )}
                  {task.task_type === "label" && (
                    <LabelForm
                      submitting={submitting}
                      error={submitError}
                      onSubmit={(payload) => onSubmit(task.id, payload)}
                    />
                  )}
                  {task.task_type === "preference_pair" && (
                    <PreferencePairForm
                      submitting={submitting}
                      error={submitError}
                      onSubmit={(payload) => onSubmit(task.id, payload)}
                    />
                  )}
                </div>
              )}
            </>
          ) : (
            <p className="mt-1 text-[11px] text-dim">由他人领取，等待提交或过期回收。</p>
          )}
        </>
      )}

      {task.status === "submitted" && (
        <>
          <p className="mt-2 text-dim">提交人：{shortId(task.submitted_by)}</p>
          <pre className="mt-1 max-h-16 overflow-auto whitespace-pre-wrap break-words rounded bg-bg p-1 text-[10px] text-dim">
            {JSON.stringify(task.submission_payload, null, 0)}
          </pre>
        </>
      )}

      {task.status === "expired" && (
        <p className="mt-2 text-dim">
          曾由 {shortId(task.claimed_by)} 领取，已过期回收
          {task.expired_at ? `（${task.expired_at}）` : ""}。
        </p>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- 页面

const COLUMNS: Array<{ key: AnnotationTaskStatus; title: string }> = [
  { key: "pending", title: "待领取" },
  { key: "claimed", title: "已领取" },
  { key: "submitted", title: "已提交" },
  { key: "expired", title: "已过期" },
];

export function AnnotationPage() {
  const { admin, session } = useAuth();
  const qc = useQueryClient();
  const [showCreate, setShowCreate] = useState(false);
  const [claimErr, setClaimErr] = useState("");
  const [submitErr, setSubmitErr] = useState<Record<string, string>>({});

  const myUserId = useMemo(
    () => (session ? decodeJwt(session.accessToken)?.sub ?? "" : ""),
    [session],
  );

  const tasks = useQuery({
    queryKey: ["annotation-tasks"],
    queryFn: () => admin.listAnnotationTasks(),
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["annotation-tasks"] });
  }

  const claim = useMutation({
    mutationFn: (id: string) => admin.claimAnnotationTask(id),
    onSuccess: () => {
      setClaimErr("");
      invalidate();
    },
    onError: (e) => {
      // 409（被别人抢先）必须明确提示 + 刷新列表，不能静默失败。
      setClaimErr(
        e instanceof ApiClientError
          ? e.status === 409
            ? `领取失败：${e.message}（列表已刷新，该任务可能已被他人领取）`
            : e.message
          : "领取失败",
      );
      invalidate();
    },
  });

  const submit = useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: Record<string, unknown> }) =>
      admin.submitAnnotationTask(id, payload),
    onSuccess: (_data, vars) => {
      setSubmitErr((m) => ({ ...m, [vars.id]: "" }));
      invalidate();
    },
    onError: (e, vars) => {
      const msg = e instanceof ApiClientError ? e.message : "提交失败";
      setSubmitErr((m) => ({ ...m, [vars.id]: msg }));
      invalidate();
    },
  });

  const reclaim = useMutation({
    mutationFn: () => admin.reclaimExpiredAnnotationTasks(),
    onSuccess: () => invalidate(),
  });

  const rows = tasks.data?.tasks ?? [];
  const byStatus = (s: AnnotationTaskStatus) => rows.filter((r) => r.status === s);

  return (
    <div className="mx-auto flex h-full max-w-7xl flex-col gap-4 overflow-y-auto p-6">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold">标注工作台</h2>
          <p className="text-sm text-dim">
            人工标注任务的领取与提交（score / label / preference_pair）。
          </p>
        </div>
        <div className="flex gap-2">
          <Button variant="ghost" onClick={() => reclaim.mutate()} disabled={reclaim.isPending}>
            回收超时任务
          </Button>
          <Button onClick={() => setShowCreate((v) => !v)}>
            {showCreate ? "取消" : "创建任务"}
          </Button>
        </div>
      </div>

      {showCreate && <CreateTaskForm onCreated={() => setShowCreate(false)} />}
      {claimErr && <p className="text-sm text-err">{claimErr}</p>}

      {tasks.isLoading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : rows.length ? (
        <div className="grid flex-1 grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {COLUMNS.map((col) => {
            const items = byStatus(col.key);
            return (
              <Card key={col.key} className="flex min-h-0 flex-col overflow-hidden">
                <div className="mb-2 flex items-center justify-between">
                  <h3 className="text-sm font-semibold">{col.title}</h3>
                  <span className="text-xs text-dim">{items.length}</span>
                </div>
                <div className="flex-1 space-y-2 overflow-y-auto">
                  {items.length ? (
                    items.map((t) => (
                      <TaskCard
                        key={t.id}
                        task={t}
                        myUserId={myUserId}
                        claiming={claim.isPending}
                        submitting={submit.isPending}
                        submitError={submitErr[t.id] ?? ""}
                        onClaim={(id) => claim.mutate(id)}
                        onSubmit={(id, payload) => submit.mutate({ id, payload })}
                      />
                    ))
                  ) : (
                    <p className="py-6 text-center text-xs text-dim">暂无任务</p>
                  )}
                </div>
              </Card>
            );
          })}
        </div>
      ) : (
        <EmptyState title="暂无标注任务" hint="点击右上角「创建任务」新建一条。" />
      )}
    </div>
  );
}
