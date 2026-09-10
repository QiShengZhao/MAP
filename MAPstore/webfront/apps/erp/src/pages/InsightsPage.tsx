import { WorkspaceTabs } from "../components/WorkspaceTabs";
import { StatsPage } from "./StatsPage";
import { ReportsPage } from "./ReportsPage";
export function InsightsPage() { return <WorkspaceTabs tabs={[
  { key: "overview", content: <StatsPage /> },
  { key: "reports", content: <ReportsPage /> },
]} />; }
