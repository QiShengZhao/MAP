import { useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { I18nCtx } from "./context";
import en from "./en";
import zh from "./zh-CN";
import { currentLang, interpolate, LANGS, rememberLanguage, type Lang } from "./locale";
export { LANGS, type Lang } from "./locale";

const RTL = new Set(["ar", "he"]);

/* 22 个商城语种；购买关键路径全部本地化，非关键缺词回退英文。 */
const dicts: Partial<Record<Lang, Record<string, string>>> = { en, "zh-CN": zh };
const loaders: Partial<Record<Lang, () => Promise<{ default: Record<string, string> }>>> = {
  "zh-TW": () => import("./zh-TW"),
  "ja": () => import("./ja"),
  "ko": () => import("./ko"),
  "de": () => import("./de"),
  "fr": () => import("./fr"),
  "es": () => import("./es"),
  "pt": () => import("./pt"),
  "it": () => import("./it"),
  "nl": () => import("./nl"),
  "ru": () => import("./ru"),
  "pl": () => import("./pl"),
  "sv": () => import("./sv"),
  "tr": () => import("./tr"),
  "ar": () => import("./ar"),
  "th": () => import("./th"),
  "vi": () => import("./vi"),
  "id": () => import("./id"),
  "hi": () => import("./hi"),
  "ms": () => import("./ms"),
  "he": () => import("./he"),
};

/* 主语言回退（如 zh-TW → zh-CN）。 */
const FALLBACK: Partial<Record<Lang, Lang>> = { "zh-TW": "zh-CN" };

function lookup(key: string, lang: Lang): string {
  const d = dicts[lang];
  if (d && d[key] != null) return d[key];
  const fb = FALLBACK[lang];
  const fd = fb ? dicts[fb] : undefined;
  if (fd && fd[key] != null) return fd[key];
  return en[key] ?? key;
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setActive] = useState(currentLang);
  const [requested, setLang] = useState(lang);
  const [ready, setReady] = useState(() => Boolean(dicts[lang]));
  const [failed, setFailed] = useState(false);
  const [attempt, retry] = useState(0);

  useEffect(() => {
    let active = true;
    setFailed(false);
    async function activate() {
      if (!dicts[requested]) {
        const load = loaders[requested];
        if (!load) throw new Error("Missing dictionary");
        dicts[requested] = (await load()).default;
      }
      // Keep the form mounted and the old language active until the new bundle is ready.
      if (!active) return;
      if (requested !== lang) rememberLanguage(requested);
      setActive(requested);
      setReady(true);
    }
    activate().catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [requested, lang, attempt]);

  useEffect(() => {
    document.documentElement.lang = lang;
    document.documentElement.dir = RTL.has(lang) ? "rtl" : "ltr";
  }, [lang]);

  const t = useCallback(
    (key: string, vars?: Record<string, unknown>) => interpolate(lookup(key, lang), vars),
    [lang],
  );

  return <I18nCtx.Provider value={{ lang, requested, setLang, t, langs: LANGS }}>
    {failed && <div role="alert" className="p-4 text-center">
      {t("common.loadError")} <button className="btn-outline" onClick={() => retry(n => n + 1)}>{t("common.retry")}</button>
    </div>}
    {ready ? children : !failed && <div role="status" aria-busy="true" className="mx-auto my-12 h-8 w-8 animate-spin rounded-full border-2 border-current border-t-transparent" />}
  </I18nCtx.Provider>;
}

export function useI18n() {
  const ctx = useContext(I18nCtx);
  if (!ctx) throw new Error("useI18n must be used within I18nProvider");
  return ctx;
}
