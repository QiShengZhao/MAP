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

const KEY = "mapshop_lang";
// A localized search result can hint the first language. Keep the hint for
// this document only, so following internal links does not change API locale.
const entryLanguage = typeof window === "undefined" ? null : new URLSearchParams(window.location?.search).get("lang");
let selected: Lang | undefined;

function normalize(raw: string): Lang | undefined {
  const tag = raw.trim().toLowerCase().replace(/_/g, "-");
  const [base, variant] = tag.split("-");
  if (base === "zh") return ["hant", "tw", "hk", "mo"].includes(variant) ? "zh-TW" : "zh-CN";
  return LANGS.find(l => l.code === base)?.code;
}

export function resolveLanguage(saved: string | null, browser: readonly string[], hint?: string | null): Lang {
  for (const value of [saved, hint, ...browser]) {
    const lang = value && normalize(value);
    if (lang) return lang;
  }
  return "en";
}

export function currentLang(): Lang {
  if (selected) return selected;
  let saved = null;
  try { saved = localStorage.getItem(KEY); } catch { /* storage is optional */ }
  const browser = typeof navigator === "undefined" ? [] : [...(navigator.languages ?? []), navigator.language];
  return resolveLanguage(saved, browser, entryLanguage);
}

export function rememberLanguage(lang: Lang) {
  selected = lang;
  try { localStorage.setItem(KEY, lang); } catch { /* this tab retains the selection */ }
}

export function interpolate(template: string, vars?: Record<string, unknown>) {
  if (!vars) return template;
  return template.replace(/\{(\w+)\}/g, (token, key) =>
    Object.prototype.hasOwnProperty.call(vars, key) ? String(vars[key]) : token);
}
