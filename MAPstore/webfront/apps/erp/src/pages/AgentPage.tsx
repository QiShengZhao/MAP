import { useSearchParams } from "react-router-dom";
import { useAuth } from "@map/shared";
import { PageHeader } from "../components/ui";
import { AgentOverviewTab } from "./agent/AgentOverviewTab";
import { AgentTasksTab } from "./agent/AgentTasksTab";
import { AgentSourceTab } from "./agent/AgentSourceTab";
import { AgentQuickActionsTab } from "./agent/AgentQuickActionsTab";
import { AgentMemoryTab } from "./agent/AgentMemoryTab";
import { WorkflowsPage } from "./agent/WorkflowListPage";
import { WorkflowRunsPage } from "./agent/WorkflowRunsPage";
import { RunsPage } from "./agent/platform/RunsPage";
import { WorkflowGovernancePage } from "./agent/platform/WorkflowGovernancePage";
import { McpPage } from "./agent/platform/McpPage";
import { MembersPage } from "./agent/platform/MembersPage";
import { RiskPage } from "./agent/platform/RiskPage";
import { SandboxesPage } from "./agent/platform/SandboxesPage";
import { ConfigPage } from "./agent/platform/ConfigPage";

const TABS = [
  { key: "overview", label: "总览" },
  { key: "tasks", label: "任务中心" },
  { key: "source", label: "供应源" },
  { key: "quick", label: "快捷入口" },
  { key: "memory", label: "记忆" },
  { key: "workflows", label: "编排" },
  { key: "runs", label: "运行记录" },
];

const PLATFORM_TABS = [
  { key: "platform-runs", label: "运行" },
  { key: "workflow-governance", label: "编排治理" },
  { key: "mcp", label: "MCP" },
  { key: "members", label: "成员" },
  { key: "risk", label: "风控" },
  { key: "sandboxes", label: "沙箱" },
  { key: "config", label: "策略 / Agents / 技能" },
];

export function AgentPage() {
  const { isPlatformAdmin } = useAuth();
  const [params, setParams] = useSearchParams();
  const active = params.get("tab") ?? "overview";
  const tabs = isPlatformAdmin ? [...TABS, ...PLATFORM_TABS] : TABS;

  return (
    <div className="space-y-4">
      <PageHeader title="Agent 工作台" desc="统一管理 Agent 运行、审批、供应源、AI 生成与 Workflow；平台账号额外可见平台运维能力" />
      <div className="flex flex-wrap gap-2">
        {tabs.map((t) => (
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
      {isPlatformAdmin && active === "platform-runs" && <RunsPage />}
      {isPlatformAdmin && active === "workflow-governance" && <WorkflowGovernancePage />}
      {isPlatformAdmin && active === "mcp" && <McpPage />}
      {isPlatformAdmin && active === "members" && <MembersPage />}
      {isPlatformAdmin && active === "risk" && <RiskPage />}
      {isPlatformAdmin && active === "sandboxes" && <SandboxesPage />}
      {isPlatformAdmin && active === "config" && <ConfigPage />}
    </div>
  );
}
