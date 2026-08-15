/** ERP 路由能力矩阵：页面、权限、后端 API 资源统一登记。 */
export interface ErpNavItem {
  route: string;
  label: string;
  permission: string;
  apiMethods: string[];
  status: "ready" | "partial";
  icon?: string;
  end?: boolean;
}

export const ERP_NAVIGATION: ErpNavItem[] = [
  { route: "/", label: "Dashboard", permission: "erp.read",
    apiMethods: ["overview"], status: "ready" },
  { route: "/sourcing", label: "Sourcing & Purchase",
    permission: "erp.sourcing", apiMethods: ["listSuppliers", "listPurchase"],
    status: "ready" },
  { route: "/stock", label: "Products & Inventory",
    permission: "erp.inventory", apiMethods: ["listProducts", "listInventory"],
    status: "ready" },
  { route: "/logistics", label: "Logistics & Fulfillment",
    permission: "erp.fulfillment",
    apiMethods: ["listCarriers", "listFulfillment"], status: "ready" },
  { route: "/customers", label: "Customers & Support",
    permission: "erp.customers",
    apiMethods: ["listCustomers", "listTickets"], status: "ready" },
  { route: "/stats", label: "Analytics", permission: "erp.analytics",
    apiMethods: ["overviewStats"], status: "ready" },
  { route: "/agent", label: "Agent", permission: "erp.agent",
    apiMethods: ["listAgentRuns"], status: "partial" },
  { route: "/store", label: "Store & Channels",
    permission: "erp.store",
    apiMethods: ["shopProfile", "websiteSites", "channels"], status: "ready" },
  { route: "/apac-setup", label: "APAC Setup",
    permission: "erp.apac",
    apiMethods: ["apacSetupSchema", "apacSetup"], status: "ready" },
  { route: "/integrations", label: "Merchant API & Webhooks",
    permission: "erp.integrations",
    apiMethods: ["merchantApiKeys", "webhookSubscriptions"],
    status: "ready" },
];
