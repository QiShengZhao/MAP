import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import en from "./en";
import zh from "./zh-CN";
import zhTW from "./zh-TW";
import ja from "./ja";
import ko from "./ko";
import de from "./de";
import fr from "./fr";
import es from "./es";
import pt from "./pt";
import it from "./it";
import nl from "./nl";
import ru from "./ru";
import pl from "./pl";
import sv from "./sv";
import tr from "./tr";
import ar from "./ar";
import th from "./th";
import vi from "./vi";
import id from "./id";
import hi from "./hi";
import ms from "./ms";
import he from "./he";

/* 与原生 JS 版 MAP Shop 完全一致的 22 种语言清单（覆盖主要可配送市场）。
   其余 20 种语种无独立翻译字典时回退英文——与原网站懒加载缺失即回退的机制一致，
   也符合此前“只加 EN 兜底字典、其余回退”的约定。 */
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
  { code: "ms", name: "Bahasa Melayu" },
  { code: "he", name: "עברית" },
] as const;

export type Lang = (typeof LANGS)[number]["code"];

const RTL = new Set(["ar", "he", "fa", "ur"]);

/* 已维护翻译的字典：20 语种完整本地化；ms/he 暂为 en 副本占位（待翻译）。 */
const dicts: Record<Lang, Record<string, string>> = {
  en, "zh-CN": zh, "zh-TW": zhTW, ja, ko, de, fr, es, pt, it, nl, ru, pl, sv, tr, ar, th, vi, id, hi, ms, he,
};

/* 主语言回退（如 zh-TW → zh-CN）。 */
const FALLBACK: Partial<Record<Lang, Lang>> = { "zh-TW": "zh-CN" };

const KEY = "mapshop_lang";

interface I18nValue {
  lang: Lang;
  setLang: (l: Lang) => void;
  t: (k: string, vars?: Record<string, any>) => string;
  langs: typeof LANGS;
}

const I18nCtx = createContext<I18nValue | null>(null);

function lookup(key: string, lang: Lang): string {
  const d = dicts[lang];
  if (d && d[key] != null) return d[key];
  const fb = FALLBACK[lang];
  const fd = fb ? dicts[fb] : undefined;
  if (fd && fd[key] != null) return fd[key];
  return dicts.en[key] ?? key;
}

function detect(): Lang {
  const saved = (typeof localStorage !== "undefined" && localStorage.getItem(KEY)) as Lang | null;
  if (saved && LANGS.some((l) => l.code === saved)) return saved;
  if (typeof navigator !== "undefined") {
    for (const raw of navigator.languages || [navigator.language || "en"]) {
      const tag = (raw || "en").replace("_", "-");
      if (LANGS.some((l) => l.code === tag)) return tag as Lang;
      const base = tag.split("-")[0];
      const hit = LANGS.find((l) => l.code.split("-")[0] === base);
      if (hit) return hit.code;
    }
  }
  return "en";
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<Lang>(() => detect());

  useEffect(() => {
    try {
      document.documentElement.lang = lang;
      document.documentElement.dir = RTL.has(lang.split("-")[0]) ? "rtl" : "ltr";
    } catch {
      /* ignore */
    }
  }, [lang]);

  const setLang = (l: Lang) => {
    setLangState(l);
    try {
      localStorage.setItem(KEY, l);
    } catch {
      /* ignore */
    }
  };

  const t = useCallback(
    (k: string, vars?: Record<string, any>) => {
      let s = lookup(k, lang);
      if (vars) for (const [kk, vv] of Object.entries(vars)) s = s.replace(`{${kk}}`, String(vv));
      return s;
    },
    [lang],
  );

  return <I18nCtx.Provider value={{ lang, setLang, t, langs: LANGS }}>{children}</I18nCtx.Provider>;
}

export function useI18n() {
  const ctx = useContext(I18nCtx);
  if (!ctx) throw new Error("useI18n must be used within I18nProvider");
  return ctx;
}
