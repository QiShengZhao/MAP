import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 后端地址（开发用）。可用 VITE_API_TARGET 覆盖。
const API_TARGET = process.env.VITE_API_TARGET ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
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
    // 直接产出到后端静态目录：避免「构建了但忘记拷贝」导致线上仍是旧产物
    outDir: "../../../backend/app/static/erp",
    emptyOutDir: true,
    sourcemap: false,
  },
});
