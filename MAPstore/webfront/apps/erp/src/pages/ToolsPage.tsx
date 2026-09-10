import { WorkspaceTabs } from "../components/WorkspaceTabs";
import { MerchantApiPage } from "./MerchantApiPage";
import { DataTransferPage } from "./DataTransferPage";
import { DataCatalogPage } from "./DataCatalogPage";
export function ToolsPage() { return <WorkspaceTabs tabs={[
  { key: "integrations", content: <MerchantApiPage /> },
  { key: "transfer", content: <DataTransferPage /> },
  { key: "catalog", content: <DataCatalogPage /> },
]} />; }
