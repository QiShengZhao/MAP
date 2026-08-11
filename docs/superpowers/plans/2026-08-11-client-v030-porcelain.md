# 客户端 0.3.0「青花瓷工作台」换皮升级 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 客户端（`webfront/apps/client` + `client/desktop`）换皮为 shopfront「青花瓷」设计语言、i18n 升级 20 语言、平板/手机响应式，部署到 `/desktop/` 并发布桌面端 0.3.0（新域名，旧域名引用清理）。

**Architecture:** 复用 shopfront 的 porcelain 设计 token 为 `@map/shared` 共享 preset；client 本地建立 20 语言 i18n（en 兜底）；布局改响应式（三栏 → 平板侧栏抽屉 → 手机单栏双抽屉）；vite base=`/desktop/` 产物直出 `backend/app/static/desktop`；Tauri 壳 frontendDist 切新域名、版本 0.3.0。

**Tech Stack:** React 18 / Vite 5 / Tailwind 3 / TypeScript / TanStack Query / Tauri 2

**Spec:** `docs/superpowers/specs/2026-08-11-client-v030-porcelain-design.md`

---

### Task 1: 新建 porcelain Tailwind preset（@map/shared）并切换 client 构建配置

**Files:**
- Create: `webfront/packages/shared/tailwind-preset-porcelain.cjs`
- Modify: `webfront/apps/client/tailwind.config.js`
- Modify: `webfront/apps/client/src/index.css`
- Modify: `webfront/apps/client/index.html`
- Modify: `webfront/apps/client/vite.config.ts`
- Modify: `webfront/apps/client/src/main.tsx`

- [ ] **Step 1: 创建 porcelain preset**

从 shopfront 的 `tailwind.config.js` 提取 token 集，并保留现有语义别名（`bg/panel/surface/border/text/dim/accent/ok/warn/err/purple/bluegrey`）映射到亮色值，使 client 现有组件类名（`bg-panel`、`text-dim` 等）无需重写即可亮色化：

```js
// webfront/packages/shared/tailwind-preset-porcelain.cjs
/**
 * 青花瓷亮色设计 token —— 与 shopfront（webfront/apps/shopfront）一致。
 * 另含旧暗色 preset 的语义别名映射到亮色值，client 现有类名可直接亮色化。
 * console 仍使用 tailwind-preset.cjs（暗色），互不影响。
 */
module.exports = {
  darkMode: "media",
  theme: {
    extend: {
      colors: {
        // 青花瓷 · 釉白底
        porcelain: {
          DEFAULT: "#FBF9F3",
          50: "#FFFFFF",
          100: "#F4F1E9",
          200: "#EAE4D6",
        },
        // 墨字
        ink: {
          DEFAULT: "#1C2A3A",
          soft: "#34465A",
          dim: "#5B6878",
          faint: "#8A93A0",
        },
        // 青花钴蓝
        cobalt: {
          50: "#EAF0F8",
          100: "#DCE6F2",
          200: "#BCD0E8",
          300: "#8FB0DC",
          400: "#5E83BE",
          500: "#2E5C9E",
          600: "#234B8C",
          700: "#1B3F73",
          800: "#14346B",
          900: "#0E2747",
        },
        line: "#E2E6EC",
        jade: "#3F7D6E",
        err: "#C0392B",
        // ── 旧语义别名 → 亮色映射（兼容 client 现有类名）──
        bg: "#FBF9F3",        // 页面底色 = porcelain
        panel: "#FFFFFF",     // 卡片/面板 = 白
        surface: "#F4F1E9",   // hover/选中 = porcelain-100
        border: "#E2E6EC",    // 边框 = line
        text: "#1C2A3A",      // 正文 = ink
        dim: "#5B6878",       // 次要 = ink-dim
        accent: "#2E5C9E",    // 主色 = cobalt-500
        ok: "#3F7D6E",        // 成功 = jade
        warn: "#E6A23C",
        purple: "#A06CF5",
        bluegrey: "#6B7A99",
      },
      fontFamily: {
        serif: ['"Noto Serif SC"', '"Songti SC"', "Georgia", "serif"],
        sans: ['"Noto Sans SC"', "Inter", "system-ui", "sans-serif"],
      },
      borderRadius: {
        xl: "1rem",
        "2xl": "1.25rem",
        "3xl": "1.75rem",
      },
      boxShadow: {
        soft: "0 8px 30px rgba(20,52,107,0.08)",
        card: "0 4px 18px rgba(20,52,107,0.06)",
        lift: "0 14px 44px rgba(20,52,107,0.14)",
      },
      keyframes: {
        fadeIn: { "0%": { opacity: "0", transform: "translateY(8px)" }, "100%": { opacity: "1", transform: "translateY(0)" } },
        slideUp: { "0%": { opacity: "0", transform: "translateY(16px)" }, "100%": { opacity: "1", transform: "translateY(0)" } },
        blink: { "50%": { opacity: "0" } },
      },
      animation: {
        fadeIn: "fadeIn .5s ease both",
        slideUp: "slideUp .6s ease both",
        blink: "blink 1s infinite",
      },
    },
  },
  plugins: [],
};
```

- [ ] **Step 2: client tailwind 配置切换到 porcelain preset**

```js
// webfront/apps/client/tailwind.config.js
import preset from "@map/shared/tailwind-preset-porcelain";

/** @type {import('tailwindcss').Config} */
export default {
  presets: [preset],
  content: [
    "./index.html",
    "./src/**/*.{ts,tsx}",
    "../../packages/shared/src/**/*.{ts,tsx}",
  ],
};
```

- [ ] **Step 3: index.css 亮色滚动条 + 流式光标**

```css
/* webfront/apps/client/src/index.css */
@tailwind base;
@tailwind components;
@tailwind utilities;

html,
body,
#root {
  height: 100%;
}

/* 细滚动条，贴合釉白亮色面板 */
::-webkit-scrollbar {
  width: 8px;
  height: 8px;
}
::-webkit-scrollbar-thumb {
  background: #d8d5c9;
  border-radius: 8px;
}
::-webkit-scrollbar-thumb:hover {
  background: #c4c0b2;
}
::-webkit-scrollbar-track {
  background: transparent;
}

@layer utilities {
  .typing-cursor::after {
    content: "▍";
    animation: blink 1s infinite;
  }
  .animate-stagger > * {
    opacity: 0;
    animation: fadeIn 0.5s ease both;
  }
  .animate-stagger > *:nth-child(1) { animation-delay: 40ms; }
  .animate-stagger > *:nth-child(2) { animation-delay: 90ms; }
  .animate-stagger > *:nth-child(3) { animation-delay: 140ms; }
  .animate-stagger > *:nth-child(4) { animation-delay: 190ms; }
  .animate-stagger > *:nth-child(5) { animation-delay: 240ms; }
  .animate-stagger > *:nth-child(6) { animation-delay: 290ms; }
  .animate-stagger > *:nth-child(7) { animation-delay: 340ms; }
  .animate-stagger > *:nth-child(8) { animation-delay: 390ms; }
}
```

- [ ] **Step 4: index.html 移除暗色 class、亮色底色**

```html
<!-- webfront/apps/client/index.html -->
<!DOCTYPE html>
<html lang="zh-CN">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <meta name="theme-color" content="#FBF9F3" />
    <title>MAP · 智能体工作台</title>
  </head>
  <body class="bg-porcelain text-ink font-sans antialiased">
    <div id="root"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
```

- [ ] **Step 5: vite 配置 base=/desktop/ + 产物直出后端静态目录（参照 store）**

```ts
// webfront/apps/client/vite.config.ts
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
```

- [ ] **Step 6: main.tsx 使用 BASE_URL 作为 basename（与 console/erp 一致）**

```tsx
// webfront/apps/client/src/main.tsx
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter } from "react-router-dom";
import { AuthProvider } from "@map/shared";
import { API_BASE, STORAGE_KEY } from "./config";
import { I18nProvider } from "./i18n";
import { App } from "./App";
import "./index.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false, staleTime: 10_000 },
  },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <AuthProvider storageKey={STORAGE_KEY} baseUrl={API_BASE}>
        <I18nProvider>
          <BrowserRouter basename={import.meta.env.BASE_URL}>
            <App />
          </BrowserRouter>
        </I18nProvider>
      </AuthProvider>
    </QueryClientProvider>
  </StrictMode>,
);
```

注意：`I18nProvider` 本地实现见 Task 2；此步骤会因模块不存在而 typecheck 失败，属预期（Task 2 补齐）。

- [ ] **Step 7: 验证构建配置**

Run: `cd webfront/apps/client && npm run build`
Expected: 构建成功（`I18nProvider` 缺失会报错属预期，先跑 `npm run typecheck` 确认其余无错；构建验证放到 Task 8）

- [ ] **Step 8: Commit**

```bash
git add webfront/packages/shared/tailwind-preset-porcelain.cjs \
  webfront/apps/client/tailwind.config.js webfront/apps/client/src/index.css \
  webfront/apps/client/index.html webfront/apps/client/vite.config.ts \
  webfront/apps/client/src/main.tsx
git commit -m "feat(client): 青花瓷亮色 token preset + /desktop/ 构建部署配置"
```

---

### Task 2: client 本地 20 语言 i18n（en 兜底 + zh-CN 全量 + RTL）

**Files:**
- Create: `webfront/apps/client/src/i18n/index.tsx`
- Create: `webfront/apps/client/src/i18n/en.ts`
- Create: `webfront/apps/client/src/i18n/zh-CN.ts`

- [ ] **Step 1: 创建 en.ts 兜底全量词典**

```ts
// webfront/apps/client/src/i18n/en.ts
// EN 兜底字典（其余 18 语种回退到此）。键名沿用点号体系。
const en: Record<string, string> = {
  "nav.chat": "Chat",
  "nav.usage": "Usage",
  "nav.memory": "Memory",
  "nav.skills": "Skills",

  "common.logout": "Log out",
  "common.language": "Language",
  "common.loading": "Loading…",
  "common.delete": "Delete",
  "common.cancel": "Cancel",
  "common.send": "Send",
  "common.new": "New",

  "workspace.title": "Workspace",
  "workspace.new": "New",
  "workspace.promptName": "New workspace name",
  "workspace.defaultName": "Default workspace",
  "workspace.notSelected": "Select a workspace first",

  "client.title": "Workspace",

  "chat.title": "Agent chat",
  "chat.subtitle": "Agent workspace",
  "chat.ready": "System ready",
  "chat.sessions": "Sessions",
  "chat.newSession": "New session",
  "chat.untitled": "Untitled session",
  "chat.noSessions": "No sessions yet. Click + to create one.",
  "chat.emptyTitle": "What do you want to accomplish today?",
  "chat.emptyHint": "Describe a goal; the agent will plan steps, call tools and report live.",
  "chat.placeholder": "Assign the agent a task…",
  "chat.ctrlEnter": "Ctrl + Enter to send",
  "chat.stop": "Stop",
  "chat.sendFailed": "Failed to send",
  "chat.toolArgs": "Arguments:",
  "chat.toolResult": "Result:",
  "chat.handoffTo": "→ Handed off to {to}",
  "chat.artifactCreated": "Artifact created: {name}",
  "chat.budgetExceeded": "⚠️ Budget exceeded, run halted",
  "chat.memoryEmpty": "No data yet",

  "side.budget": "Usage & budget",
  "side.used": "Used",
  "side.limit": "Limit",
  "side.noData": "No data",
  "side.artifacts": "Artifacts",
  "side.approvals": "Pending approvals",
  "side.approvalsHint": "Approvals are handled by an admin in the console",

  "budget.warning": "Budget almost exhausted",
  "budget.critical": "Budget critically low",
  "budget.emergency": "Budget exhausted — runs will be halted",
  "budget.remaining": "Remaining ${n}",

  "usage.title": "Usage & budget",
  "usage.used": "Used",
  "usage.limit": "Budget limit",
  "usage.unlimited": "Unlimited",
  "usage.forecast": "Forecast",
  "usage.plan": "Current plan",
  "usage.byType": "Breakdown by type",
  "usage.type": "Type",
  "usage.promptTokens": "Input tokens",
  "usage.completionTokens": "Output tokens",
  "usage.cost": "Cost",
  "usage.empty": "No usage data yet.",

  "memory.title": "Long-term memory",
  "memory.subtitle": "These memories are retrieved and injected into context at run time.",
  "memory.placeholder": "Record a fact you want the agent to remember long-term…",
  "memory.add": "Add memory",
  "memory.emptyTitle": "No memories yet",
  "memory.emptyHint": "Add one and the agent will use it in later tasks.",

  "skills.title": "Skills",
  "skills.subtitle": "Browse installed skills and the skill catalog. Install/import is handled by an admin in the console.",
  "skills.installed": "Installed",
  "skills.none": "No skills installed yet.",
  "skills.catalog": "Skill catalog",
  "skills.catalogEmpty": "Catalog is empty",

  "login.brand": "Multi-Agent Platform",
  "login.title1": "Let agents work,",
  "login.title2": "staying clear and in control",
  "login.copy": "Manage conversations, runs, usage and artifacts — observe every execution in one workspace.",
  "login.featTrace": "Real-time run tracing (SSE stream)",
  "login.featIsolation": "Tenant-level security isolation",
  "login.featBudget": "Budget & artifact visibility",
  "login.welcome": "Welcome back",
  "login.getStarted": "Get started",
  "login.loginTitle": "Sign in to workspace",
  "login.registerTitle": "Create a new tenant",
  "login.email": "Email",
  "login.password": "Password",
  "login.tenantName": "Tenant name",
  "login.emailPlaceholder": "name@company.com",
  "login.pwdPlaceholder": "Enter password",
  "login.tenantPlaceholder": "My team",
  "login.submitLogin": "Sign in",
  "login.submitRegister": "Create & sign in",
  "login.busy": "Processing…",
  "login.or": "or",
  "login.switchRegister": "Create a new tenant",
  "login.switchLogin": "Already have an account? Sign in",
  "login.fail": "Operation failed, please retry",
};

export default en;
```

- [ ] **Step 2: 创建 zh-CN.ts 全量翻译**

```ts
// webfront/apps/client/src/i18n/zh-CN.ts
// 简体中文全量词典（en.ts 之外的 18 语种回退英文）。
const zh: Record<string, string> = {
  "nav.chat": "对话",
  "nav.usage": "用量",
  "nav.memory": "记忆",
  "nav.skills": "技能",

  "common.logout": "退出",
  "common.language": "语言",
  "common.loading": "加载中…",
  "common.delete": "删除",
  "common.cancel": "取消",
  "common.send": "发送",
  "common.new": "新建",

  "workspace.title": "工作区",
  "workspace.new": "新建",
  "workspace.promptName": "新建工作区名称",
  "workspace.defaultName": "默认工作区",
  "workspace.notSelected": "请先选择工作区",

  "client.title": "工作台",

  "chat.title": "智能体对话",
  "chat.subtitle": "Agent workspace",
  "chat.ready": "系统就绪",
  "chat.sessions": "会话记录",
  "chat.newSession": "新建会话",
  "chat.untitled": "未命名会话",
  "chat.noSessions": "还没有会话，点右上角 + 新建。",
  "chat.emptyTitle": "今天想完成什么？",
  "chat.emptyHint": "描述目标，智能体会规划步骤、调用工具并实时汇报。",
  "chat.placeholder": "给智能体安排一个任务…",
  "chat.ctrlEnter": "Ctrl + Enter 发送",
  "chat.stop": "终止",
  "chat.sendFailed": "发送失败",
  "chat.toolArgs": "参数：",
  "chat.toolResult": "结果：",
  "chat.handoffTo": "→ 移交至 {to}",
  "chat.artifactCreated": "已产出产物：{name}",
  "chat.budgetExceeded": "⚠️ 预算超限，运行被熔断",
  "chat.memoryEmpty": "暂无数据",

  "side.budget": "用量与预算",
  "side.used": "已用",
  "side.limit": "上限",
  "side.noData": "暂无数据",
  "side.artifacts": "产物",
  "side.approvals": "待审批",
  "side.approvalsHint": "审批由管理员在后台处理",

  "budget.warning": "预算即将用尽",
  "budget.critical": "预算严重不足",
  "budget.emergency": "预算已耗尽，运行将被熔断",
  "budget.remaining": "剩余 ${n}",

  "usage.title": "用量与预算",
  "usage.used": "已消耗",
  "usage.limit": "预算上限",
  "usage.unlimited": "无限制",
  "usage.forecast": "预算预测",
  "usage.plan": "当前套餐",
  "usage.byType": "按类型统计",
  "usage.type": "类型",
  "usage.promptTokens": "输入 tokens",
  "usage.completionTokens": "输出 tokens",
  "usage.cost": "成本",
  "usage.empty": "暂无用量数据。",

  "memory.title": "长期记忆",
  "memory.subtitle": "这些记忆会在智能体运行时被检索并注入上下文。",
  "memory.placeholder": "记录一条希望智能体长期记住的事实…",
  "memory.add": "添加记忆",
  "memory.emptyTitle": "还没有记忆",
  "memory.emptyHint": "添加一条，智能体会在后续任务中利用它。",

  "skills.title": "技能",
  "skills.subtitle": "浏览已安装的技能与技能目录。安装 / 导入由管理员在后台完成。",
  "skills.installed": "已安装",
  "skills.none": "尚未安装任何技能。",
  "skills.catalog": "技能目录",
  "skills.catalogEmpty": "目录为空",

  "login.brand": "Multi-Agent Platform",
  "login.title1": "让智能体工作",
  "login.title2": "保持清晰可控",
  "login.copy": "统一管理对话、运行、用量与产物，在一个工作台里观察每次执行的全过程。",
  "login.featTrace": "· 实时运行追踪（SSE 流式）",
  "login.featIsolation": "· 租户级安全隔离",
  "login.featBudget": "· 预算与产物可视",
  "login.welcome": "欢迎回来",
  "login.getStarted": "开始使用",
  "login.loginTitle": "登录工作台",
  "login.registerTitle": "创建新租户",
  "login.email": "邮箱",
  "login.password": "密码",
  "login.tenantName": "租户名称",
  "login.emailPlaceholder": "name@company.com",
  "login.pwdPlaceholder": "输入密码",
  "login.tenantPlaceholder": "我的团队",
  "login.submitLogin": "登录",
  "login.submitRegister": "创建并登录",
  "login.busy": "处理中…",
  "login.or": "或",
  "login.switchRegister": "创建新租户",
  "login.switchLogin": "已有账号？去登录",
  "login.fail": "操作失败，请重试",
};

export default zh;
```

- [ ] **Step 3: 创建 i18n provider（20 语言清单 + en 回退 + RTL）**

```tsx
// webfront/apps/client/src/i18n/index.tsx
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import en from "./en";
import zhCN from "./zh-CN";

/* 与 shopfront 完全一致的 20 种语言清单。其余 18 种语种无独立翻译字典时回退英文。 */
export const LANGS = [
  { code: "en", name: "English" },
  { code: "zh-CN", name: "简体中文" },
  { code: "zh-TW", name: "繁體中文" },
  { code: "ja", name: "日本語" },
  { code: "ko", name: "한국어" },
  { code: "de", name: "Deutsch" },
  { code: "fr", name: "Français" },
  { code: "es", name: "Español" },
  { code: "pt", name: "Português" },
  { code: "it", name: "Italiano" },
  { code: "nl", name: "Nederlands" },
  { code: "ru", name: "Русский" },
  { code: "pl", name: "Polski" },
  { code: "sv", name: "Svenska" },
  { code: "tr", name: "Türkçe" },
  { code: "ar", name: "العربية" },
  { code: "th", name: "ไทย" },
  { code: "vi", name: "Tiếng Việt" },
  { code: "id", name: "Bahasa Indonesia" },
  { code: "hi", name: "हिन्दी" },
] as const;

export type Lang = (typeof LANGS)[number]["code"];

const DICTS: Record<string, Record<string, string>> = {
  en,
  "zh-CN": zhCN,
};

const RTL = new Set(["ar"]);
const KEY = "map.client.locale";

function detect(): Lang {
  const saved = window.localStorage.getItem(KEY) as Lang | null;
  if (saved && LANGS.some((l) => l.code === saved)) return saved;
  const nav = navigator.language.toLowerCase();
  if (nav.startsWith("zh")) return nav.startsWith("zh-tw") || nav.startsWith("zh-hk") ? "zh-TW" : "zh-CN";
  for (const l of LANGS) {
    if (l.code !== "en" && nav.startsWith(l.code)) return l.code;
  }
  return "en";
}

interface I18nValue {
  lang: Lang;
  setLang: (l: Lang) => void;
  langs: typeof LANGS;
  t: (key: string, vars?: Record<string, string | number>) => string;
}

const Ctx = createContext<I18nValue | null>(null);

function lookup(lang: Lang, key: string): string {
  const dict = DICTS[lang];
  if (dict && dict[key] !== undefined) return dict[key];
  if (lang !== "en" && en[key] !== undefined) return en[key];
  return key;
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<Lang>(() => detect());

  useEffect(() => {
    try {
      document.documentElement.lang = lang;
      document.documentElement.dir = RTL.has(lang) ? "rtl" : "ltr";
    } catch { /* ignore */ }
  }, [lang]);

  const setLang = (l: Lang) => {
    setLangState(l);
    try { window.localStorage.setItem(KEY, l); } catch { /* ignore */ }
  };

  const t = useCallback(
    (key: string, vars?: Record<string, string | number>) => {
      let s = lookup(lang, key);
      if (vars) for (const [k, v] of Object.entries(vars)) s = s.replace(`{${k}}`, String(v));
      return s;
    },
    [lang],
  );

  const value = useMemo<I18nValue>(() => ({ lang, setLang, langs: LANGS, t }), [lang, t]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useI18n() {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useI18n must be used within I18nProvider");
  return ctx;
}
```

- [ ] **Step 4: 验证类型**

Run: `cd webfront/apps/client && npm run typecheck`
Expected: 通过（若报 App.tsx 等仍引旧 `useI18n` 属后续 Task，此 Task 结束时允许暂留——Task 3 全部迁移）

- [ ] **Step 5: Commit**

```bash
git add webfront/apps/client/src/i18n/
git commit -m "feat(client): 本地 20 语言 i18n（en 兜底 + zh-CN 全量 + RTL）"
```

---

### Task 3: Layout / Header / BudgetBanner 换皮 + 语言下拉 + 移动端汉堡

**Files:**
- Modify: `webfront/apps/client/src/components/Layout.tsx`
- Modify: `webfront/apps/client/src/components/BudgetBanner.tsx`
- Create: `webfront/apps/client/src/components/Drawer.tsx`

- [ ] **Step 1: 创建通用 Drawer 组件（响应式抽屉）**

```tsx
// webfront/apps/client/src/components/Drawer.tsx
import { useEffect, type ReactNode } from "react";

interface Props {
  open: boolean;
  onClose: () => void;
  side?: "left" | "right";
  title?: string;
  children: ReactNode;
}

/** 轻量抽屉：遮罩 + transform 滑入，Esc/遮罩关闭，触控目标充足。 */
export function Drawer({ open, onClose, side = "left", title, children }: Props) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  return (
    <div className={`fixed inset-0 z-40 lg:hidden ${open ? "" : "pointer-events-none"}`} aria-hidden={!open}>
      <div
        onClick={onClose}
        className={`absolute inset-0 bg-ink/30 transition-opacity duration-300 ${open ? "opacity-100" : "opacity-0"}`}
      />
      <div
        role="dialog"
        aria-label={title}
        className={`absolute top-0 bottom-0 ${side === "left" ? "left-0" : "right-0"} w-[300px] max-w-[85vw] bg-porcelain shadow-lift transition-transform duration-300 ${
          open ? "translate-x-0" : side === "left" ? "-translate-x-full" : "translate-x-full"
        }`}
      >
        {children}
      </div>
    </div>
  );
}
```

- [ ] **Step 2: 重写 Layout.tsx（亮色 + 20 语言下拉 + 移动端汉堡）**

```tsx
// webfront/apps/client/src/components/Layout.tsx
import { useState } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@map/shared";
import { useI18n, LANGS } from "../i18n";
import { WorkspaceProvider, useWorkspace } from "./WorkspaceContext";
import { BudgetBanner } from "./BudgetBanner";

const NAV = [
  { to: "/", key: "nav.chat", end: true },
  { to: "/usage", key: "nav.usage" },
  { to: "/memory", key: "nav.memory" },
  { to: "/skills", key: "nav.skills" },
];

function WorkspacePicker() {
  const { user } = useAuth();
  const { t } = useI18n();
  const qc = useQueryClient();
  const { workspaces, workspaceId, setWorkspaceId } = useWorkspace();

  async function create() {
    const name = window.prompt(t("workspace.promptName"), t("workspace.defaultName"));
    if (!name?.trim()) return;
    const { workspace_id } = await user.createWorkspace(name.trim());
    await qc.invalidateQueries({ queryKey: ["workspaces"] });
    setWorkspaceId(workspace_id);
  }

  return (
    <div className="flex min-w-0 items-center gap-2 text-xs text-ink-dim">
      <span className="hidden sm:inline">{t("workspace.title")}</span>
      {workspaces.length > 0 && (
        <select
          value={workspaceId ?? ""}
          onChange={(e) => setWorkspaceId(e.target.value)}
          className="max-w-[140px] rounded-md border border-line bg-white px-2 py-1 text-sm text-ink outline-none focus:border-cobalt-500"
        >
          {workspaces.map((w) => (
            <option key={w.id} value={w.id}>
              {w.name}
            </option>
          ))}
        </select>
      )}
      <button
        onClick={create}
        title={t("workspace.new")}
        className="flex h-8 w-8 items-center justify-center rounded-md border border-line bg-white text-ink-dim hover:bg-porcelain-100 hover:text-ink"
      >
        +
      </button>
    </div>
  );
}

function LangPicker() {
  const { lang, setLang } = useI18n();
  return (
    <select
      value={lang}
      onChange={(e) => setLang(e.target.value as (typeof LANGS)[number]["code"])}
      aria-label="Language"
      className="max-w-[130px] rounded-md border border-line bg-white px-1.5 py-1 text-xs text-ink outline-none focus:border-cobalt-500"
    >
      {LANGS.map((l) => (
        <option key={l.code} value={l.code}>
          {l.name}
        </option>
      ))}
    </select>
  );
}

function Header({ onMenu }: { onMenu: () => void }) {
  const { session, logout } = useAuth();
  const { t } = useI18n();
  return (
    <header className="flex items-center gap-3 border-b border-line bg-white px-3 py-2.5 sm:px-4">
      <button
        onClick={onMenu}
        aria-label="Menu"
        className="flex h-9 w-9 items-center justify-center rounded-md border border-line text-ink-dim hover:bg-porcelain-100 lg:hidden"
      >
        ☰
      </button>
      <div className="flex min-w-0 items-center gap-2">
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-cobalt-600 text-sm font-bold text-white">
          M
        </span>
        <b className="font-serif text-[15px]">MAP</b>
        <small className="hidden text-ink-faint md:inline">{t("client.title")}</small>
      </div>
      <nav className="hidden gap-1 lg:flex">
        {NAV.map((n) => (
          <NavLink
            key={n.to}
            to={n.to}
            end={n.end}
            className={({ isActive }) =>
              `rounded-md px-3 py-1.5 text-sm ${
                isActive ? "bg-cobalt-50 text-cobalt-700" : "text-ink-dim hover:bg-porcelain-100 hover:text-ink"
              }`
            }
          >
            {t(n.key)}
          </NavLink>
        ))}
      </nav>
      <div className="flex-1" />
      <WorkspacePicker />
      <LangPicker />
      <div className="hidden items-center gap-2 text-sm sm:flex">
        <span className="h-6 w-6 rounded-full bg-gradient-to-br from-cobalt-500 to-cobalt-800" />
        <span className="hidden max-w-[140px] truncate text-ink-dim xl:inline">{session?.userEmail}</span>
        <button
          onClick={logout}
          title={t("common.logout")}
          className="flex h-8 w-8 items-center justify-center rounded-md border border-line text-ink-dim hover:bg-porcelain-100 hover:text-ink"
        >
          ↗
        </button>
      </div>
    </header>
  );
}

export function Layout() {
  const [menuOpen, setMenuOpen] = useState(false);
  return (
    <WorkspaceProvider>
      <div className="flex h-full flex-col">
        <Header onMenu={() => setMenuOpen(true)} />
        <BudgetBanner />
        <main className="min-h-0 flex-1 overflow-hidden">
          <Outlet context={{ menuOpen, setMenuOpen }} />
        </main>
      </div>
    </WorkspaceProvider>
  );
}
```

- [ ] **Step 3: BudgetBanner 亮色化**

```tsx
// webfront/apps/client/src/components/BudgetBanner.tsx
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@map/shared";
import { useI18n } from "../i18n";

/** 预算状态横幅：warning/critical/emergency 时提示。 */
export function BudgetBanner() {
  const { user } = useAuth();
  const { t } = useI18n();
  const { data } = useQuery({
    queryKey: ["budget"],
    queryFn: () => user.budget(),
    refetchInterval: 30_000,
  });

  const limit = data?.limit_usd ?? 0;
  const used = data?.used_usd ?? 0;
  const ratio = limit > 0 ? used / limit : 0;
  const state = ratio >= 1 ? "emergency" : ratio >= 0.9 ? "critical" : ratio >= 0.75 ? "warning" : "ok";
  if (state === "ok") return null;

  const cls = state === "warning" ? "bg-warn/15 text-warn" : "bg-err/15 text-err";
  const label =
    state === "warning" ? t("budget.warning") : state === "critical" ? t("budget.critical") : t("budget.emergency");

  return (
    <div className={`px-4 py-2 text-center text-sm ${cls}`}>
      ⚠️ {label}
      {data?.remaining_usd != null && (
        <span className="ml-2 opacity-80">{t("budget.remaining", { n: data.remaining_usd.toFixed(2) })}</span>
      )}
    </div>
  );
}
```

- [ ] **Step 4: 验证**

Run: `cd webfront/apps/client && npm run typecheck`
Expected: 通过（注意 useOutletContext 使用 `Outlet context` + ChatPage 消费，见 Task 4）

- [ ] **Step 5: Commit**

```bash
git add webfront/apps/client/src/components/
git commit -m "feat(client): Layout/Header/BudgetBanner 青花瓷换皮 + 20 语言下拉 + 移动端菜单入口"
```

---

### Task 4: 对话页响应式重构（ChatPage/SessionList/MessageList/Composer/SidePanel）

**Files:**
- Modify: `webfront/apps/client/src/pages/ChatPage.tsx`
- Modify: `webfront/apps/client/src/chat/SessionList.tsx`
- Modify: `webfront/apps/client/src/chat/MessageList.tsx`
- Modify: `webfront/apps/client/src/chat/Composer.tsx`
- Modify: `webfront/apps/client/src/chat/SidePanel.tsx`
- Modify: `webfront/apps/client/src/chat/useRunStream.ts`

- [ ] **Step 1: ChatPage — 三栏 → 移动端双抽屉**

```tsx
// webfront/apps/client/src/pages/ChatPage.tsx
import { useCallback, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { ApiClientError, useAuth, type Session } from "@map/shared";
import { useWorkspace } from "../components/WorkspaceContext";
import { Drawer } from "../components/Drawer";
import { useI18n } from "../i18n";
import { useRunStream, type ChatItem } from "../chat/useRunStream";
import { SessionList } from "../chat/SessionList";
import { MessageList } from "../chat/MessageList";
import { Composer } from "../chat/Composer";
import { SidePanel } from "../chat/SidePanel";

export function ChatPage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const qc = useQueryClient();
  const { workspaceId } = useWorkspace();
  const { menuOpen, setMenuOpen } = useOutletContext<{ menuOpen: boolean; setMenuOpen: (v: boolean) => void }>();
  const [panelOpen, setPanelOpen] = useState(false);
  const { items, setItems, runId, status, pushUser, start, reset } = useRunStream();
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const newSession = useCallback(() => {
    reset();
    setSessionId(null);
    setErr("");
  }, [reset]);

  const pickSession = useCallback(
    async (s: Session) => {
      reset();
      setSessionId(s.id);
      setMenuOpen(false);
      try {
        const msgs = await user.listMessages(s.id);
        const textOf = (c: unknown) =>
          typeof c === "string" ? c : ((c as { text?: string })?.text ?? "");
        setItems(
          msgs
            .filter((m) => m.role === "user" || m.role === "assistant")
            .map<ChatItem>((m) =>
              m.role === "user"
                ? { key: m.id, kind: "user", text: textOf(m.content) }
                : { key: m.id, kind: "assistant", text: textOf(m.content), streaming: false },
            ),
        );
      } catch {
        /* 历史加载失败不阻塞新对话 */
      }
    },
    [reset, setItems, user, setMenuOpen],
  );

  async function send(text: string) {
    if (!workspaceId) {
      setErr(t("workspace.notSelected"));
      return;
    }
    setErr("");
    setBusy(true);
    pushUser(text);
    try {
      const res = await user.sendMessage({
        workspace_id: workspaceId,
        session_id: sessionId ?? undefined,
        content: text,
      });
      setSessionId(res.session_id);
      start(res.run_id);
      qc.invalidateQueries({ queryKey: ["sessions", workspaceId] });
    } catch (e) {
      setErr(e instanceof ApiClientError ? e.message : t("chat.sendFailed"));
    } finally {
      setBusy(false);
    }
  }

  async function cancel() {
    if (runId) {
      try {
        await user.cancelRun(runId);
      } catch {
        /* 忽略取消失败 */
      }
    }
  }

  return (
    <div className="flex h-full">
      {/* 桌面/平板：常驻会话列表 */}
      <div className="hidden lg:block">
        <SessionList
          workspaceId={workspaceId}
          activeId={sessionId}
          onPick={pickSession}
          onNew={newSession}
        />
      </div>
      {/* 手机：会话列表抽屉 */}
      <Drawer open={menuOpen} onClose={() => setMenuOpen(false)} side="left" title={t("chat.sessions")}>
        <SessionList
          workspaceId={workspaceId}
          activeId={sessionId}
          onPick={pickSession}
          onNew={newSession}
        />
      </Drawer>

      <div className="flex min-w-0 flex-1 flex-col bg-porcelain">
        <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-3 sm:px-4">
          <div className="min-w-0">
            <span className="text-[10px] uppercase tracking-widest text-ink-faint">{t("chat.subtitle")}</span>
            <h2 className="font-serif text-base font-semibold">{t("chat.title")}</h2>
          </div>
          <div className="flex items-center gap-2">
            <span className="flex items-center gap-1.5 text-xs text-jade">
              <span className="h-1.5 w-1.5 rounded-full bg-jade" />
              <span className="hidden sm:inline">{t("chat.ready")}</span>
            </span>
            <button
              onClick={() => setPanelOpen(true)}
              aria-label="Panel"
              className="flex h-9 w-9 items-center justify-center rounded-md border border-line text-ink-dim hover:bg-porcelain-100 lg:hidden"
            >
              ▤
            </button>
          </div>
        </div>
        <MessageList items={items} />
        {err && <p className="px-4 text-sm text-err">{err}</p>}
        <Composer status={status} onSend={send} onCancel={cancel} busy={busy} />
      </div>

      {/* 桌面：侧栏常驻 */}
      <div className="hidden lg:block">
        <SidePanel runId={runId} />
      </div>
      {/* 平板/手机：侧栏抽屉 */}
      <Drawer open={panelOpen} onClose={() => setPanelOpen(false)} side="right" title={t("side.budget")}>
        <SidePanel runId={runId} />
      </Drawer>
    </div>
  );
}
```

- [ ] **Step 2: SessionList 亮色 + 响应式宽度**

```tsx
// webfront/apps/client/src/chat/SessionList.tsx
import { useQuery } from "@tanstack/react-query";
import { useAuth, type Session } from "@map/shared";
import { useI18n } from "../i18n";

interface Props {
  workspaceId: string | null;
  activeId: string | null;
  onPick: (s: Session) => void;
  onNew: () => void;
}

export function SessionList({ workspaceId, activeId, onPick, onNew }: Props) {
  const { user } = useAuth();
  const { t } = useI18n();
  const { data } = useQuery({
    queryKey: ["sessions", workspaceId],
    queryFn: () => user.listSessions(workspaceId!),
    enabled: !!workspaceId,
  });

  return (
    <div className="flex h-full w-[230px] shrink-0 flex-col border-r border-line bg-white">
      <div className="flex items-center justify-between px-3 py-3">
        <div className="min-w-0">
          <span className="text-[10px] uppercase tracking-widest text-ink-faint">{t("workspace.title")}</span>
          <h3 className="truncate text-sm font-medium">{t("chat.sessions")}</h3>
        </div>
        <button
          onClick={onNew}
          title={t("chat.newSession")}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-cobalt-600 text-white hover:bg-cobalt-700"
        >
          +
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {data?.length ? (
          <ul className="animate-stagger">
            {data.map((s) => (
              <li key={s.id}>
                <button
                  onClick={() => onPick(s)}
                  className={`block w-full truncate border-l-2 px-3 py-2 text-left text-sm ${
                    activeId === s.id
                      ? "border-cobalt-500 bg-cobalt-50 font-medium text-cobalt-700"
                      : "border-transparent text-ink-dim hover:bg-porcelain-100 hover:text-ink"
                  }`}
                >
                  {s.title || t("chat.untitled")}
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="px-3 py-4 text-xs text-ink-dim">{t("chat.noSessions")}</p>
        )}
      </div>
    </div>
  );
}
```

- [ ] **Step 3: MessageList 亮色气泡 + 文案 i18n**

```tsx
// webfront/apps/client/src/chat/MessageList.tsx
import { useEffect, useRef, useState } from "react";
import { EmptyState } from "@map/shared";
import { useI18n } from "../i18n";
import type { ChatItem } from "./useRunStream";

function ToolCard({ item }: { item: Extract<ChatItem, { kind: "tool" }> }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <div
      className={`max-w-[88%] self-start overflow-hidden rounded-xl border text-xs shadow-card ${
        item.failed ? "border-err/50" : "border-line"
      }`}
    >
      <button
        onClick={() => setOpen((v) => !v)}
        className={`w-full bg-porcelain-100 px-3 py-1.5 text-left ${item.failed ? "text-err" : "text-cobalt-700"}`}
      >
        {item.failed ? "⛔" : "🔧"} {item.name} {open ? "▾" : "▸"}
      </button>
      {open && (
        <div className="space-y-2 bg-white px-3 py-2 text-ink-dim">
          <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words">
            {t("chat.toolArgs")}{JSON.stringify(item.args ?? {}, null, 2)}
          </pre>
          {item.result !== undefined && (
            <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-words border-t border-line pt-2">
              {t("chat.toolResult")}{typeof item.result === "string" ? item.result : JSON.stringify(item.result, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

export function MessageList({ items }: { items: ChatItem[] }) {
  const { t } = useI18n();
  const endRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [items]);

  if (!items.length) {
    return (
      <div className="flex h-full items-center justify-center px-4">
        <EmptyState title={t("chat.emptyTitle")} hint={t("chat.emptyHint")} />
      </div>
    );
  }

  return (
    <div className="flex flex-1 flex-col gap-3 overflow-y-auto p-4">
      {items.map((it) => {
        if (it.kind === "user")
          return (
            <div key={it.key} className="max-w-[88%] self-end whitespace-pre-wrap break-words rounded-xl rounded-br-sm bg-cobalt-600 px-3.5 py-2.5 text-white shadow-card sm:max-w-[78%]">
              {it.text}
            </div>
          );
        if (it.kind === "assistant")
          return (
            <div
              key={it.key}
              className={`max-w-[88%] self-start whitespace-pre-wrap break-words rounded-xl rounded-bl-sm border border-line bg-white px-3.5 py-2.5 shadow-card sm:max-w-[78%] ${
                it.streaming ? "typing-cursor" : ""
              }`}
            >
              {it.text}
            </div>
          );
        if (it.kind === "tool") return <ToolCard key={it.key} item={it} />;
        return (
          <div key={it.key} className="self-center text-xs text-ink-faint">
            {it.text}
          </div>
        );
      })}
      <div ref={endRef} />
    </div>
  );
}
```

- [ ] **Step 4: Composer 亮色 + i18n + 触控目标**

```tsx
// webfront/apps/client/src/chat/Composer.tsx
import { useState } from "react";
import { Button, type RunStatus } from "@map/shared";
import { useI18n } from "../i18n";

interface Props {
  status: RunStatus | null;
  onSend: (text: string) => void;
  onCancel: () => void;
  busy: boolean;
}

export function Composer({ status, onSend, onCancel, busy }: Props) {
  const { t } = useI18n();
  const [text, setText] = useState("");
  const active = status === "running" || status === "queued" || status === "awaiting_approval";

  function send() {
    const v = text.trim();
    if (!v || busy) return;
    onSend(v);
    setText("");
  }

  return (
    <div className="border-t border-line bg-white p-3">
      <div className="rounded-xl border border-line bg-porcelain p-2 shadow-card">
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send();
          }}
          placeholder={t("chat.placeholder")}
          className="h-16 w-full resize-none bg-transparent px-2 py-1 outline-none"
        />
        <div className="flex items-center justify-between gap-2 px-1">
          <div className="flex min-w-0 items-center gap-2 text-xs text-ink-faint">
            <span className="hidden sm:inline">{t("chat.ctrlEnter")}</span>
            {status && (
              <span className="truncate rounded-full border border-line px-2 py-0.5 text-[11px] capitalize text-ink-dim">
                {status.replace(/_/g, " ")}
              </span>
            )}
          </div>
          <div className="flex shrink-0 gap-2">
            {active && (
              <Button variant="danger" onClick={onCancel} className="min-h-11">
                {t("chat.stop")}
              </Button>
            )}
            <Button onClick={send} disabled={busy || !text.trim()} className="min-h-11">
              {t("common.send")} ↑
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
```

- [ ] **Step 5: SidePanel 亮色 + i18n**

```tsx
// webfront/apps/client/src/chat/SidePanel.tsx
import { useQuery } from "@tanstack/react-query";
import { useAuth, type Artifact } from "@map/shared";
import { useI18n } from "../i18n";

function Section({ title, dot, children }: { title: string; dot: string; children: React.ReactNode }) {
  return (
    <section className="border-b border-line px-3 py-3">
      <h3 className="mb-2 flex items-center gap-1.5 text-xs uppercase tracking-wide text-ink-dim">
        <span className={`h-1.5 w-1.5 rounded-full ${dot}`} />
        {title}
      </h3>
      {children}
    </section>
  );
}

export function SidePanel({ runId }: { runId: string | null }) {
  const { user } = useAuth();
  const { t } = useI18n();

  const budget = useQuery({ queryKey: ["budget"], queryFn: () => user.budget(), refetchInterval: 15_000 });
  const artifacts = useQuery({
    queryKey: ["artifacts", runId],
    queryFn: () => user.listArtifacts(runId ? { run_id: runId } : undefined),
    refetchInterval: runId ? 8_000 : false,
  });
  const approvals = useQuery({
    queryKey: ["approvals"],
    queryFn: () => user.listApprovals(),
    refetchInterval: 10_000,
  });

  async function download(a: Artifact) {
    const { url } = await user.artifactDownload(a.id);
    window.open(url, "_blank");
  }

  return (
    <aside className="h-full w-[300px] shrink-0 overflow-y-auto border-l border-line bg-white">
      <Section title={t("side.budget")} dot="bg-cobalt-500">
        {budget.data ? (
          <div className="space-y-1 text-sm">
            <div className="flex justify-between">
              <span className="text-ink-dim">{t("side.used")}</span>
              <span>${(budget.data.used_usd ?? 0).toFixed(3)}</span>
            </div>
            {budget.data.limit_usd != null && (
              <div className="flex justify-between">
                <span className="text-ink-dim">{t("side.limit")}</span>
                <span>${budget.data.limit_usd.toFixed(2)}</span>
              </div>
            )}
            {budget.data.limit_usd != null && (
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-porcelain-100">
                <div
                  className="h-full bg-cobalt-500"
                  style={{
                    width: `${Math.min(100, ((budget.data.used_usd ?? 0) / (budget.data.limit_usd || 1)) * 100)}%`,
                  }}
                />
              </div>
            )}
          </div>
        ) : (
          <p className="text-xs text-ink-dim">{t("side.noData")}</p>
        )}
      </Section>

      <Section title={t("side.artifacts")} dot="bg-purple">
        {artifacts.data?.length ? (
          <ul className="space-y-1">
            {artifacts.data.map((a) => (
              <li key={a.id}>
                <button
                  onClick={() => download(a)}
                  className="w-full truncate rounded-md px-2 py-1 text-left text-sm text-cobalt-700 hover:bg-porcelain-100"
                >
                  ↓ {a.name}
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-ink-dim">{t("side.noData")}</p>
        )}
      </Section>

      <Section title={t("side.approvals")} dot="bg-warn">
        {approvals.data?.length ? (
          <ul className="space-y-2">
            {approvals.data.map((a) => (
              <li key={a.id} className="rounded-md border border-line p-2 text-xs">
                <div className="text-warn">{a.tool}</div>
                <div className="mt-1 text-ink-dim">{t("side.approvalsHint")}</div>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-ink-dim">{t("side.noData")}</p>
        )}
      </Section>
    </aside>
  );
}
```

- [ ] **Step 6: useRunStream 事件文案 i18n**

```tsx
// webfront/apps/client/src/chat/useRunStream.ts
import { useCallback, useEffect, useRef, useState } from "react";
import { subscribeRun, useAuth, type RunEvent, type RunStatus } from "@map/shared";
import { useI18n } from "../i18n";

export type ChatItem =
  | { key: string; kind: "user"; text: string }
  | { key: string; kind: "assistant"; text: string; streaming: boolean }
  | {
      key: string;
      kind: "tool";
      id: string;
      name: string;
      args: unknown;
      result?: unknown;
      failed?: boolean;
    }
  | { key: string; kind: "event"; text: string };

export interface PendingApproval {
  approval_id: string;
  tool: string;
  args: Record<string, unknown>;
}

let seqCounter = 0;
const nextKey = () => `it-${Date.now()}-${seqCounter++}`;

const STATUS_EVENT: Record<string, RunStatus> = {
  "run.started": "running",
  "run.paused": "paused",
  "run.resumed": "running",
  "run.completed": "completed",
  "run.failed": "failed",
  "run.cancelled": "cancelled",
};

/** 管理单个 run 的 SSE 订阅，把事件流规约成聊天条目。 */
export function useRunStream() {
  const { api } = useAuth();
  const { t } = useI18n();
  const [items, setItems] = useState<ChatItem[]>([]);
  const [runId, setRunId] = useState<string | null>(null);
  const [status, setStatus] = useState<RunStatus | null>(null);
  const [approval, setApproval] = useState<PendingApproval | null>(null);
  const closeRef = useRef<(() => void) | null>(null);

  const reset = useCallback(() => {
    closeRef.current?.();
    closeRef.current = null;
    setItems([]);
    setRunId(null);
    setStatus(null);
    setApproval(null);
  }, []);

  const pushUser = useCallback((text: string) => {
    setItems((prev) => [...prev, { key: nextKey(), kind: "user", text }]);
  }, []);

  const applyEvent = useCallback(
    (e: RunEvent) => {
      const data = (e.data ?? {}) as Record<string, unknown>;
      setItems((prev) => {
        const next = [...prev];
        switch (e.type) {
          case "model.delta": {
            const text = String(data.text ?? data.delta ?? "");
            const last = next[next.length - 1];
            if (last && last.kind === "assistant" && last.streaming) {
              next[next.length - 1] = { ...last, text: last.text + text };
            } else {
              next.push({ key: nextKey(), kind: "assistant", text, streaming: true });
            }
            break;
          }
          case "tool.call":
            next.push({
              key: nextKey(),
              kind: "tool",
              id: String(data.id ?? data.tool_call_id ?? nextKey()),
              name: String(data.name ?? data.tool ?? "tool"),
              args: data.args ?? data.arguments,
            });
            break;
          case "tool.result":
          case "tool.blocked": {
            const id = String(data.id ?? data.tool_call_id ?? "");
            const idx = next.findLastIndex((it) => it.kind === "tool" && it.id === id);
            if (idx >= 0 && next[idx].kind === "tool") {
              next[idx] = {
                ...(next[idx] as Extract<ChatItem, { kind: "tool" }>),
                result: data.result ?? data.error ?? data,
                failed: e.type === "tool.blocked" || Boolean(data.error),
              };
            }
            break;
          }
          case "agent.handoff":
            next.push({ key: nextKey(), kind: "event", text: t("chat.handoffTo", { to: String(data.to ?? "agent") }) });
            break;
          case "artifact.created":
            next.push({ key: nextKey(), kind: "event", text: t("chat.artifactCreated", { name: String(data.name ?? "artifact") }) });
            break;
          case "run.budget_exceeded":
            next.push({ key: nextKey(), kind: "event", text: t("chat.budgetExceeded") });
            break;
          default:
            break;
        }
        if (e.type in STATUS_EVENT && STATUS_EVENT[e.type] !== "running") {
          const last = next[next.length - 1];
          if (last && last.kind === "assistant" && last.streaming) {
            next[next.length - 1] = { ...last, streaming: false };
          }
        }
        return next;
      });

      if (e.type === "approval.required") {
        setApproval({
          approval_id: String(data.approval_id ?? data.id ?? ""),
          tool: String(data.tool ?? data.name ?? ""),
          args: (data.args ?? {}) as Record<string, unknown>,
        });
        setStatus("awaiting_approval");
      }
      if (e.type in STATUS_EVENT) setStatus(STATUS_EVENT[e.type]);
      if (e.type === "run.resumed") setApproval(null);
    },
    [t],
  );

  const start = useCallback(
    (id: string) => {
      closeRef.current?.();
      setRunId(id);
      setStatus("queued");
      closeRef.current = subscribeRun(api, id, {
        onEvent: applyEvent,
        onClose: () => {
          setItems((prev) => {
            const last = prev[prev.length - 1];
            if (last && last.kind === "assistant" && last.streaming) {
              const next = [...prev];
              next[next.length - 1] = { ...last, streaming: false };
              return next;
            }
            return prev;
          });
        },
      });
    },
    [api, applyEvent],
  );

  useEffect(() => () => closeRef.current?.(), []);

  return { items, setItems, runId, status, approval, setApproval, pushUser, start, reset };
}
```

- [ ] **Step 7: 验证**

Run: `cd webfront/apps/client && npm run typecheck`
Expected: 通过

- [ ] **Step 8: Commit**

```bash
git add webfront/apps/client/src/
git commit -m "feat(client): 对话页青花瓷换皮 + 响应式双抽屉 + 文案 i18n"
```

---

### Task 5: 其余页面换皮（Login/Memory/Skills/Usage + CountUp）

**Files:**
- Modify: `webfront/apps/client/src/pages/LoginPage.tsx`
- Modify: `webfront/apps/client/src/pages/MemoryPage.tsx`
- Modify: `webfront/apps/client/src/pages/SkillsPage.tsx`
- Modify: `webfront/apps/client/src/pages/UsagePage.tsx`
- Create: `webfront/apps/client/src/components/CountUp.tsx`

- [ ] **Step 1: 创建 CountUp 组件（复用 shopfront 实现，轻量无别名）**

```tsx
// webfront/apps/client/src/components/CountUp.tsx
import { useEffect, useRef, useState } from "react";

/** 尊重 prefers-reduced-motion：直接显示终值。 */
function usePrefersReducedMotion() {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => setReduced(mq.matches);
    update();
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);
  return reduced;
}

/** 数字滚动：进入视口后从 from 缓动到 to。 */
export function CountUp({
  to,
  from = 0,
  duration = 1400,
  decimals = 0,
  prefix = "",
  suffix = "",
  className,
}: {
  to: number;
  from?: number;
  duration?: number;
  decimals?: number;
  prefix?: string;
  suffix?: string;
  className?: string;
}) {
  const ref = useRef<HTMLSpanElement>(null);
  const reduced = usePrefersReducedMotion();
  const [inView, setInView] = useState(false);
  const [val, setVal] = useState(from);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const io = new IntersectionObserver(
      (es) => es.forEach((e) => { if (e.isIntersecting) { setInView(true); io.disconnect(); } }),
      { threshold: 0.4 },
    );
    io.observe(el);
    return () => io.disconnect();
  }, []);

  useEffect(() => {
    if (reduced) { setVal(to); return; }
    if (!inView) return;
    let raf = 0;
    const start = performance.now();
    const tick = (now: number) => {
      const p = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      setVal(from + (to - from) * eased);
      if (p < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [inView, to, from, duration, reduced]);

  const text = decimals > 0 ? val.toFixed(decimals) : Math.round(val).toLocaleString();
  return (
    <span ref={ref} className={className}>
      {prefix}{text}{suffix}
    </span>
  );
}
```

- [ ] **Step 2: LoginPage 青花瓷（左右分栏，品牌区钴蓝渐变）**

```tsx
// webfront/apps/client/src/pages/LoginPage.tsx
import { useState } from "react";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { useI18n } from "../i18n";

export function LoginPage() {
  const { login, register } = useAuth();
  const { t } = useI18n();
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [pwd, setPwd] = useState("");
  const [tenantName, setTenantName] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit() {
    setErr("");
    setBusy(true);
    try {
      if (mode === "login") await login(email.trim(), pwd);
      else await register(email.trim(), pwd, tenantName.trim() || t("login.tenantPlaceholder"));
    } catch (e) {
      setErr(e instanceof ApiClientError ? e.message : t("login.fail"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid min-h-full lg:grid-cols-2">
      {/* 左侧品牌介绍 */}
      <section className="hidden flex-col justify-center gap-6 bg-gradient-to-br from-cobalt-700 to-cobalt-900 p-16 text-white lg:flex">
        <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-white/15 text-2xl font-bold backdrop-blur">
          M
        </div>
        <p className="text-xs uppercase tracking-widest text-cobalt-100">{t("login.brand")}</p>
        <h1 className="font-serif text-4xl font-semibold leading-tight">
          {t("login.title1")}
          <br />
          {t("login.title2")}
        </h1>
        <p className="max-w-md text-cobalt-50/90">{t("login.copy")}</p>
        <div className="flex flex-col gap-2 text-sm text-cobalt-50/80">
          <span>{t("login.featTrace")}</span>
          <span>{t("login.featIsolation")}</span>
          <span>{t("login.featBudget")}</span>
        </div>
      </section>

      {/* 右侧表单 */}
      <section className="flex items-center justify-center bg-porcelain p-8">
        <div className="w-full max-w-sm">
          <div className="mb-6 flex items-center gap-2 lg:hidden">
            <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-cobalt-600 text-lg font-bold text-white">M</span>
            <b className="font-serif text-lg">MAP</b>
          </div>
          <p className="text-xs uppercase tracking-widest text-ink-faint">
            {mode === "login" ? t("login.welcome") : t("login.getStarted")}
          </p>
          <h2 className="mb-6 mt-1 font-serif text-2xl font-semibold">
            {mode === "login" ? t("login.loginTitle") : t("login.registerTitle")}
          </h2>

          <label className="mb-3 block">
            <span className="mb-1 block text-xs text-ink-dim">{t("login.email")}</span>
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder={t("login.emailPlaceholder")}
              autoComplete="username"
              className="w-full rounded-md border border-line bg-white px-3 py-2 outline-none focus:border-cobalt-500"
            />
          </label>
          <label className="mb-3 block">
            <span className="mb-1 block text-xs text-ink-dim">{t("login.password")}</span>
            <input
              type="password"
              value={pwd}
              onChange={(e) => setPwd(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submit()}
              placeholder={t("login.pwdPlaceholder")}
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              className="w-full rounded-md border border-line bg-white px-3 py-2 outline-none focus:border-cobalt-500"
            />
          </label>
          {mode === "register" && (
            <label className="mb-3 block">
              <span className="mb-1 block text-xs text-ink-dim">{t("login.tenantName")}</span>
              <input
                value={tenantName}
                onChange={(e) => setTenantName(e.target.value)}
                placeholder={t("login.tenantPlaceholder")}
                className="w-full rounded-md border border-line bg-white px-3 py-2 outline-none focus:border-cobalt-500"
              />
            </label>
          )}

          {err && <p className="mb-3 text-sm text-err">{err}</p>}

          <Button onClick={submit} disabled={busy} className="w-full justify-center py-2.5">
            {busy ? t("login.busy") : mode === "login" ? t("login.submitLogin") : t("login.submitRegister")}
          </Button>

          <div className="my-5 flex items-center gap-3 text-xs text-ink-faint">
            <span className="h-px flex-1 bg-line" />{t("login.or")}<span className="h-px flex-1 bg-line" />
          </div>
          <Button
            variant="ghost"
            onClick={() => {
              setErr("");
              setMode(mode === "login" ? "register" : "login");
            }}
            className="w-full justify-center py-2.5"
          >
            {mode === "login" ? t("login.switchRegister") : t("login.switchLogin")}
          </Button>
        </div>
      </section>
    </div>
  );
}
```

- [ ] **Step 3: MemoryPage 换皮 + i18n**

```tsx
// webfront/apps/client/src/pages/MemoryPage.tsx
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Card, EmptyState, Spinner, useAuth } from "@map/shared";
import { useI18n } from "../i18n";

export function MemoryPage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const qc = useQueryClient();
  const [draft, setDraft] = useState("");

  const { data, isLoading } = useQuery({ queryKey: ["memories"], queryFn: () => user.listMemories() });

  const create = useMutation({
    mutationFn: (content: string) => user.createMemory({ content }),
    onSuccess: () => {
      setDraft("");
      qc.invalidateQueries({ queryKey: ["memories"] });
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => user.deleteMemory(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["memories"] }),
  });

  return (
    <div className="mx-auto max-w-3xl overflow-y-auto p-4 sm:p-6">
      <h2 className="mb-1 font-serif text-lg font-semibold">{t("memory.title")}</h2>
      <p className="mb-4 text-sm text-ink-dim">{t("memory.subtitle")}</p>

      <Card className="mb-6">
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={t("memory.placeholder")}
          className="h-20 w-full resize-none rounded-md border border-line bg-porcelain px-3 py-2 outline-none focus:border-cobalt-500"
        />
        <div className="mt-2 flex justify-end">
          <Button onClick={() => draft.trim() && create.mutate(draft.trim())} disabled={create.isPending || !draft.trim()}>
            {t("memory.add")}
          </Button>
        </div>
      </Card>

      {isLoading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : data?.length ? (
        <ul className="animate-stagger space-y-2">
          {data.map((m) => (
            <li key={m.id} className="flex items-start gap-3 rounded-lg border border-line bg-white p-3 shadow-card">
              <p className="flex-1 whitespace-pre-wrap break-words text-sm">{m.content}</p>
              <button onClick={() => remove.mutate(m.id)} className="text-ink-faint hover:text-err" title={t("common.delete")}>
                ✕
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState title={t("memory.emptyTitle")} hint={t("memory.emptyHint")} />
      )}
    </div>
  );
}
```

- [ ] **Step 4: SkillsPage 换皮 + i18n**

```tsx
// webfront/apps/client/src/pages/SkillsPage.tsx
import { useQuery } from "@tanstack/react-query";
import { Card, EmptyState, Spinner, useAuth } from "@map/shared";
import { useI18n } from "../i18n";

export function SkillsPage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const installed = useQuery({ queryKey: ["skills"], queryFn: () => user.listSkills() });
  const catalog = useQuery({ queryKey: ["skills-catalog"], queryFn: () => user.skillCatalog() });

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-4 sm:p-6">
      <h2 className="mb-1 font-serif text-lg font-semibold">{t("skills.title")}</h2>
      <p className="mb-4 text-sm text-ink-dim">{t("skills.subtitle")}</p>

      <h3 className="mb-2 text-xs uppercase tracking-wide text-ink-faint">{t("skills.installed")}</h3>
      {installed.isLoading ? (
        <Spinner />
      ) : installed.data?.length ? (
        <div className="mb-6 grid gap-3 sm:grid-cols-2">
          {installed.data.map((s) => (
            <Card key={s.id}>
              <div className="flex items-center justify-between">
                <b className="text-sm">{s.name}</b>
                <span className="rounded-full border border-jade px-2 py-0.5 text-[11px] text-jade">{t("skills.installed")}</span>
              </div>
              {s.description && <p className="mt-1 text-xs text-ink-dim">{s.description}</p>}
            </Card>
          ))}
        </div>
      ) : (
        <p className="mb-6 text-sm text-ink-dim">{t("skills.none")}</p>
      )}

      <h3 className="mb-2 text-xs uppercase tracking-wide text-ink-faint">{t("skills.catalog")}</h3>
      {catalog.isLoading ? (
        <Spinner />
      ) : catalog.data?.length ? (
        <div className="grid gap-3 sm:grid-cols-2">
          {catalog.data.map((s) => (
            <Card key={s.id}>
              <div className="flex items-center justify-between">
                <b className="text-sm">{s.name}</b>
                {s.installed && (
                  <span className="rounded-full border border-jade px-2 py-0.5 text-[11px] text-jade">{t("skills.installed")}</span>
                )}
              </div>
              {s.description && <p className="mt-1 text-xs text-ink-dim">{s.description}</p>}
            </Card>
          ))}
        </div>
      ) : (
        <EmptyState title={t("skills.catalogEmpty")} />
      )}
    </div>
  );
}
```

- [ ] **Step 5: UsagePage 换皮 + i18n + CountUp**

```tsx
// webfront/apps/client/src/pages/UsagePage.tsx
import { useQuery } from "@tanstack/react-query";
import { Card, Spinner, useAuth } from "@map/shared";
import { useI18n } from "../i18n";
import { CountUp } from "../components/CountUp";

export function UsagePage() {
  const { user } = useAuth();
  const { t } = useI18n();
  const summary = useQuery({ queryKey: ["usage-summary"], queryFn: () => user.usageSummary() });
  const budget = useQuery({ queryKey: ["budget"], queryFn: () => user.budget() });
  const forecast = useQuery({ queryKey: ["budget-forecast"], queryFn: () => user.budgetForecast() });
  const billing = useQuery({ queryKey: ["billing"], queryFn: () => user.billing() });

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-4 sm:p-6">
      <h2 className="mb-4 font-serif text-lg font-semibold">{t("usage.title")}</h2>

      <div className="grid gap-4 sm:grid-cols-3">
        <Card>
          <p className="text-xs text-ink-dim">{t("usage.used")}</p>
          <p className="mt-1 text-2xl font-semibold text-cobalt-700">
            <CountUp to={budget.data?.used_usd ?? 0} decimals={3} prefix="$" />
          </p>
        </Card>
        <Card>
          <p className="text-xs text-ink-dim">{t("usage.limit")}</p>
          <p className="mt-1 text-2xl font-semibold">
            {budget.data?.limit_usd != null ? (
              <CountUp to={budget.data.limit_usd} decimals={2} prefix="$" />
            ) : (
              t("usage.unlimited")
            )}
          </p>
        </Card>
        <Card>
          <p className="text-xs text-ink-dim">{t("usage.forecast")}</p>
          <p className="mt-1 text-2xl font-semibold capitalize">{forecast.data?.forecast?.level ?? "—"}</p>
        </Card>
      </div>

      {billing.data && (
        <Card className="mt-4">
          <p className="text-xs text-ink-dim">{t("usage.plan")}</p>
          <p className="mt-1 text-lg font-medium">
            {billing.data.plan} · <span className="text-ink-dim">{billing.data.status}</span>
          </p>
        </Card>
      )}

      <h3 className="mb-2 mt-6 text-xs uppercase tracking-wide text-ink-faint">{t("usage.byType")}</h3>
      {summary.isLoading ? (
        <Spinner />
      ) : summary.data && Object.keys(summary.data).length ? (
        <div className="overflow-hidden rounded-lg border border-line shadow-card">
          <table className="w-full text-sm">
            <thead className="bg-porcelain-100 text-ink-dim">
              <tr>
                <th className="px-3 py-2 text-left font-normal">{t("usage.type")}</th>
                <th className="px-3 py-2 text-right font-normal">{t("usage.promptTokens")}</th>
                <th className="px-3 py-2 text-right font-normal">{t("usage.completionTokens")}</th>
                <th className="px-3 py-2 text-right font-normal">{t("usage.cost")}</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(summary.data).map(([kind, u]) => (
                <tr key={kind} className="border-t border-line">
                  <td className="px-3 py-2">{kind}</td>
                  <td className="px-3 py-2 text-right">{u.tokens?.prompt ?? 0}</td>
                  <td className="px-3 py-2 text-right">{u.tokens?.completion ?? 0}</td>
                  <td className="px-3 py-2 text-right">${(u.cost_usd ?? 0).toFixed(4)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-sm text-ink-dim">{t("usage.empty")}</p>
      )}
    </div>
  );
}
```

- [ ] **Step 6: 验证**

Run: `cd webfront/apps/client && npm run typecheck`
Expected: 通过

- [ ] **Step 7: Commit**

```bash
git add webfront/apps/client/src/
git commit -m "feat(client): Login/Memory/Skills/Usage 青花瓷换皮 + CountUp 数字滚动"
```

---

### Task 6: 桌面端 0.3.0（frontendDist 新域名 + 版本号）与桌面发版工作流

**Files:**
- Modify: `client/desktop/src-tauri/tauri.conf.json`
- Modify: `client/desktop/package.json`
- Modify: `client/desktop/src-tauri/Cargo.toml`
- Modify: `.github/workflows/desktop.yml`

- [ ] **Step 1: tauri.conf.json — frontendDist 切新域名 + 版本 0.3.0**

```json
{
  "$schema": "https://schema.tauri.app/config/2",
  "productName": "MAP Desktop",
  "version": "0.3.0",
  "identifier": "com.map.desktop",
  "build": {
    "frontendDist": "https://www.metaflowing.com/desktop/",
    "devUrl": "http://localhost:8000/desktop/"
  },
  "app": {
    "windows": [
      {
        "label": "main",
        "title": "MAP 工作台",
        "width": 1280,
        "height": 800,
        "minWidth": 960,
        "minHeight": 600,
        "userAgent": "MAP-Desktop/0.1"
      }
    ],
    "security": {
      "csp": null
    }
  },
  "bundle": {
    "active": true,
    "targets": "all",
    "icon": [
      "icons/32x32.png",
      "icons/128x128.png",
      "icons/128x128@2x.png",
      "icons/icon.icns",
      "icons/icon.ico"
    ]
  }
}
```

- [ ] **Step 2: package.json 版本 0.3.0**

```json
{
  "name": "map-desktop",
  "version": "0.3.0",
  "private": true,
  "description": "MAP 桌面端（Tauri 壳，加载服务端桌面端页面）",
  "scripts": {
    "tauri": "tauri",
    "dev": "tauri dev",
    "build": "tauri build"
  },
  "devDependencies": {
    "@tauri-apps/cli": "^2"
  }
}
```

- [ ] **Step 3: Cargo.toml 版本 0.3.0**

```toml
[package]
name = "map-desktop"
version = "0.3.0"
description = "MAP 桌面端（Tauri 壳，加载服务端桌面端页面）"
edition = "2021"
```

- [ ] **Step 4: desktop.yml releaseBody 域名更新**

```yaml
          releaseBody: |
            MAP 桌面端工作台（Tauri 壳，零本地特权）。
            加载服务端页面 https://www.metaflowing.com/desktop/
            - macOS: .dmg（Apple Silicon / Intel）
            - Windows: .msi / .exe
            - Linux: .deb / .AppImage
```

- [ ] **Step 5: 验证**

Run: `python3 -c "import json; json.load(open('client/desktop/src-tauri/tauri.conf.json')); json.load(open('client/desktop/package.json'))"`
Expected: 无输出（JSON 合法）

- [ ] **Step 6: Commit**

```bash
git add client/desktop/ .github/workflows/desktop.yml
git commit -m "chore(desktop): 版本 0.3.0 + frontendDist 切换 metaflowing.com（旧域名停止）"
```

---

### Task 7: 旧域名 cabvqfg.kdns.fr 引用清理

**Files:**
- Modify: `backend/app/config.py`（注释 110/243 行）
- Modify: `backend/app/main.py`（注释 151/152 行）
- Modify: `backend/tests/test_console_entries.py`（host 头 135-166 行 + 断言 98 行）
- Modify: `backend/scripts/init_nacos_config.py`
- Modify: `backend/scripts/sync_shop_i18n_keys.py`
- Modify: `backend/scripts/setup_workbuddy_account.py`
- Modify: `backend/scripts/bulk_upload_api.py`
- Modify: `workbuddy/.env.example`
- Modify: `workbuddy/SKILL.md`
- Modify: `workbuddy/audit_*.py`、`verify_support_ui.py`、`debug_support_modal.py`、`upload_images.py`、`newapi_add_channel.py`、`wb_admin.py`（BASE 域名）

- [ ] **Step 1: 清理 backend 源码与注释**

用 sed 将 `cabvqfg.kdns.fr` 全部替换为 `metaflowing.com`（子域前缀保持不变：`www.` / `shop.` / `admin.` / `erp.` / `newapi.`）：

```bash
# 代码库内所有 cabvqfg.kdns.fr → metaflowing.com（保留前缀子域）
rg -l "cabvqfg\.kdns\.fr" backend/ .github/ workbuddy/ | while read -r f; do
  sed -i '' 's/cabvqfg\.kdns\.fr/metaflowing.com/g' "$f"
done
```

注意：macOS `sed -i ''`；Linux 用 `sed -i`。先 `git diff` 检查每条替换：
- `admin.cabvqfg.kdns.fr` → `admin.metaflowing.com`（重定向中间件测试 host，保留测试语义）
- `erp.cabvqfg.kdns.fr` → `erp.metaflowing.com`
- `shop.cabvqfg.kdns.fr` → `shop.metaflowing.com`
- `newapi.cabvqfg.kdns.fr` → `newapi.metaflowing.com`
- `www.cabvqfg.kdns.fr` → `www.metaflowing.com`
- `support@cabvqfg.kdns.fr` → `support@metaflowing.com`

- [ ] **Step 2: 确认 workbuddy/.env 本地文件不在 git 中（不替换）**

Run: `git ls-files workbuddy/.env | wc -l`
Expected: `0`（.env 未跟踪，无需处理；仅 .env.example 需要替换，已由 Step 1 覆盖）

- [ ] **Step 3: 验证无残留**

Run: `rg -c "cabvqfg" . --glob '!**/node_modules/**' --glob '!**/.codegraph/**' 2>/dev/null | grep -v ":0" || echo "无残留"`
Expected: `无残留`

- [ ] **Step 4: 更新 test_console_entries.py 桌面端断言（React 产物）**

`backend/tests/test_console_entries.py:94-101` 改为 React SPA 断言：

```python
async def test_desktop_entry_served(client):
    r = await client.get("/desktop/")
    assert r.status_code == 200
    body = r.text
    # 桌面端为 React SPA（client 构建产物，青花瓷工作台），入口 HTML 挂载到 #root
    assert 'id="root"' in body
    assert "/desktop/assets/" in body
    # 运行时配置须在 api.js 之前注入（容忍指纹哈希）
    assert _has(body, "client-config")
```

- [ ] **Step 5: 验证后端测试**

Run: `cd backend && python -m pytest tests/test_console_entries.py -q`
Expected: PASS（2 passed 或全部通过；`/desktop/` 断言需 React 产物就位——见 Task 8 Step 1）

- [ ] **Step 6: Commit**

```bash
git add backend/ .github/ workbuddy/
git commit -m "chore: 旧域名 cabvqfg.kdns.fr → metaflowing.com 全量清理"
```

---

### Task 8: 构建产物部署 + 全量验证

**Files:**
- 构建产物: `backend/app/static/desktop/`（vite 直出）
- Modify: `.github/workflows/ci.yml`（smoke 断言 data-app="desktop" → id="root"）

- [ ] **Step 1: 构建 client 产物**

Run: `cd webfront/apps/client && npm run build`
Expected: 成功，产物写入 `backend/app/static/desktop/`（index.html + assets/ 分包）。旧原生 index.html 被覆盖。

验证产物入口：
```bash
grep -q 'id="root"' backend/app/static/desktop/index.html && echo OK
grep -q '/desktop/assets/' backend/app/static/desktop/index.html && echo OK
```
Expected: 两个 OK

- [ ] **Step 2: 更新 CI smoke 断言**

`.github/workflows/ci.yml:231`：

```yaml
          curl -fs http://localhost:8000/desktop/ | grep -q 'id="root"'  # React 版客户端 SPA 入口
```

- [ ] **Step 3: 全量验证**

```bash
# 前端：typecheck + build
cd webfront/apps/client && npm run typecheck && npm run build

# 后端：全部测试
cd backend && python -m pytest tests/ -q

# 桌面端：版本号一致
python3 - <<'PY'
import json, tomllib
t = json.load(open('client/desktop/src-tauri/tauri.conf.json'))
p = json.load(open('client/desktop/package.json'))
assert t["version"] == "0.3.0" and p["version"] == "0.3.0"
c = open('client/desktop/src-tauri/Cargo.toml').read()
assert 'version = "0.3.0"' in c
assert t["build"]["frontendDist"] == "https://www.metaflowing.com/desktop/"
print("desktop 配置 OK")
PY
```

Expected: 全部通过

- [ ] **Step 4: 本地冒烟（可选）**

```bash
# 启动后端，确认 /desktop/ 返回 React 入口
cd backend && uvicorn app.main:app --port 8000 &
curl -s http://localhost:8000/desktop/ | grep -o 'id="root"' && echo "smoke OK"
```

- [ ] **Step 5: Commit 产物与 CI**

```bash
git add backend/app/static/desktop .github/workflows/ci.yml
git commit -m "build(client): 0.3.0 青花瓷工作台产物部署 /desktop/ + CI smoke 断言更新"
```

- [ ] **Step 6: 人工响应式走查清单（交付前执行）**

| 断点 | 检查项 |
|---|---|
| 375px | 汉堡开合会话抽屉、▤ 开合侧栏、输入贴底、触控 ≥44px、无横向滚动 |
| 768px | 会话列表收窄、侧栏抽屉可用、对话流式不卡顿 |
| 1280px | 三栏完整、导航高亮、语言切换生效、RTL(ar) 方向正确 |

---

### Task 9: 发版 tag（部署后执行）

- [ ] **Step 1: 推送 desktop-v0.3.0 tag 触发 Actions**

```bash
git tag desktop-v0.3.0
git push origin main --tags
```

- [ ] **Step 2: 检查 GitHub Release**

打开 https://github.com/anomalyco/opencode/releases（或仓库实际地址），确认：
- macOS aarch64/x86_64 .dmg
- Windows .msi/.exe
- Linux .deb/.AppImage
共 4 个 job 全部绿色。

- [ ] **Step 3: 新域名验证**

```bash
curl -s -o /dev/null -w "%{http_code}" https://www.metaflowing.com/desktop/
```
Expected: `200`

---

## Self-Review 记录

**Spec 覆盖：**
- §3 视觉主题 → Task 1（porcelain preset）+ Task 3/4/5（各组件换皮）
- §4 响应式 → Task 3（汉堡）+ Task 4（双抽屉/断点）+ Task 5（页面 padding）
- §5 动效 → Task 1（fadeIn/slideUp/stagger）+ Task 5（CountUp）
- §6 i18n 20 语言 → Task 2（LANGS/en 兜底/zh-CN 全量/RTL）+ Task 3-5（文案迁移）
- §7 真实数据 → 全部组件保持现有 API 调用，仅换皮（无硬编码示例）
- §8 旧域名清理 → Task 7 + Task 6（frontendDist）
- §9 版本发布 → Task 6 + Task 9
- §10 测试 → Task 8（typecheck/build/pytest/smoke）+ Task 8 Step 6（响应式走查）

**补充（spec 之外的必要项，已在计划内）：**
- React client 产物部署到 `/desktop/`（spec 隐含"发布新前端"，任务 1/8 显式化）
- CI smoke + 后端测试断言从 `data-app="desktop"` 更新为 `id="root"`（Task 7/8）

**Placeholder 扫描：** 无 TBD/TODO；每步含完整代码与命令。

**类型一致性：** `useI18n`/`t` 签名在 Task 2 定义、Task 3-5 复用；`I18nProvider` 在 main.tsx（Task 1）引用、Task 2 实现；`Drawer` 在 Task 3 定义、Task 4 消费；`CountUp` 在 Task 5 定义并同任务使用；`useOutletContext<{menuOpen,setMenuOpen}>` 在 Task 3 提供、Task 4 消费——一致。
