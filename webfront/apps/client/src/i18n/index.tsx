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
    } catch {
      /* ignore */
    }
  }, [lang]);

  const setLang = (l: Lang) => {
    setLangState(l);
    try {
      window.localStorage.setItem(KEY, l);
    } catch {
      /* ignore */
    }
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
