import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";
import os from "node:os";

// 后端地址（开发用）。可用 VITE_API_TARGET 覆盖。
const API_TARGET = process.env.VITE_API_TARGET ?? "http://localhost:8000";
const TEST_VITE = process.env.MAP_VITE_TEST === "1";
const TEST_CACHE_DIR = process.env.MAP_VITE_TEST_CACHE_DIR ?? path.join(os.tmpdir(), `map-vite-test-${process.pid}`);

export default defineConfig({
  ...(TEST_VITE ? { cacheDir: TEST_CACHE_DIR } : {}),
  plugins: [react()],
  resolve: {
    // Shared source lives in a second workspace; hooks must use the app React instance.
    dedupe: ["react", "react-dom"],
    // MAPstore owns these applications; shared UI remains a deliberate source dependency.
    alias: {
      "@map/shared": path.resolve(import.meta.dirname, "../../../../webfront/packages/shared/src"),
    },
  },
  // 生产部署在主域 /erp/ 路径下（与 shop 同源打通）；开发时仍走根路径 dev server
  base: process.env.NODE_ENV === "production" ? "/erp/" : "/",
  server: {
    ...(TEST_VITE ? { hmr: false, ws: false } : {}),
    port: 5175,
    headers: {
      "X-Content-Type-Options": "nosniff",
      "X-Frame-Options": "DENY",
      "Referrer-Policy": "no-referrer",
      "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; connect-src 'self' ws:; img-src 'self' data: blob:; frame-ancestors 'none'",
    },
    proxy: {
      // Draft preview frames reuse Shop's compiled assets without proxying ERP routes.
      "/store/assets/": { target: API_TARGET, changeOrigin: true },
      "/v1": { target: API_TARGET, changeOrigin: true, ws: true },
      "/internal": { target: API_TARGET, changeOrigin: true },
      "/healthz": { target: API_TARGET, changeOrigin: true },
    },
  },
  preview: {
    proxy: {
      "/v1": { target: API_TARGET, changeOrigin: true, ws: true },
      "/internal": { target: API_TARGET, changeOrigin: true },
      "/healthz": { target: API_TARGET, changeOrigin: true },
    },
  },
  build: {
    // 直接产出到 MAPstore 的 canonical 静态目录。
    outDir: path.resolve(import.meta.dirname, "../../../static/erp"),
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
