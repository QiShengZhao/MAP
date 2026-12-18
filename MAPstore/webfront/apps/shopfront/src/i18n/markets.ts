import { LANGS, type Lang } from "./locale.ts";

export interface StorefrontMarket {
  code: string;
  name: string;
  languages: readonly Lang[];
  /** Destination taxonomy for storefront display; routing still uses `code`. */
  kind: "country" | "region";
  /** Administrative parent for a region, not a shipping or tax fallback. */
  parentCode?: "CN";
}

/**
 * 当前已经过发布门禁验证的商城目的地。
 *
 * 语言覆盖与可配送范围是两个独立事实：22 种语言可供所有访客浏览，只有
 * 此目录中的目的地才能进入报价和支付流程。新增国家或地区前必须同步验证配送分区、
 * 在线支付方式和承运商线路，不能仅因支持当地语言就开放结账。`code` 是承运、
 * 报价与地址接口使用的目的地代码，不表示所有目的地具有相同的行政层级。
 */
export const STOREFRONT_MARKETS = [
  { code: "US", name: "United States", languages: ["en", "es"], kind: "country" },
  { code: "CA", name: "Canada", languages: ["en", "fr"], kind: "country" },
  { code: "GB", name: "United Kingdom", languages: ["en"], kind: "country" },
  { code: "CN", name: "中国大陆", languages: ["zh-CN"], kind: "country" },
  { code: "HK", name: "中国香港特别行政区", languages: ["zh-TW", "en"], kind: "region", parentCode: "CN" },
  { code: "MO", name: "中国澳门特别行政区", languages: ["zh-TW", "en"], kind: "region", parentCode: "CN" },
  { code: "TW", name: "中国台湾地区", languages: ["zh-TW"], kind: "region", parentCode: "CN" },
  { code: "DE", name: "Deutschland", languages: ["de"], kind: "country" },
  { code: "FR", name: "France", languages: ["fr"], kind: "country" },
  { code: "ES", name: "España", languages: ["es"], kind: "country" },
  { code: "PT", name: "Portugal", languages: ["pt"], kind: "country" },
  { code: "IT", name: "Italia", languages: ["it"], kind: "country" },
  { code: "NL", name: "Nederland", languages: ["nl"], kind: "country" },
  { code: "RU", name: "Россия", languages: ["ru"], kind: "country" },
  { code: "PL", name: "Polska", languages: ["pl"], kind: "country" },
  { code: "SE", name: "Sverige", languages: ["sv"], kind: "country" },
  { code: "TR", name: "Türkiye", languages: ["tr"], kind: "country" },
  { code: "JP", name: "日本", languages: ["ja"], kind: "country" },
  { code: "KR", name: "대한민국", languages: ["ko"], kind: "country" },
  { code: "SG", name: "Singapore", languages: ["en", "zh-CN", "ms"], kind: "country" },
  { code: "MY", name: "Malaysia", languages: ["ms", "en", "zh-CN"], kind: "country" },
  { code: "TH", name: "ประเทศไทย", languages: ["th"], kind: "country" },
  { code: "VN", name: "Việt Nam", languages: ["vi"], kind: "country" },
  { code: "ID", name: "Indonesia", languages: ["id"], kind: "country" },
  { code: "IN", name: "भारत", languages: ["hi", "en"], kind: "country" },
  { code: "AU", name: "Australia", languages: ["en"], kind: "country" },
  { code: "BR", name: "Brasil", languages: ["pt"], kind: "country" },
  { code: "ZA", name: "South Africa", languages: ["en"], kind: "country" },
  { code: "AE", name: "الإمارات العربية المتحدة", languages: ["ar", "en"], kind: "country" },
  { code: "IL", name: "ישראל", languages: ["he", "ar"], kind: "country" },
] as const satisfies readonly StorefrontMarket[];

export const STOREFRONT_COUNTRY_CODES = STOREFRONT_MARKETS.map((market) => market.code);

const traditional: Record<string, string> = {
  CN: "中國大陸", HK: "中國香港特別行政區", MO: "中國澳門特別行政區", TW: "中國台灣地區",
};

const labels = new Map<Lang, readonly StorefrontMarket[]>();

export function localizedMarkets(lang: Lang): readonly StorefrontMarket[] {
  const cached = labels.get(lang);
  if (cached) return cached;
  if (typeof Intl.DisplayNames !== "function") return STOREFRONT_MARKETS;
  const regions = new Intl.DisplayNames([lang], { type: "region", fallback: "none" });
  const markets = STOREFRONT_MARKETS.map(market => {
    if (lang === "zh-CN" && traditional[market.code]) return market;
    const name = (lang === "zh-TW" && traditional[market.code]) || regions.of(market.code) || market.name;
    return { ...market, name };
  });
  labels.set(lang, markets);
  return markets;
}

export function marketsForLanguage(lang: Lang): readonly StorefrontMarket[] {
  const exact = STOREFRONT_MARKETS.filter((market) => market.languages.includes(lang as never));
  return exact.length ? exact : STOREFRONT_MARKETS;
}

export const LANGUAGE_MARKETS: Readonly<Record<Lang, readonly string[]>> = Object.fromEntries(
  LANGS.map(({ code }) => [code, marketsForLanguage(code).map((market) => market.code)]),
) as unknown as Record<Lang, readonly string[]>;
