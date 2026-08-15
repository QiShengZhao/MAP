import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 后端地址（开发用）。可用 VITE_API_TARGET 覆盖。
const API_TARGET = process.env.VITE_API_TARGET ?? "http://localhost:8000";

export default defineConfig({
  // 生产部署在 /admin/ 路径（与 ERP 的 /erp/ 一致），深链回退由后端 SPA 路由处理
  base: "/admin/",
  plugins: [react()],
  server: {
    port: 5174,
    proxy: {
      "/v1": { target: API_TARGET, changeOrigin: true, ws: true },
      "/internal": { target: API_TARGET, changeOrigin: true },
      "/healthz": { target: API_TARGET, changeOrigin: true },
    },
  },
  build: {
    // 直接产出到后端静态目录：避免「构建了但忘记拷贝」导致线上仍是旧产物
    outDir: "../../../backend/app/static/admin",
    emptyOutDir: true,
    sourcemap: false,
  },
});
