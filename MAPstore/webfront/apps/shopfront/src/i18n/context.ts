import { createContext } from "react";
import type { Lang, LANGS } from "./index";

export interface I18nValue {
  lang: Lang;
  setLang: (l: Lang) => void;
  t: (k: string, vars?: Record<string, any>) => string;
  langs: typeof LANGS;
}

export const I18nCtx = createContext<I18nValue | null>(null);

