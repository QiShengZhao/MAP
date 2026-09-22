import { defineConfig, type ResolvedConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";
import fs from "node:fs";
import os from "node:os";

// 后端地址（开发用）。可用 VITE_API_TARGET 覆盖。
const API_TARGET = process.env.VITE_API_TARGET ?? "http://localhost:8000";
const TEST_VITE = process.env.MAP_VITE_TEST === "1";
const TEST_CACHE_DIR = process.env.MAP_VITE_TEST_CACHE_DIR ?? path.join(os.tmpdir(), `map-vite-test-${process.pid}`);
const PRODUCTION_MOCK_MODULE = "\0shopfront-production-mock-disabled";
const PRODUCTION_MOCK_MARKERS = [
  "api/mock",
  "Development fixture. Not a real offer.",
  "[DEMO]",
  "demo-1",
];

function assertProductionMockFree(fileName: string, source: string) {
  const marker = PRODUCTION_MOCK_MARKERS.find((candidate) => source.includes(candidate));
  if (marker) throw new Error(`Shopfront production build contains reachable mock marker ${marker} in ${fileName}`);
}

export default defineConfig(({ command }) => {
  let resolvedConfig: ResolvedConfig;
  return {
  // 构建产物托管在后端 /store/ 下（商城前台唯一入口，旧版静态 /shopfront/ 已下线），
  // 必须设置 base 使资源路径正确解析；src/lib/base.ts 由此派生 basename 与 SEO 绝对链接
  base: "/store/",
  ...(TEST_VITE ? { cacheDir: TEST_CACHE_DIR } : {}),
  // Mock catalog artwork is useful for explicit local demo mode, but it must
  // never be published by a production build. Copy every other owned asset.
  plugins: [
    react(),
    {
      name: "shopfront-production-public-assets",
      apply: "build",
      enforce: "pre",
      configResolved(config) {
        resolvedConfig = config;
      },
      resolveId(source) {
        if (source === "./mock") return PRODUCTION_MOCK_MODULE;
        return undefined;
      },
      load(id) {
        if (id === PRODUCTION_MOCK_MODULE) {
          // Keep the import fail-closed if an accidental production branch is
          // reached: there are no fixture exports to turn a failure into data.
          return "export {};";
        }
        return undefined;
      },
      transform(code, id) {
        if (!id.includes("/src/api/client.ts")) return undefined;
        const transformed = code.replace(
          /const fixtures = await import\(["']\.\/mock["']\);/,
          'throw new Error("Development mock fallback is disabled in production builds");',
        );
        return transformed === code ? undefined : { code: transformed, map: null };
      },
      generateBundle(_options, bundle) {
        for (const [fileName, output] of Object.entries(bundle)) {
          if (output.type === "chunk") assertProductionMockFree(fileName, output.code);
          else if (typeof output.source === "string") assertProductionMockFree(fileName, output.source);
        }
      },
      closeBundle() {
        const from = path.resolve(resolvedConfig.root, "public");
        const to = path.resolve(resolvedConfig.root, resolvedConfig.build.outDir);
        fs.cpSync(from, to, { recursive: true, filter: (entry) => !entry.startsWith(path.join(from, "mock")) });
        const files: string[] = [];
        const walk = (dir: string) => {
          for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
            const full = path.join(dir, entry.name);
            if (entry.isDirectory()) walk(full);
            else files.push(full);
          }
        };
        walk(to);
        if (files.some((file) => path.basename(file).toLowerCase().includes("mock"))) {
          throw new Error("Shopfront production build must not publish a mock chunk or asset");
        }
        for (const file of files) assertProductionMockFree(file, fs.readFileSync(file, "utf8"));
      },
    },
  ],
  // A production build is real-API-only, regardless of an accidentally
  // inherited VITE_USE_MOCK=1 from a local shell or CI environment.
  ...(command === "build" ? { define: { "import.meta.env.VITE_USE_MOCK": JSON.stringify("0") } } : {}),
  publicDir: command === "serve" ? "public" : false,
  resolve: {
    // Shared source lives in a second workspace; hooks must use the app React instance.
    dedupe: ["react", "react-dom"],
    alias: {
      "@": path.resolve(__dirname, "src"),
      "@shop/shared": path.resolve(__dirname, "../../packages/shared/src"),
    },
  },
  server: {
    ...(TEST_VITE ? { hmr: false, ws: false } : {}),
    port: 5180,
    headers: {
      "X-Content-Type-Options": "nosniff",
      "X-Frame-Options": "DENY",
      "Referrer-Policy": "no-referrer",
      "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' data: https://fonts.gstatic.com; connect-src 'self' ws:; img-src 'self' data: blob:; frame-ancestors 'none'",
    },
    proxy: {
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
  };
});
