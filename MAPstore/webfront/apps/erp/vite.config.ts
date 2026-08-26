import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";

// 后端地址（开发用）。可用 VITE_API_TARGET 覆盖。
const API_TARGET = process.env.VITE_API_TARGET ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  resolve: {
    // MAPstore owns these applications; shared UI remains a deliberate source dependency.
    alias: {
      "@map/shared": path.resolve(__dirname, "../../../../webfront/packages/shared/src"),
    },
  },
  // 生产部署在主域 /erp/ 路径下（与 shop 同源打通）；开发时仍走根路径 dev server
  base: process.env.NODE_ENV === "production" ? "/erp/" : "/",
  server: {
    port: 5175,
    proxy: {
      "/v1": { target: API_TARGET, changeOrigin: true, ws: true },
      "/internal": { target: API_TARGET, changeOrigin: true },
      "/healthz": { target: API_TARGET, changeOrigin: true },
    },
  },
  build: {
    // 直接产出到 MAPstore 的 canonical 静态目录。
    outDir: path.resolve(__dirname, "../../../static/erp"),
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks: {
          "react-vendor": ["react", "react-dom", "react-router-dom"],
          "query-vendor": ["@tanstack/react-query"],
        },
      },
    },
  },
});
