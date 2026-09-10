// 生产环境后端 API 域名（分域名部署时设置 VITE_API_BASE，如 https://api.example.com）。
// 开发时留空 → 走 Vite proxy（同源）。
export const API_BASE = import.meta.env.VITE_API_BASE ?? "";

// localStorage key。与 client/console 应用区分，避免同机串号。
export const STORAGE_KEY = "map.erp.session";

/**
 * Phase 4D shell flag. Set VITE_ERP_PHASE4D_WORKSPACE=0 to roll back the
 * information-architecture grouping while leaving all technical routes intact.
 */
export const ERP_PHASE4D_WORKSPACE_ENABLED = import.meta.env.VITE_ERP_PHASE4D_WORKSPACE !== "0";
