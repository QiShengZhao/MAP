import { useSearchParams } from "react-router-dom";
import { PageHeader } from "../components/ui";
import { AgentOverviewTab } from "./agent/AgentOverviewTab";
import { AgentTasksTab } from "./agent/AgentTasksTab";
import { AgentSourceTab } from "./agent/AgentSourceTab";
import { AgentQuickActionsTab } from "./agent/AgentQuickActionsTab";
import { AgentMemoryTab } from "./agent/AgentMemoryTab";
import { WorkflowsPage } from "./agent/WorkflowListPage";
import { WorkflowRunsPage } from "./agent/WorkflowRunsPage";

const TABS = [
  { key: "overview", label: "总览" },
  { key: "tasks", label: "任务中心" },
  { key: "source", label: "供应源" },
  { key: "quick", label: "快捷入口" },
  { key: "memory", label: "记忆" },
  { key: "workflows", label: "编排" },
  { key: "runs", label: "运行记录" },
];

export function AgentPage() {
  const [params, setParams] = useSearchParams();
  const active = params.get("tab") ?? "overview";

  return (
    <div className="space-y-4">
      <PageHeader title="Agent 工作台" desc="统一管理 Agent 运行、审批、供应源、AI 生成与 Workflow" />
      <div className="flex flex-wrap gap-2">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setParams(t.key === "overview" ? {} : { tab: t.key })}
            className={`rounded-full px-4 py-2 text-sm transition-colors ${
              active === t.key
                ? "bg-accent text-white"
                : "border border-border text-dim hover:bg-surface hover:text-text"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>
      {active === "overview" && <AgentOverviewTab />}
      {active === "tasks" && <AgentTasksTab />}
      {active === "source" && <AgentSourceTab />}
      {active === "quick" && <AgentQuickActionsTab />}
      {active === "memory" && <AgentMemoryTab />}
      {active === "workflows" && <WorkflowsPage />}
      {active === "runs" && <WorkflowRunsPage />}
    </div>
  );
}
