import { useEffect } from "react";
import { useLocation } from "react-router-dom";
import { useI18n } from "@/i18n";
import { canonicalUrl, imageUrl, pageUrl, SITE } from "./site";
import { setMeta, removeMeta, setLink, removeLink, setJsonLd, clearManagedJsonLd } from "./meta";

export interface SeoProps {
  title?: string;
  description?: string;
  image?: string;
  type?: "website" | "article" | "product";
  noindex?: boolean;
  canonical?: string;
  jsonLd?: Record<string, unknown> | Record<string, unknown>[];
}

const privateRoute = /^\/(account|cart|checkout|orders|search|compare|refer|messages|catalog-admin|email-preferences|wishlist)(\/|$)/i;

function head(title: string, description: string, lang: string, canonical?: string, props?: SeoProps) {
  const locale = new Intl.Locale(lang).maximize();
  const image = imageUrl(props?.image) ?? SITE.image;
  document.title = title;
  setMeta({ name: "description", content: description });
  setMeta({ name: "robots", content: canonical ? "index,follow" : "noindex,nofollow" });
  if (canonical) {
    setLink("canonical", canonical);
    setMeta({ property: "og:url", content: canonical });
  } else {
    removeLink("canonical");
    removeMeta({ property: "og:url" });
  }
  setMeta({ property: "og:site_name", content: SITE.name });
  setMeta({ property: "og:title", content: title });
  setMeta({ property: "og:description", content: description });
  setMeta({ property: "og:type", content: props?.type ?? "website" });
  setMeta({ property: "og:locale", content: locale.language + "_" + locale.region });
  setMeta({ property: "og:image", content: image });
  setMeta({ name: "twitter:card", content: "summary_large_image" });
  setMeta({ name: "twitter:title", content: title });
  setMeta({ name: "twitter:description", content: description });
  setMeta({ name: "twitter:image", content: image });
  clearManagedJsonLd();
  if (props?.jsonLd) {
    const blocks = Array.isArray(props.jsonLd) ? props.jsonLd : [props.jsonLd];
    blocks.forEach((data, i) => setJsonLd(`seo-ld-${i}`, { "@context": "https://schema.org", ...data }, true));
  }
}

export function useSeo(props: SeoProps = {}): void {
  const { pathname, search } = useLocation();
  const { lang, t } = useI18n();
  const preview = typeof window !== "undefined" && !!window.__MAP_STOREFRONT_PREVIEW__;
  const noindex = props.noindex || privateRoute.test(pathname) || preview;
  const canonical = noindex ? undefined : canonicalUrl(pathname, search, props.canonical);
  const title = props.title?.trim() ? `${props.title.trim()} · ${SITE.name}` : t("seo.title");
  const description = props.description?.trim().replace(/\s+/g, " ") || t("seo.desc");
  const jsonLdKey = JSON.stringify(props.jsonLd ?? null);

  useEffect(() => {
    head(title, description, lang, canonical, canonical ? props : undefined);
    // Lazy routes, redirects and the messages drawer can mount without a page hook.
    // Never leave a previous product's image, URL or structured data behind.
    return () => head(t("seo.title"), t("seo.desc"), lang);
  }, [title, description, lang, t, canonical, props.image, props.type, jsonLdKey]);
}

// The catalog server may inject anonymous Organization and home breadcrumb
// blocks into /store/. Reuse its configured organization, not the old breadcrumb.
function adoptOrganization() {
  let organization: Record<string, unknown> = {};
  for (const node of document.head.querySelectorAll<HTMLScriptElement>('script[type="application/ld+json"]')) {
    if (node.id && node.id !== "seo-org") continue;
    try {
      const data = JSON.parse(node.textContent || "");
      if (data?.["@type"] === "Organization") {
        organization = data;
        if (!node.id) node.remove();
      } else if (data?.["@type"] === "BreadcrumbList" && data.itemListElement?.length === 1) {
        node.remove();
      }
    } catch { /* Ignore unrelated scripts. */ }
  }
  return organization;
}

export function GlobalSeo(): null {
  const { lang, t } = useI18n();
  useEffect(() => {
    const home = pageUrl("/");
    setJsonLd("seo-org", {
      ...adoptOrganization(),
      "@context": "https://schema.org",
      "@type": "Organization",
      name: SITE.name,
      url: home,
      logo: pageUrl("/favicon.svg"),
    });
    setJsonLd("seo-website", {
      "@context": "https://schema.org",
      "@type": "WebSite",
      name: SITE.name,
      url: home,
      inLanguage: lang,
      potentialAction: {
        "@type": "SearchAction",
        target: `${pageUrl("/search")}?q={search_term_string}`,
        "query-input": "required name=search_term_string",
      },
    });
    head(t("seo.title"), t("seo.desc"), lang);
  }, [lang, t]);
  return null;
}
