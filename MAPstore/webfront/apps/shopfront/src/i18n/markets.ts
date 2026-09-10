import type { Lang } from "./index";

export interface StorefrontMarket {
  code: string;
  name: string;
  languages: readonly Lang[];
}

/**
 * 当前已经过发布门禁验证的商城目的地。
 *
 * 语言覆盖与可配送范围是两个独立事实：22 种语言可供所有访客浏览，只有
 * 此目录中的国家才能进入报价和支付流程。新增国家前必须同步验证配送分区、
 * 在线支付方式和承运商线路，不能仅因支持当地语言就开放结账。
 */
export const STOREFRONT_MARKETS = [
  { code: "US", name: "United States", languages: ["en", "es"] },
  { code: "CA", name: "Canada", languages: ["en", "fr"] },
  { code: "GB", name: "United Kingdom", languages: ["en"] },
  { code: "CN", name: "中国大陆", languages: ["zh-CN"] },
  { code: "TW", name: "台灣", languages: ["zh-TW"] },
  { code: "HK", name: "香港", languages: ["zh-TW", "en"] },
  { code: "DE", name: "Deutschland", languages: ["de"] },
  { code: "FR", name: "France", languages: ["fr"] },
  { code: "ES", name: "España", languages: ["es"] },
  { code: "PT", name: "Portugal", languages: ["pt"] },
  { code: "IT", name: "Italia", languages: ["it"] },
  { code: "NL", name: "Nederland", languages: ["nl"] },
  { code: "RU", name: "Россия", languages: ["ru"] },
  { code: "PL", name: "Polska", languages: ["pl"] },
  { code: "SE", name: "Sverige", languages: ["sv"] },
  { code: "TR", name: "Türkiye", languages: ["tr"] },
  { code: "JP", name: "日本", languages: ["ja"] },
  { code: "KR", name: "대한민국", languages: ["ko"] },
  { code: "SG", name: "Singapore", languages: ["en", "zh-CN", "ms"] },
  { code: "MY", name: "Malaysia", languages: ["ms", "en", "zh-CN"] },
  { code: "TH", name: "ประเทศไทย", languages: ["th"] },
  { code: "VN", name: "Việt Nam", languages: ["vi"] },
  { code: "ID", name: "Indonesia", languages: ["id"] },
  { code: "IN", name: "भारत", languages: ["hi", "en"] },
  { code: "AU", name: "Australia", languages: ["en"] },
  { code: "BR", name: "Brasil", languages: ["pt"] },
  { code: "ZA", name: "South Africa", languages: ["en"] },
  { code: "AE", name: "الإمارات العربية المتحدة", languages: ["ar", "en"] },
  { code: "IL", name: "ישראל", languages: ["he", "ar"] },
] as const satisfies readonly StorefrontMarket[];

export const STOREFRONT_COUNTRY_CODES = STOREFRONT_MARKETS.map((market) => market.code);

export function marketsForLanguage(lang: Lang): readonly StorefrontMarket[] {
  const exact = STOREFRONT_MARKETS.filter((market) => market.languages.includes(lang as never));
  return exact.length ? exact : STOREFRONT_MARKETS;
}

export const LANGUAGE_MARKETS: Readonly<Record<Lang, readonly string[]>> = Object.fromEntries(
  ([
    "en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl",
    "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he",
  ] as Lang[]).map((lang) => [lang, marketsForLanguage(lang).map((market) => market.code)]),
) as unknown as Record<Lang, readonly string[]>;
