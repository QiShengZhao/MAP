import { createContext, useContext, useMemo, useState, type ReactNode } from "react";

export type Locale = "zh-CN" | "en-US";

const messages: Record<Locale, Record<string, string>> = {
  "zh-CN": {
    language: "English",
    logout: "退出",
    workspace: "工作区",
    new_workspace: "新建",
    client_title: "工作台",
    console_title: "管理后台",
    nav_chat: "对话",
    nav_usage: "用量",
    nav_memory: "记忆",
    nav_skills: "技能",
    nav_overview: "概览",
    nav_runs: "运行",
    nav_members: "成员",
    nav_risk: "风控",
    nav_billing: "计费",
    nav_sandboxes: "沙箱",
    nav_config: "配置",
    nav_workflows: "编排",
    nav_workflow_runs: "编排运行",
    nav_mcp: "MCP",
    nav_shops: "商家店铺",
    nav_payouts: "提现管理",
    nav_commerce_products: "平台商品",
    nav_commerce_categories: "商品分类",
    nav_commerce_orders: "商城订单",
    nav_commerce_coupons: "优惠券",
    nav_commerce_blog: "博客文章",
    nav_commerce_content: "内容管理",
  },
  "en-US": {
    language: "中文",
    logout: "Log out",
    workspace: "Workspace",
    new_workspace: "New",
    client_title: "Workspace",
    console_title: "Admin Console",
    nav_chat: "Chat",
    nav_usage: "Usage",
    nav_memory: "Memory",
    nav_skills: "Skills",
    nav_overview: "Overview",
    nav_runs: "Runs",
    nav_members: "Members",
    nav_risk: "Risk",
    nav_billing: "Billing",
    nav_sandboxes: "Sandboxes",
    nav_config: "Config",
    nav_workflows: "Workflows",
    nav_workflow_runs: "WF Runs",
    nav_mcp: "MCP",
    nav_shops: "Seller Shops",
    nav_payouts: "Payouts",
    nav_commerce_products: "Products",
    nav_commerce_categories: "Categories",
    nav_commerce_orders: "Orders",
    nav_commerce_coupons: "Coupons",
    nav_commerce_blog: "Blog",
    nav_commerce_content: "Content",
  },
};

type I18nValue = {
  locale: Locale;
  setLocale: (locale: Locale) => void;
  t: (key: string) => string;
};

const I18nContext = createContext<I18nValue | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocale] = useState<Locale>(() => {
    const saved = window.localStorage.getItem("map-locale");
    return saved === "en-US" || saved === "zh-CN"
      ? saved
      : navigator.language.toLowerCase().startsWith("zh") ? "zh-CN" : "en-US";
  });
  const value = useMemo<I18nValue>(() => ({
    locale,
    setLocale: (next) => {
      window.localStorage.setItem("map-locale", next);
      setLocale(next);
    },
    t: (key) => messages[locale][key] ?? key,
  }), [locale]);
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n() {
  const value = useContext(I18nContext);
  if (!value) throw new Error("useI18n must be used inside I18nProvider");
  return value;
}
