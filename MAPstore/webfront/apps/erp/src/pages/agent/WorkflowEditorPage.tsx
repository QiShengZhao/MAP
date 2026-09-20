import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  Spinner,
  useAuth,
  type OnCompleteLink,
  type WorkflowEdge,
  type WorkflowNode,
} from "@shop/shared";
import { agentApi } from "../../agentApi";

const NODE_W = 190;
const NODE_H: Record<string, number> = {
  agent: 100, tool: 74, condition: 74,
  loop: 84, join: 74, approval: 84, workflow: 84,
};
const NODE_ICON: Record<string, string> = {
  agent: "🧠", tool: "🔧", condition: "◆",
  loop: "🔁", join: "⨝", approval: "✋", workflow: "⇄",
};
const NODE_TINT: Record<string, string> = {
  agent: "border-purple/40 bg-purple/5",
  tool: "border-blue/40 bg-blue/5",
  condition: "border-amber/40 bg-amber/5",
  loop: "border-cyan/40 bg-cyan/5",
  join: "border-emerald/40 bg-emerald/5",
  approval: "border-rose/40 bg-rose/5",
  workflow: "border-indigo/40 bg-indigo/5",
};

type Selection =
  | { kind: "node"; id: string }
  | { kind: "edge"; key: string }
  | null;

function edgeKey(e: WorkflowEdge) {
  return `${e.from}->${e.to}`;
}

function nodePos(n: WorkflowNode) {
  return n.position ?? { x: 0, y: 0 };
}

function nodeSize(n: WorkflowNode) {
  return { w: NODE_W, h: NODE_H[n.type] ?? 80 };
}

function edgePath(from: WorkflowNode, to: WorkflowNode) {
  const p1 = nodePos(from);
  const p2 = nodePos(to);
  const h1 = nodeSize(from).h;
  const h2 = nodeSize(to).h;
  const x1 = p1.x + NODE_W;
  const y1 = p1.y + h1 / 2;
  const x2 = p2.x;
  const y2 = p2.y + h2 / 2;
  const dx = Math.max(48, (x2 - x1) / 2);
  return {
    d: `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`,
    mid: bezierMid(x1, y1, x2, y2, dx),
  };
}

function bezierMid(x1: number, y1: number, x2: number, y2: number, dx: number) {
  const t = 0.5;
  const u = 1 - t;
  const x =
    u * u * u * x1 + 3 * u * u * t * (x1 + dx) + 3 * u * t * t * (x2 - dx) + t * t * t * x2;
  const y = u * u * u * y1 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t * t * t * y2;
  return { x, y };
}

/** 可视化 DAG 画布编辑器：拖拽节点 / 连线 / 节点与边属性编辑 / 保存校验运行。 */
export function WorkflowEditorPage() {
  const { workflowId } = useParams();
  const navigate = useNavigate();
  const { api, user } = useAuth();
  const qc = useQueryClient();
  const [nodes, setNodes] = useState<WorkflowNode[]>([]);
  const [edges, setEdges] = useState<WorkflowEdge[]>([]);
  const [wfName, setWfName] = useState("");
  const [wfDesc, setWfDesc] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [sel, setSel] = useState<Selection>(null);
  const [linkingFrom, setLinkingFrom] = useState<string | null>(null);
  const [err, setErr] = useState("");
  const [saved, setSaved] = useState(false);
  const [showRun, setShowRun] = useState(false);
  const [payloadText, setPayloadText] = useState("{}");
  const [onComplete, setOnComplete] = useState<OnCompleteLink[]>([]);
  const [showLink, setShowLink] = useState(false);
  const [errNodeId, setErrNodeId] = useState<string | null>(null);

  const { data: wf, isLoading } = useQuery({
    queryKey: ["workflow", workflowId],
    queryFn: () => agentApi(api).agentWorkflow(workflowId ?? ""),
    enabled: !!workflowId,
  });

  useEffect(() => {
    if (wf && !loaded) {
      setNodes(wf.nodes ?? []);
      setEdges(wf.edges ?? []);
      setWfName(wf.name ?? "");
      setWfDesc(wf.description ?? "");
      setOnComplete(wf.on_complete ?? []);
      setLoaded(true);
      setSaved(true); // 初始快照 = 服务端状态
    }
  }, [wf, loaded]);

  // 未保存更改时拦截关闭 / 刷新
  useEffect(() => {
    if (!loaded) return;
    function onBefore(e: BeforeUnloadEvent) {
      if (!saved) {
        e.preventDefault();
        e.returnValue = "";
      }
    }
    window.addEventListener("beforeunload", onBefore);
    return () => window.removeEventListener("beforeunload", onBefore);
  }, [loaded, saved]);

  // 保存 / 校验失败时，定位到错误信息中提到的节点并滚动到视野
  useEffect(() => {
    if (!errNodeId) return;
    document
      .querySelector(`[data-node-id="${errNodeId}"]`)
      ?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [errNodeId]);

  const agents = useQuery({ queryKey: ["agents"], queryFn: () => user.listAgents() });
  const skills = useQuery({ queryKey: ["skills"], queryFn: () => user.listSkills() });
  const mcpServers = useQuery({
    queryKey: ["mcp-servers"],
    queryFn: () => agentApi(api).agentMcpServers(),
  });
  const workflows = useQuery({
    queryKey: ["workflows"],
    queryFn: () => agentApi(api).agentWorkflows(),
  });

  function onErr(e: unknown) {
    const msg = e instanceof ApiClientError ? e.message : "操作失败";
    setErr(msg);
    // 后端校验错误形如「workflow 节点 调B 引用的编排不存在: ...」，
    // 解析节点名并在画布上高亮定位
    const m = msg.match(/节点\s+([^\s：:，。]+)/);
    const bad = m ? nodes.find((n) => n.name === m[1]) : undefined;
    setErrNodeId(bad?.id ?? null);
    if (bad) setSel({ kind: "node", id: bad.id });
  }

  // ── 图编辑操作 ──
  function nextNodeId() {
    let i = 1;
    while (nodes.some((n) => n.id === `n${i}`)) i++;
    return `n${i}`;
  }

  function addNode(type: WorkflowNode["type"]) {
    const id = nextNodeId();
    const base =
      type === "agent" ? 60 : type === "tool" || type === "join" ? 30 : 0;
    const name =
      type === "agent" ? "新 Agent" :
      type === "tool" ? "新工具" :
      type === "condition" ? "新条件" :
      type === "loop" ? "新循环" :
      type === "join" ? "新汇总" :
      type === "workflow" ? "子流程" : "新审批";
    const node: WorkflowNode = {
      id,
      name,
      type,
      max_turns: 8,
      retry: 0,
      mcp: true,
      expression: type === "condition" ? "1 > 0" : undefined,
      items: type === "loop" ? "{{trigger.items}}" : undefined,
      max_iter: type === "loop" ? 100 : undefined,
      mode: type === "loop" ? "serial" : undefined,
      timeout_sec: type === "loop" ? 0 :
        type === "approval" || type === "workflow" ? 3600 : undefined,
      source: type === "join" ? "" : undefined,
      aggregate: type === "join" ? "list" : undefined,
      separator: type === "join" ? ", " : undefined,
      title: type === "approval" ? "请审批" : undefined,
      description: type === "approval" ? "" : undefined,
      approvers: type === "approval" ? [] : undefined,
      workflow_id: type === "workflow" ? "" : undefined,
      payload: type === "workflow" ? {} : undefined,
      wait: type === "workflow" ? true : undefined,
      position: { x: 80 + nodes.length * 36, y: 60 + nodes.length * 48 + base },
    };
    setNodes([...nodes, node]);
    setSel({ kind: "node", id });
    setSaved(false);
  }

  function updateNode(id: string, patch: Partial<WorkflowNode>) {
    setNodes((prev) => prev.map((n) => (n.id === id ? { ...n, ...patch } : n)));
    setSaved(false);
  }

  function deleteNode(id: string) {
    setNodes((prev) => prev.filter((n) => n.id !== id));
    setEdges((prev) => prev.filter((e) => e.from !== id && e.to !== id));
    setSel(null);
    if (linkingFrom === id) setLinkingFrom(null);
    setSaved(false);
  }

  function completeLink(toId: string) {
    if (!linkingFrom || linkingFrom === toId) {
      setLinkingFrom(null);
      return;
    }
    const from = nodes.find((n) => n.id === linkingFrom);
    if (edges.some((e) => e.from === linkingFrom && e.to === toId)) {
      setLinkingFrom(null);
      return;
    }
    const when = from?.type === "condition" ? "true" : undefined;
    setEdges((prev) => [...prev, { from: linkingFrom, to: toId, when }]);
    setLinkingFrom(null);
    setSaved(false);
  }

  function updateEdgeWhen(key: string, when: "true" | "false" | undefined) {
    setEdges((prev) =>
      prev.map((e) => (edgeKey(e) === key ? { ...e, when } : e)),
    );
    setSaved(false);
  }

  function updateEdgeOnError(key: string, on: boolean) {
    setEdges((prev) =>
      prev.map((e) =>
        edgeKey(e) === key
          ? { ...e, on_error: on, when: on ? undefined : e.when }
          : e,
      ),
    );
    setSaved(false);
  }

  function deleteEdge(key: string) {
    setEdges((prev) => prev.filter((e) => edgeKey(e) !== key));
    setSel(null);
    setSaved(false);
  }

  // ── 保存 / 校验 / 运行 ──
  const draft = (): {
    name: string;
    nodes: WorkflowNode[];
    edges: WorkflowEdge[];
    on_complete: OnCompleteLink[];
  } => ({
    name: wfName.trim() || "未命名编排",
    nodes,
    edges,
    on_complete: onComplete,
  });

  const save = useMutation({
    mutationFn: () =>
      agentApi(api).updateAgentWorkflow(workflowId ?? "", {
        ...draft(),
        description: wfDesc,
        enabled: wf?.enabled ?? true,
      }),
    onSuccess: () => {
      setErr("");
      setErrNodeId(null);
      setSaved(true);
      qc.invalidateQueries({ queryKey: ["workflows"] });
      qc.invalidateQueries({ queryKey: ["workflow", workflowId] });
    },
    onError: onErr,
  });

  const validate = useMutation({
    mutationFn: () => agentApi(api).validateAgentWorkflow(workflowId ?? "", draft()),
    onSuccess: () => {
      // 校验通过不代表已保存，不置 saved
      setErr("");
      setErrNodeId(null);
    },
    onError: onErr,
  });

  const trigger = useMutation({
    mutationFn: (payload: Record<string, unknown>) =>
      agentApi(api).triggerAgentWorkflow(workflowId ?? "", payload),
    onSuccess: (res) => {
      setErr("");
      navigate(`/agent/workflow-runs/${res.run_id}`);
    },
    onError: onErr,
  });

  function onRun() {
    let payload: Record<string, unknown>;
    try {
      payload = JSON.parse(payloadText) as Record<string, unknown>;
    } catch {
      setErr("触发参数不是合法 JSON。");
      return;
    }
    trigger.mutate(payload);
  }

  const selNode = sel?.kind === "node" ? nodes.find((n) => n.id === sel.id) : null;
  const selEdge =
    sel?.kind === "edge" ? edges.find((e) => edgeKey(e) === sel.key) : null;

  if (isLoading && !loaded) {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner />
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col">
      {/* 顶栏 */}
      <div className="flex items-center gap-3 border-b border-border bg-panel px-4 py-2">
        <Button
          variant="ghost"
          className="px-2 py-1 text-xs"
          onClick={() => {
            if (loaded && !saved) {
              if (!window.confirm("有未保存的更改，确定返回列表？")) return;
            }
            navigate("/agent/workflows");
          }}
        >
          ← 返回
        </Button>
        <input
          value={wfName}
          onChange={(e) => {
            setWfName(e.target.value);
            setSaved(false);
          }}
          className="w-48 rounded-md border border-border bg-bg px-2 py-1 text-sm outline-none focus:border-accent"
        />
        <input
          value={wfDesc}
          onChange={(e) => {
            setWfDesc(e.target.value);
            setSaved(false);
          }}
          placeholder="描述"
          className="hidden w-64 rounded-md border border-border bg-bg px-2 py-1 text-sm outline-none focus:border-accent sm:block"
        />
        {saved && <span className="text-xs text-ok">已保存</span>}
        {loaded && !saved && (
          <span className="text-xs text-amber">● 未保存</span>
        )}
        {err && <span className="truncate text-xs text-err">{err}</span>}
        <div className="flex-1" />
        {linkingFrom && (
          <span className="text-xs text-accent">
            点击目标节点完成连线（Esc 取消）
          </span>
        )}
        <Button
          variant="ghost"
          className="px-2 py-1 text-xs"
          onClick={() => validate.mutate()}
          disabled={validate.isPending}
        >
          校验
        </Button>
        <Button
          variant="ghost"
          className="px-2 py-1 text-xs"
          onClick={() => setShowLink(true)}
        >
          ⇄ 联动
        </Button>
        <Button
          className="px-2 py-1 text-xs"
          onClick={() => save.mutate()}
          disabled={save.isPending}
        >
          保存
        </Button>
        <Button
          variant="primary"
          className="px-2 py-1 text-xs"
          onClick={() => setShowRun(true)}
          disabled={nodes.length === 0}
        >
          运行
        </Button>
      </div>

      <div className="flex min-h-0 flex-1">
        {/* 左侧工具栏 */}
        <div className="w-36 shrink-0 space-y-2 border-r border-border bg-panel p-3">
          <p className="text-xs font-semibold text-dim">添加节点</p>
          <Button className="w-full justify-center px-2 py-1.5 text-xs" onClick={() => addNode("agent")}>
            🧠 Agent
          </Button>
          <Button className="w-full justify-center px-2 py-1.5 text-xs" onClick={() => addNode("tool")}>
            🔧 工具
          </Button>
          <Button className="w-full justify-center px-2 py-1.5 text-xs" onClick={() => addNode("condition")}>
            ◆ 条件
          </Button>
          <Button className="w-full justify-center px-2 py-1.5 text-xs" onClick={() => addNode("loop")}>
            🔁 循环
          </Button>
          <Button className="w-full justify-center px-2 py-1.5 text-xs" onClick={() => addNode("join")}>
            ⨝ 汇总
          </Button>
          <Button className="w-full justify-center px-2 py-1.5 text-xs" onClick={() => addNode("approval")}>
            ✋ 审批
          </Button>
          <Button className="w-full justify-center px-2 py-1.5 text-xs" onClick={() => addNode("workflow")}>
            ⇄ 子流程
          </Button>
          <p className="pt-2 text-[11px] leading-relaxed text-dim">
            Agent 通过 MCP 处理业务；
            <br />
            Skill 作为业务 SOP 注入；
            <br />
            循环对列表逐项处理，汇总
            <br />
            聚合各轮结果，审批等待
            <br />
            子流程调用其他编排协同。
          </p>
        </div>

        {/* 画布 */}
        <div
          className="relative min-w-0 flex-1 overflow-auto bg-bg"
          onClick={() => {
            if (!linkingFrom) setSel(null);
          }}
        >
          <div className="relative h-[1600px] w-[2400px]">
            <svg className="pointer-events-none absolute inset-0 h-full w-full">
              {edges.map((e, i) => {
                const from = nodes.find((n) => n.id === e.from);
                const to = nodes.find((n) => n.id === e.to);
                if (!from || !to) return null;
                const key = edgeKey(e);
                const path = edgePath(from, to);
                const selected = selEdge != null && edgeKey(selEdge) === key;
                return (
                  <g key={`${key}-${i}`} className="pointer-events-auto">
                    <path
                      d={path.d}
                      stroke="transparent"
                      strokeWidth={14}
                      fill="none"
                      onClick={(ev) => {
                        ev.stopPropagation();
                        setSel({ kind: "edge", key });
                      }}
                    />
                    <path
                      d={path.d}
                      stroke={selected ? "var(--accent)" : e.on_error ? "var(--err)" : "#94a3b8"}
                      strokeWidth={selected ? 2.5 : 2}
                      strokeDasharray={e.when ? "6 3" : e.on_error ? "2 4" : undefined}
                      fill="none"
                    />
                    {e.when && (
                      <g
                        transform={`translate(${path.mid.x - 16}, ${path.mid.y - 10})`}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          setSel({ kind: "edge", key });
                        }}
                      >
                        <rect width={32} height={20} rx={10} fill="var(--panel)" stroke="var(--border)" />
                        <text
                          x={16}
                          y={13}
                          textAnchor="middle"
                          fontSize={11}
                          fill={e.when === "true" ? "var(--ok)" : "var(--err)"}
                        >
                          {e.when}
                        </text>
                      </g>
                    )}
                    {e.on_error && (
                      <g
                        transform={`translate(${path.mid.x - 20}, ${path.mid.y - 10})`}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          setSel({ kind: "edge", key });
                        }}
                      >
                        <rect width={40} height={20} rx={10} fill="var(--panel)" stroke="var(--border)" />
                        <text
                          x={20}
                          y={13}
                          textAnchor="middle"
                          fontSize={11}
                          fill="var(--err)"
                        >
                          on_err
                        </text>
                      </g>
                    )}
                  </g>
                );
              })}
            </svg>

            {nodes.map((n) => (
              <NodeCard
                key={n.id}
                node={n}
                workflows={workflows.data ?? []}
                selected={selNode?.id === n.id}
                error={errNodeId === n.id}
                linking={linkingFrom === n.id}
                onSelect={() => setSel({ kind: "node", id: n.id })}
                onStartLink={() => {
                  setLinkingFrom(n.id);
                  setSel({ kind: "node", id: n.id });
                }}
                onMove={(x, y) => updateNode(n.id, { position: { x, y } })}
                onLinkTarget={() => completeLink(n.id)}
                onDelete={() => deleteNode(n.id)}
              />
            ))}

            {linkingFrom && (
              <div
                className="pointer-events-none fixed bottom-4 left-1/2 z-30 -translate-x-1/2 rounded-full border border-accent/40 bg-panel px-4 py-2 text-xs text-accent"
                onClick={(e) => e.stopPropagation()}
              >
                连线模式：点击目标节点（Esc 或再次点击源节点取消）
              </div>
            )}
          </div>
        </div>

        {/* 右侧属性面板 */}
        <div className="w-80 shrink-0 overflow-y-auto border-l border-border bg-panel p-4">
          {selNode ? (
            <NodePanel
              node={selNode}
              nodes={nodes}
              agents={agents.data ?? []}
              skills={skills.data ?? []}
              workflows={workflows.data ?? []}
              selfId={workflowId ?? ""}
              onChange={(patch) => updateNode(selNode.id, patch)}
              onDelete={() => deleteNode(selNode.id)}
            />
          ) : selEdge && selNode === null ? (
            <EdgePanel
              edge={selEdge}
              fromName={nodes.find((n) => n.id === selEdge.from)?.name ?? ""}
              toName={nodes.find((n) => n.id === selEdge.to)?.name ?? ""}
              isCondition={nodes.find((n) => n.id === selEdge.from)?.type === "condition"}
              onWhen={(when) => updateEdgeWhen(edgeKey(selEdge), when)}
              onError={(on) => updateEdgeOnError(edgeKey(selEdge), on)}
              onDelete={() => deleteEdge(edgeKey(selEdge))}
            />
          ) : (
            <div className="space-y-3 text-sm text-dim">
              <p>选择节点或连线查看 / 编辑属性。</p>
              <p className="text-xs">
                节点输出通过 {"{{nodeId.output.字段}}"} 模板传递；工具参数中字符串
                值写 {"{{nodeId.output.字段}}"}，数字直接写。
              </p>
              <p className="text-xs">
                子流程节点调用其他编排（同步等待或异步触发），完成后自动联动。
              </p>
              {mcpServers.data?.length ? (
                <p className="text-xs">
                  已配置 MCP：{mcpServers.data.map((s) => s.name).join("、")}
                </p>
              ) : (
                <p className="text-xs text-err">
                  未配置 MCP Server——agent 无法调用业务工具，请先到「MCP」页添加。
                </p>
              )}
            </div>
          )}
        </div>
      </div>

      {/* 运行弹窗 */}
      {showRun && (
        <div className="fixed inset-0 z-40 animate-fade-in bg-black/40" onClick={() => setShowRun(false)}>
          <div className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-md" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">运行编排：{wfName}</h3>
              <button onClick={() => setShowRun(false)} className="flex h-7 w-7 items-center justify-center rounded-full text-dim transition-colors hover:bg-surface hover:text-text" title="关闭">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <p className="mb-3 text-xs text-dim">
                触发参数将作为 {"{{trigger.xxx}}"} 模板变量注入。
              </p>
              <textarea
                value={payloadText}
                onChange={(e) => setPayloadText(e.target.value)}
                rows={6}
                className="w-full resize-none rounded-md border border-border bg-white px-3 py-2 font-mono text-xs outline-none focus:border-accent"
              />
              <div className="mt-3 flex justify-end gap-2">
                <Button variant="ghost" onClick={() => setShowRun(false)}>
                  取消
                </Button>
                <Button onClick={onRun} disabled={trigger.isPending}>
                  开始运行
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* 联动配置弹窗 */}
      {showLink && (
        <div className="fixed inset-0 z-40 animate-fade-in bg-black/40" onClick={() => setShowLink(false)}>
          <div className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-lg" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">完成后联动：{wfName}</h3>
              <button onClick={() => setShowLink(false)} className="flex h-7 w-7 items-center justify-center rounded-full text-dim transition-colors hover:bg-surface hover:text-text" title="关闭">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <p className="mb-3 text-xs text-dim">
                本编排运行完成后自动触发以下工作流（payload 支持模板变量）。
              </p>
              <div className="space-y-2">
                {onComplete.map((link, i) => (
                  <LinkRow
                    key={i}
                    link={link}
                    workflows={workflows.data ?? []}
                    selfId={workflowId ?? ""}
                    onChange={(next) => {
                      const arr = [...onComplete];
                      arr[i] = next;
                      setOnComplete(arr);
                      setSaved(false);
                    }}
                    onRemove={() => {
                      setOnComplete(onComplete.filter((_, j) => j !== i));
                      setSaved(false);
                    }}
                  />
                ))}
              </div>
              <div className="mt-3 flex justify-between">
                <Button
                  variant="ghost"
                  onClick={() => setOnComplete([...onComplete, { workflow_id: "" }])}
                >
                  + 添加联动
                </Button>
                <Button onClick={() => setShowLink(false)}>完成</Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// ── 联动配置行（目标工作流 + payload 模板） ──
function LinkRow({
  link,
  workflows,
  selfId,
  onChange,
  onRemove,
}: {
  link: OnCompleteLink;
  workflows: { id: string; name?: string }[];
  selfId: string;
  onChange: (next: OnCompleteLink) => void;
  onRemove: () => void;
}) {
  const [text, setText] = useState(
    link.payload ? JSON.stringify(link.payload) : "",
  );
  useEffect(() => {
    setText(link.payload ? JSON.stringify(link.payload) : "");
  }, [link]);

  function onText(t: string) {
    setText(t);
    try {
      const v = t.trim();
      onChange({
        ...link,
        payload: v ? (JSON.parse(v) as Record<string, unknown>) : undefined,
      });
    } catch {
      // 非法 JSON 暂不应用，等待输入合法后生效
    }
  }

  return (
    <div className="space-y-1 rounded-md border border-border p-2">
      <select
        value={link.workflow_id}
        onChange={(e) => onChange({ ...link, workflow_id: e.target.value })}
        className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
      >
        <option value="">（未选择）</option>
        {workflows
          .filter((w) => w.id !== selfId)
          .map((w) => (
            <option key={w.id} value={w.id}>
              {w.name || w.id}
            </option>
          ))}
      </select>
      <div className="flex gap-2">
        <input
          value={text}
          onChange={(e) => onText(e.target.value)}
          placeholder='payload JSON，如 {"note": "{{n1.output.text}}"}'
          className="min-w-0 flex-1 rounded-md border border-border bg-bg px-2 py-1.5 font-mono text-xs outline-none focus:border-accent"
        />
        <Button variant="danger" className="px-2 py-1 text-xs" onClick={onRemove}>
          删
        </Button>
      </div>
    </div>
  );
}

// ── 节点卡片（可拖拽） ──
function NodeCard({
  node,
  workflows,
  selected,
  error,
  linking,
  onSelect,
  onStartLink,
  onMove,
  onLinkTarget,
  onDelete,
}: {
  node: WorkflowNode;
  workflows: { id: string; name?: string }[];
  selected: boolean;
  error: boolean;
  linking: boolean;
  onSelect: () => void;
  onStartLink: () => void;
  onMove: (x: number, y: number) => void;
  onLinkTarget: () => void;
  onDelete: () => void;
}) {
  const pos = nodePos(node);
  const { w, h } = nodeSize(node);
  const drag = useRef<{ dx: number; dy: number } | null>(null);

  function onPointerDown(e: React.PointerEvent) {
    if (e.button !== 0) return;
    drag.current = { dx: e.clientX - pos.x, dy: e.clientY - pos.y };
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    onSelect();
  }
  function onPointerMove(e: React.PointerEvent) {
    if (!drag.current) return;
    onMove(e.clientX - drag.current.dx, e.clientY - drag.current.dy);
  }
  function onPointerUp() {
    drag.current = null;
  }

  return (
    <div
      data-node-id={node.id}
      className={`absolute cursor-grab touch-none select-none rounded-lg border bg-panel p-2 shadow-sm active:cursor-grabbing ${
        NODE_TINT[node.type] ?? "border-border"
      } ${selected ? "ring-2 ring-accent" : ""} ${
        linking ? "ring-2 ring-dashed ring-amber" : ""
      } ${error ? "ring-2 ring-err" : ""}`}
      style={{ left: pos.x, top: pos.y, width: w, height: h }}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onClick={(e) => {
        // 阻止冒泡到画布容器（容器 onClick 会清除选中，导致
        // 点击节点永远无法打开配置面板）
        e.stopPropagation();
        onLinkTarget();
      }}
    >
      <div className="flex items-center gap-1.5">
        <span className="text-sm">{NODE_ICON[node.type]}</span>
        <span className="min-w-0 flex-1 truncate text-xs font-medium">
          {node.name || node.id}
        </span>
        <button
          title="连线到下一个节点"
          className="rounded px-1 text-[11px] text-accent hover:bg-surface"
          onClick={(e) => {
            e.stopPropagation();
            onStartLink();
          }}
        >
          ⚡
        </button>
        <button
          title="删除节点"
          className="rounded px-1 text-[11px] text-dim hover:text-err"
          onClick={(e) => {
            e.stopPropagation();
            onDelete();
          }}
        >
          ✕
        </button>
      </div>
      <div className="mt-1 truncate text-[11px] text-dim">
        {node.type === "agent" && (node.agent_name || "（未选 Agent）")}
        {node.type === "tool" && (node.tool_name || "（未选工具）")}
        {node.type === "condition" && (node.expression || "（缺表达式）")}
        {node.type === "loop" &&
          `${node.items || "（缺 items 表达式）"}${node.mode === "parallel" ? " · 并行" : ""}`}
        {node.type === "join" &&
          (node.source
            ? `聚合 ${node.source}（${node.aggregate ?? "list"}）`
            : "（未选来源循环）")}
        {node.type === "approval" &&
          `${node.title || "（缺审批标题）"}${node.timeout_sec ? ` · ${node.timeout_sec}s 超时拒` : ""}`}
        {node.type === "workflow" &&
          `${workflows.find((w) => w.id === node.workflow_id)?.name || node.workflow_id || "（未选子流程）"}${node.wait === false ? " · 异步" : " · 同步"}`}
      </div>
      {node.type === "agent" && node.skills && node.skills.length > 0 && (
        <div className="mt-1 flex flex-wrap gap-1">
          {node.skills.map((s) => (
            <span key={s} className="rounded bg-surface px-1 text-[10px] text-accent">
              {s}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

// ── 节点属性面板 ──
function NodePanel({
  node,
  nodes,
  agents,
  skills,
  workflows,
  selfId,
  onChange,
  onDelete,
}: {
  node: WorkflowNode;
  nodes: WorkflowNode[];
  agents: { name: string }[];
  skills: { name: string; description?: string }[];
  workflows: { id: string; name?: string }[];
  selfId: string;
  onChange: (patch: Partial<WorkflowNode>) => void;
  onDelete: () => void;
}) {
  const [argsText, setArgsText] = useState("{}");
  const [argsErr, setArgsErr] = useState("");
  const [payloadText, setPayloadText] = useState(
    JSON.stringify(node.payload ?? {}, null, 2),
  );
  const [payloadErr, setPayloadErr] = useState("");
  const prevId = useRef(node.id);
  useEffect(() => {
    if (prevId.current !== node.id) {
      prevId.current = node.id;
      setArgsText(JSON.stringify(node.args ?? {}, null, 2));
      setArgsErr("");
      setPayloadText(JSON.stringify(node.payload ?? {}, null, 2));
      setPayloadErr("");
    }
  }, [node.id, node.args]);

  const typeLabel: Record<string, string> = {
    agent: "Agent 节点", tool: "工具节点", condition: "条件节点",
    loop: "循环节点", join: "汇总节点", approval: "审批节点",
    workflow: "子流程节点",
  };

  const loopNodes = nodes.filter((n) => n.type === "loop");
  const [approversText, setApproversText] = useState(
    (node.approvers ?? []).join(", "),
  );
  const prevApprovers = useRef(node.approvers);
  useEffect(() => {
    if (prevApprovers.current !== node.approvers) {
      prevApprovers.current = node.approvers;
      setApproversText((node.approvers ?? []).join(", "));
    }
  }, [node.approvers]);

  function onApproversChange(text: string) {
    setApproversText(text);
    onChange({
      approvers: text
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean),
    });
  }

  function onArgsChange(text: string) {
    setArgsText(text);
    try {
      onChange({ args: JSON.parse(text) });
      setArgsErr("");
    } catch {
      setArgsErr("JSON 无效，尚未应用");
    }
  }

  function onPayloadChange(text: string) {
    setPayloadText(text);
    try {
      onChange({ payload: JSON.parse(text) });
      setPayloadErr("");
    } catch {
      setPayloadErr("JSON 无效，尚未应用");
    }
  }

  function toggleSkill(name: string) {
    const cur = node.skills ?? [];
    onChange({
      skills: cur.includes(name)
        ? cur.filter((s) => s !== name)
        : [...cur, name],
    });
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-semibold">
          {NODE_ICON[node.type]} {typeLabel[node.type] ?? "节点"}
        </h3>
        <Button
          variant="danger"
          className="px-2 py-1 text-xs"
          onClick={onDelete}
        >
          删除
        </Button>
      </div>

      <label className="block">
        <span className="mb-1 block text-xs text-dim">显示名称</span>
        <input
          value={node.name ?? ""}
          onChange={(e) => onChange({ name: e.target.value })}
          className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
        />
      </label>

      {node.type === "agent" && (
        <>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">
              引用的 Agent（配置页可新建）
            </span>
            <select
              value={node.agent_name ?? ""}
              onChange={(e) => onChange({ agent_name: e.target.value })}
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            >
              <option value="">（未选择）</option>
              {agents.map((a) => (
                <option key={a.name} value={a.name}>
                  {a.name}
                </option>
              ))}
            </select>
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">
              Prompt 模板（可用 {"{{nodeId.output.字段}}"} / {"{{trigger.xxx}}"})
            </span>
            <textarea
              value={node.prompt ?? ""}
              onChange={(e) => onChange({ prompt: e.target.value })}
              rows={4}
              placeholder="如：分析订单 {{trigger.order_id}} 并给出履约建议"
              className="w-full resize-none rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
          </label>
          <div>
            <span className="mb-1 block text-xs text-dim">
              Skill（业务 SOP，注入 system prompt）
            </span>
            {skills.length ? (
              <div className="flex flex-wrap gap-1.5">
                {skills.map((s) => {
                  const on = (node.skills ?? []).includes(s.name);
                  return (
                    <button
                      key={s.name}
                      onClick={() => toggleSkill(s.name)}
                      title={s.description}
                      className={`rounded-full border px-2 py-0.5 text-[11px] ${
                        on
                          ? "border-accent bg-accent/15 text-accent"
                          : "border-border text-dim hover:text-text"
                      }`}
                    >
                      {s.name}
                    </button>
                  );
                })}
              </div>
            ) : (
              <p className="text-xs text-dim">未安装 Skill（配置页可导入）。</p>
            )}
          </div>
          <label className="flex items-center gap-2 text-xs">
            <input
              type="checkbox"
              checked={node.mcp !== false}
              onChange={(e) => onChange({ mcp: e.target.checked })}
            />
            暴露 MCP 业务工具（mcp.&lt;server&gt;.&lt;tool&gt;）
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">最大轮次</span>
            <input
              type="number"
              min={1}
              value={node.max_turns ?? 8}
              onChange={(e) => onChange({ max_turns: Number(e.target.value) || 1 })}
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
          </label>
        </>
      )}

      {node.type === "tool" && (
        <>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">
              工具名（内置或 mcp.&lt;server&gt;.&lt;tool&gt;）
            </span>
            <input
              value={node.tool_name ?? ""}
              onChange={(e) => onChange({ tool_name: e.target.value })}
              placeholder="如：mcp.erp.get_order"
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">参数模板（JSON）</span>
            <textarea
              value={argsText}
              onChange={(e) => onArgsChange(e.target.value)}
              rows={6}
              className="w-full resize-none rounded-md border border-border bg-bg px-2 py-1.5 font-mono text-xs outline-none focus:border-accent"
            />
            {argsErr && <p className="mt-1 text-xs text-err">{argsErr}</p>}
          </label>
        </>
      )}

      {node.type === "condition" && (
        <label className="block">
          <span className="mb-1 block text-xs text-dim">
            条件表达式（{"{{trigger.amount}}"} &gt; 100）
          </span>
          <textarea
            value={node.expression ?? ""}
            onChange={(e) => onChange({ expression: e.target.value })}
            rows={3}
            className="w-full resize-none rounded-md border border-border bg-bg px-2 py-1.5 font-mono text-xs outline-none focus:border-accent"
          />
          <p className="mt-1 text-[11px] text-dim">
            支持比较 / 逻辑（and、or、not）/ 成员（in）；下游连线需选择
            when=true 或 when=false。
          </p>
        </label>
      )}

      {node.type === "loop" && (
        <>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">
              items 列表表达式（{"{{trigger.items}}"} / {"{{nodeId.output.list}}"}）
            </span>
            <textarea
              value={node.items ?? ""}
              onChange={(e) => onChange({ items: e.target.value })}
              rows={2}
              className="w-full resize-none rounded-md border border-border bg-bg px-2 py-1.5 font-mono text-xs outline-none focus:border-accent"
            />
            <p className="mt-1 text-[11px] text-dim">
              逐项展开循环体节点；每轮可用 {"{{loopId.output.item}}"} 取当前项、
              {"{{loopId.output.index}}"} 取序号。
            </p>
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">最大轮数上限</span>
            <input
              type="number"
              min={1}
              value={node.max_iter ?? 100}
              onChange={(e) => onChange({ max_iter: Number(e.target.value) || 1 })}
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">展开模式</span>
            <select
              value={node.mode ?? "serial"}
              onChange={(e) =>
                onChange({ mode: e.target.value as "serial" | "parallel" })}
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            >
              <option value="serial">串行：逐轮展开，上一轮完成才启动下一轮</option>
              <option value="parallel">并行：一次展开全部轮次，各轮独立执行</option>
            </select>
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">循环总超时（秒，0 = 不限）</span>
            <input
              type="number"
              min={0}
              value={node.timeout_sec ?? 0}
              onChange={(e) =>
                onChange({ timeout_sec: Math.max(0, Number(e.target.value) || 0) })}
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
            <p className="mt-1 text-[11px] text-dim">
              超时后中断循环：不再启动新轮，已启动轮次继续跑完，未启动轮次标记跳过。
            </p>
          </label>
        </>
      )}

      {node.type === "join" && (
        <>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">聚合来源循环</span>
          <select
            value={node.source ?? ""}
            onChange={(e) => onChange({ source: e.target.value })}
            className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
          >
            <option value="">（未选择）</option>
            {loopNodes.map((l) => (
              <option key={l.id} value={l.id}>
                {l.name || l.id}
              </option>
            ))}
          </select>
          <p className="mt-1 text-[11px] text-dim">
            按轮序聚合循环体各节点输出；也可用于多并行分支汇合
            （不选来源时聚合全部入边输出）。
          </p>
        </label>
        <label className="block">
          <span className="mb-1 block text-xs text-dim">聚合方式</span>
          <select
            value={node.aggregate ?? "list"}
            onChange={(e) =>
              onChange({
                aggregate: e.target.value as
                  | "list"
                  | "sum"
                  | "avg"
                  | "concat",
              })}
            className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
          >
            <option value="list">list：按轮序收集全部输出</option>
            <option value="sum">sum：对数值输出求和（取 value/text）</option>
            <option value="avg">avg：对数值输出求平均</option>
            <option value="concat">concat：拼接文本输出</option>
          </select>
        </label>
        {node.aggregate === "concat" && (
          <label className="block">
            <span className="mb-1 block text-xs text-dim">拼接分隔符</span>
            <input
              value={node.separator ?? ", "}
              onChange={(e) => onChange({ separator: e.target.value })}
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
          </label>
        )}
        </>
      )}

      {node.type === "approval" && (
        <>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">审批标题（模板）</span>
            <input
              value={node.title ?? ""}
              onChange={(e) => onChange({ title: e.target.value })}
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">审批描述（模板）</span>
            <textarea
              value={node.description ?? ""}
              onChange={(e) => onChange({ description: e.target.value })}
              rows={2}
              className="w-full resize-none rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">
              审批人（逗号分隔；留空 = 租户管理员）
            </span>
            <input
              value={approversText}
              onChange={(e) => onApproversChange(e.target.value)}
              placeholder="u-001, u-002"
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">等待超时（秒，超时自动拒绝）</span>
            <input
              type="number"
              min={1}
              value={node.timeout_sec ?? 3600}
              onChange={(e) =>
                onChange({ timeout_sec: Math.max(1, Number(e.target.value) || 3600) })}
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
            <p className="mt-1 text-[11px] text-dim">
              审批请求在此时间内未获人工处理将自动拒绝（reason=timeout），流程按失败分支继续。
            </p>
          </label>
        </>
      )}

      {node.type === "workflow" && (
        <>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">
              目标工作流（子流程）
            </span>
            <select
              value={node.workflow_id ?? ""}
              onChange={(e) => onChange({ workflow_id: e.target.value })}
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            >
              <option value="">（未选择）</option>
              {workflows
                .filter((w) => w.id !== selfId)
                .map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.name || w.id}
                  </option>
                ))}
            </select>
            <p className="mt-1 text-[11px] text-dim">
              子流程输出聚合为 {"{{nodeId.output.outputs}}"} 供下游使用；
              引用成环在保存校验时拦截。
            </p>
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">触发参数模板（JSON）</span>
            <textarea
              value={payloadText}
              onChange={(e) => onPayloadChange(e.target.value)}
              rows={5}
              placeholder={'{"order_id": "{{trigger.order_id}}"}'}
              className="w-full resize-none rounded-md border border-border bg-bg px-2 py-1.5 font-mono text-xs outline-none focus:border-accent"
            />
            {payloadErr && <p className="mt-1 text-xs text-err">{payloadErr}</p>}
          </label>
          <label className="flex items-center gap-2 text-xs">
            <input
              type="checkbox"
              checked={node.wait !== false}
              onChange={(e) => onChange({ wait: e.target.checked })}
            />
            同步等待子流程完成（取消勾选 = 仅异步触发）
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">等待超时（秒）</span>
            <input
              type="number"
              min={1}
              value={node.timeout_sec ?? 3600}
              onChange={(e) =>
                onChange({ timeout_sec: Math.max(1, Number(e.target.value) || 3600) })}
              className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
            />
          </label>
        </>
      )}

      <label className="block">
        <span className="mb-1 block text-xs text-dim">失败重试次数</span>
        <input
          type="number"
          min={0}
          value={node.retry ?? 0}
          onChange={(e) => onChange({ retry: Number(e.target.value) || 0 })}
          className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
        />
      </label>
    </div>
  );
}

// ── 边属性面板 ──
function EdgePanel({
  edge,
  fromName,
  toName,
  isCondition,
  onWhen,
  onError,
  onDelete,
}: {
  edge: WorkflowEdge;
  fromName: string;
  toName: string;
  isCondition: boolean;
  onWhen: (when: "true" | "false" | undefined) => void;
  onError: (on: boolean) => void;
  onDelete: () => void;
}) {
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-semibold">连线</h3>
        <Button
          variant="danger"
          className="px-2 py-1 text-xs"
          onClick={onDelete}
        >
          删除
        </Button>
      </div>
      <p className="text-sm text-dim">
        {fromName} → {toName}
      </p>
      {isCondition ? (
        <label className="block">
          <span className="mb-1 block text-xs text-dim">分支条件</span>
          <select
            value={edge.when ?? "true"}
            onChange={(e) =>
              onWhen(e.target.value === "true" ? "true" : "false")
            }
            className="w-full rounded-md border border-border bg-bg px-2 py-1.5 text-sm outline-none focus:border-accent"
          >
            <option value="true">true（条件成立）</option>
            <option value="false">false（条件不成立）</option>
          </select>
        </label>
      ) : (
        <>
          <label className="flex items-center gap-2 text-xs">
            <input
              type="checkbox"
              checked={edge.on_error ?? false}
              onChange={(e) => onError(e.target.checked)}
            />
            容错边（源节点失败时走此分支）
          </label>
          <p className="text-[11px] leading-relaxed text-dim">
            勾选后源节点失败将跳过其正常下游，仅执行此修复 / 降级分支；
            源节点成功时该边不生效。
          </p>
        </>
      )}
    </div>
  );
}
