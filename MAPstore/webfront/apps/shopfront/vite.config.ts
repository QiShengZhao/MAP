import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";

// 后端地址（开发用）。可用 VITE_API_TARGET 覆盖。
const API_TARGET = process.env.VITE_API_TARGET ?? "http://localhost:8000";

export default defineConfig({
  // 构建产物托管在后端 /store/ 下（商城前台唯一入口，旧版静态 /shopfront/ 已下线），
  // 必须设置 base 使资源路径正确解析；src/lib/base.ts 由此派生 basename 与 SEO 绝对链接
  base: "/store/",
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "src"),
      "@map/shared": path.resolve(__dirname, "../../../../webfront/packages/shared/src"),
    },
  },
  server: {
    port: 5180,
    proxy: {
      "/v1": { target: API_TARGET, changeOrigin: true, ws: true },
      "/internal": { target: API_TARGET, changeOrigin: true },
      "/healthz": { target: API_TARGET, changeOrigin: true },
    },
  },
  build: {
    // 直接产出到 MAPstore 的 canonical 静态目录。
    outDir: "../../../static/store",
    emptyOutDir: true,
    sourcemap: false,
    // 现代语法目标，产出更小；取消后需考虑旧浏览器兼容
    target: "es2020",
    cssCodeSplit: true,
    reportCompressedSize: false,
    chunkSizeWarningLimit: 900,
    rollupOptions: {
      output: {
        // 稳定的 vendor 分包，提升浏览器缓存命中率（业务代码变更不使 react 包失效）
        manualChunks: {
          "react-vendor": ["react", "react-dom", "react-router-dom"],
          "query-vendor": ["@tanstack/react-query"],
        },
      },
    },
  },
});
