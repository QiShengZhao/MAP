import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";

// 后端地址（开发用）。可用 VITE_API_TARGET 覆盖。
const API_TARGET = process.env.VITE_API_TARGET ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  resolve: {
    // Shared source lives in a second workspace; hooks must use the app React instance.
    dedupe: ["react", "react-dom"],
    // MAPstore owns these applications; shared UI remains a deliberate source dependency.
    alias: {
      "@shop/shared": path.resolve(__dirname, "../../../../webfront/packages/shared/src"),
    },
  },
  // 生产部署在主域 /erp/ 路径下（与 shop 同源打通）；开发时仍走根路径 dev server
  base: process.env.NODE_ENV === "production" ? "/erp/" : "/",
  server: {
    port: 5175,
    proxy: {
      // Draft preview frames reuse Shop's compiled assets without proxying ERP routes.
      "/store/assets/": { target: API_TARGET, changeOrigin: true },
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
        manualChunks(id) {
          const normalizedId = id.split("\\").join("/");
          if (normalizedId.includes("/node_modules/@tanstack/react-query/")) {
            return "query-vendor";
          }
          if (/\/node_modules\/(?:react|react-dom|react-router|react-router-dom|scheduler)\//.test(normalizedId)) {
            return "react-vendor";
          }
          return undefined;
        },
      },
    },
  },
});
