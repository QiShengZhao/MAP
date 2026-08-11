import { useEffect } from "react";
import { useLocation } from "react-router-dom";
import { SITE } from "./site";
import { setMeta, setLink, setJsonLd, clearManagedJsonLd } from "./meta";
import { useI18n } from "@/i18n";

export interface SeoProps {
  /** 页面标题（将追加「 · MAP Shop」后缀）；省略则用站点默认标题 */
  title?: string;
  /** 页面描述；省略则用站点默认描述 */
  description?: string;
  /** 社交分享图 URL；省略则用站点默认图 */
  image?: string;
  /** OG 类型：website / article / product */
  type?: "website" | "article" | "product";
  /** 是否禁止索引（购物车/结账/账户等） */
  noindex?: boolean;
  /** 自定义 canonical；省略则由 pathname 推导 */
  canonical?: string;
  /** 页面级 JSON-LD（会与全局 org/website 共存） */
  jsonLd?: Record<string, unknown> | Record<string, unknown>[];
}

/**
 * 在 SPA 路由切换时动态设置 <title>、meta、OG/Twitter、canonical 与页面级 JSON-LD。
 * 全局 Organization / WebSite 结构化数据由 <GlobalSeo /> 单独、持久注入。
 */
export function useSeo(props: SeoProps = {}): void {
  const { pathname } = useLocation();
  const { lang, t } = useI18n();
  const jsonLdKey = JSON.stringify(props.jsonLd ?? null);

  useEffect(() => {
    const title = props.title ? `${props.title} · ${SITE.name}` : t("seo.title");
    const pageUrl = `${SITE.url}${SITE.basePath}${pathname}`;
    const canonical = props.canonical ?? pageUrl;
    const desc = props.description ?? t("seo.desc");
    const img = props.image ?? SITE.image;
    const ogType =
      props.type === "article" ? "article" : props.type === "product" ? "product" : "website";

    document.title = title;

    setMeta({ name: "description", content: desc });
    setMeta({ name: "robots", content: props.noindex ? "noindex,nofollow" : "index,follow" });
    setLink("canonical", canonical);

    setMeta({ property: "og:site_name", content: SITE.name });
    setMeta({ property: "og:title", content: title });
    setMeta({ property: "og:description", content: desc });
    setMeta({ property: "og:type", content: ogType });
    setMeta({ property: "og:url", content: canonical });
    setMeta({ property: "og:locale", content: lang.replace("-", "_") });
    if (img) setMeta({ property: "og:image", content: img });

    setMeta({ name: "twitter:card", content: "summary_large_image" });
    setMeta({ name: "twitter:title", content: title });
    setMeta({ name: "twitter:description", content: desc });
    if (img) setMeta({ name: "twitter:image", content: img });
    if (SITE.twitter) setMeta({ name: "twitter:site", content: SITE.twitter });

    // 仅替换「本页」托管的 JSON-LD，保留全局 org/website
    clearManagedJsonLd();
    const ld = props.jsonLd;
    if (ld) {
      const arr = Array.isArray(ld) ? ld : [ld];
      arr.forEach((d, i) =>
        setJsonLd(`seo-ld-${i}`, { "@context": "https://schema.org", ...d }, true),
      );
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    pathname,
    props.title,
    props.description,
    props.image,
    props.type,
    props.noindex,
    props.canonical,
    jsonLdKey,
    lang,
  ]);
}

/**
 * 全局结构化数据：Organization + 带站点搜索动作的 WebSite。
 * 渲染一次、跨路由常驻（不使用 data-seo 标记，故不会被 useSeo 清除）。
 */
export function GlobalSeo(): null {
  useEffect(() => {
    const home = `${SITE.url}${SITE.basePath}/`;
    setJsonLd("seo-org", {
      "@context": "https://schema.org",
      "@type": "Organization",
      name: SITE.name,
      url: home,
      logo: `${SITE.url}${SITE.basePath}/favicon.svg`,
      sameAs: [
        "https://www.instagram.com/mapshop",
        "https://www.tiktok.com/@mapshop",
        "https://www.pinterest.com/mapshop",
      ],
    });
    setJsonLd("seo-website", {
      "@context": "https://schema.org",
      "@type": "WebSite",
      name: SITE.name,
      url: home,
      potentialAction: {
        "@type": "SearchAction",
        target: `${SITE.url}${SITE.basePath}/search?q={search_term_string}`,
        "query-input": "required name=search_term_string",
      },
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return null;
}
