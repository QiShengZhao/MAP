import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 后端地址（开发用）。可用 VITE_API_TARGET 覆盖。
const API_TARGET = process.env.VITE_API_TARGET ?? "http://localhost:8000";

export default defineConfig({
  // 生产部署在 /desktop/ 路径（与 admin/erp/store 同模式），必须设置 base
  base: "/desktop/",
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/v1": { target: API_TARGET, changeOrigin: true, ws: true },
      "/internal": { target: API_TARGET, changeOrigin: true },
      "/healthz": { target: API_TARGET, changeOrigin: true },
    },
  },
  build: {
    // 直出后端静态目录：避免「构建了但忘记拷贝」导致线上仍是旧产物
    outDir: "../../../backend/app/static/desktop",
    emptyOutDir: true,
    sourcemap: false,
    target: "es2020",
    cssCodeSplit: true,
    reportCompressedSize: false,
    chunkSizeWarningLimit: 900,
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
