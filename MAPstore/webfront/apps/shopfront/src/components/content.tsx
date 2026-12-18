// 平台内容渲染：顶部公告条 / 首页 banner 轮播 / CMS 落地页
import { useParams } from "react-router-dom";
import { useI18n } from "@/i18n";
import { useSeo } from "@/seo/useSeo";
import { useContent, useStorefrontPage } from "@/api/hooks";
import type { ContentItem } from "@/api/types";
import { isStoreShop, singleStoreRedirect } from "@/lib/single-store";
import { SmartLink } from "@/router/SmartLink";
import { Container } from "@/components/ui";

// Drop obsolete shop promotions instead of relabelling them as links to our own products.
function storeContent(items: ContentItem[] = []) {
  const origin = typeof window === "undefined" ? "https://localhost" : window.location.origin;
  const base = import.meta.env.BASE_URL;
  return items.flatMap(item => {
    if (!item.link_url) return [item];
    let url: URL;
    try { url = new URL(item.link_url, origin); } catch { return []; }
    if (!["http:", "https:", "mailto:", "tel:"].includes(url.protocol)) return [];
    if (url.origin !== origin) return [item];
    const pathname = url.pathname.startsWith(base) ? "/" + url.pathname.slice(base.length) : url.pathname;
    if (/^\/shops(?:\/|$)/i.test(pathname) || url.searchParams.getAll("shop").some(shop => !isStoreShop(shop))) return [];
    const oldShop = pathname.match(/^\/shop\/([^/]+)/i);
    if (oldShop && !isStoreShop(oldShop[1])) return [];
    const { search, hash } = url;
    const link_url = singleStoreRedirect({ pathname, search, hash }) ?? pathname + search + hash;
    return [{ ...item, link_url }];
  });
}

export function ContentLoadError({ retry }: { retry: () => unknown }) {
  const { t } = useI18n();
  return (
    <div data-boundary="platform-content-error" role="alert" className="border-b border-err/30 bg-err/5 px-4 py-2 text-center text-sm text-err">
      <span>{t("common.loadError")}</span>
      <button type="button" className="ms-3 underline" onClick={() => void retry()}>{t("common.retry")}</button>
    </div>
  );
}

/** 顶部公告条：只取一条（sort_order 最小），整条可点击 */
export function AnnouncementBar() {
  const content = useContent("announcement");
  if (content.isError) return <ContentLoadError retry={content.refetch} />;
  const [item] = storeContent(content.data);
  if (!item?.title) return null;
  const inner = (
    <span className="text-sm font-medium">{item.title}</span>
  );
  if (item.link_url && !item.link_url.startsWith("/")) {
    return (
      <div className="bg-action-700 px-4 py-1.5 text-center text-white">
        <a href={item.link_url} className="hover:underline">{inner}</a>
      </div>
    );
  }
  return (
    <div className="bg-action-700 px-4 py-1.5 text-center text-white">
      {item.link_url ? (
        <SmartLink to={item.link_url} className="hover:underline">{inner}</SmartLink>
      ) : inner}
    </div>
  );
}

/** 首页 banner 轮播：CSS scroll-snap 横向滚动（无第三方依赖） */
export function BannerCarousel() {
  const content = useContent("banner");
  if (content.isError) return <ContentLoadError retry={content.refetch} />;
  const banners = storeContent(content.data).filter((b) => b.image_url);
  if (banners.length === 0) return null;
  return (
    <Container className="py-4">
      <div className="flex snap-x snap-mandatory gap-3 overflow-x-auto pb-1">
        {banners.map((b) => {
          const tile = (
            <>
              <img src={b.image_url} alt={b.title || b.handle}
                className="h-44 w-full rounded-2xl bg-action-50 object-cover" loading="lazy" />
              {b.title && <p className="mt-1 text-sm font-medium text-ink">{b.title}</p>}
            </>
          );
          const cls = "snap-start block shrink-0 basis-[92%] sm:basis-[45%] lg:basis-[30%]";
          if (b.link_url && b.link_url.startsWith("/")) {
            return <SmartLink key={b.id} to={b.link_url} className={cls}>{tile}</SmartLink>;
          }
          if (b.link_url) {
            return <a key={b.id} href={b.link_url} className={cls}>{tile}</a>;
          }
          return <div key={b.id} className={cls}>{tile}</div>;
        })}
      </div>
    </Container>
  );
}

/** CMS 落地页：/pages/:handle */
export function CmsPage() {
  const { t } = useI18n();
  const { handle = "" } = useParams();
  const storefront = useStorefrontPage(handle);
  const content = useContent("cms_page");
  const { data, isLoading } = content;
  const page = (data ?? []).find((p) => p.handle === handle);
  const paragraphs = (page?.body ?? "").split(/\n\s*\n/).filter(Boolean);
  const title = storefront.data?.title || page?.title;
  useSeo({
    title: title || t("content.notFound"),
    description: storefront.data ? undefined : paragraphs[0]?.slice(0, 240),
    noindex: !title || storefront.isLoading || (!storefront.data && content.isError),
  });
  if (content.isError && !storefront.data) return <ContentLoadError retry={content.refetch} />;
  if (storefront.isLoading || (storefront.isError && isLoading)) return null;
  if (storefront.data) {
    return (
      <Container className="py-12">
        <h1 className="font-sans text-3xl text-ink">{storefront.data.title}</h1>
        <div className="mt-6 flex flex-col gap-8">
          {(storefront.data.modules ?? []).map((module: Record<string, any>, i: number) => (
            <StorefrontModule key={`${module.type}-${i}`} module={module} />
          ))}
        </div>
      </Container>
    );
  }
  if (isLoading) return null;
  if (!page) {
    return (
      <Container className="py-20 text-center">
        <p className="text-lg text-ink-dim">{t("content.notFound")}</p>
      </Container>
    );
  }
  return (
    <Container className="py-12">
      <h1 className="font-sans text-3xl text-ink">{page.title}</h1>
      <div className="mt-6 max-w-3xl space-y-4 leading-relaxed text-ink-dim">
        {paragraphs.map((p, i) => <p key={i}>{p}</p>)}
      </div>
    </Container>
  );
}

function StorefrontModule({ module }: { module: Record<string, any> }) {
  const { t } = useI18n();
  switch (module.type) {
    case "hero":
      return (
        <section className="overflow-hidden rounded-2xl bg-action-50">
          {module.image_url && (
            <img src={module.image_url} alt={module.title || ""}
              className="h-56 w-full object-cover" />
          )}
          <div className="p-6">
            {module.title && <h2 className="font-sans text-2xl text-ink">{module.title}</h2>}
            {module.body && <p className="mt-2 whitespace-pre-wrap text-ink-dim">{module.body}</p>}
          </div>
        </section>
      );
    case "grid":
      return (
        <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {(Array.isArray(module.items) ? module.items : []).map((item: Record<string, any>, i: number) => (
            <div key={`${item.title || "item"}-${i}`} className="card-surface overflow-hidden">
              {item.image_url && <img src={item.image_url} alt={item.title || ""} className="h-40 w-full object-cover" />}
              <div className="p-4">
                <h2 className="font-medium text-ink">{item.title || ""}</h2>
                {item.body && <p className="mt-1 text-sm text-ink-dim">{item.body}</p>}
              </div>
            </div>
          ))}
        </section>
      );
    case "collection":
      return (
        <SmartLink to={`/shop?collection=${encodeURIComponent(module.handle || "")}`}
          className="card-surface block p-6 transition hover:-translate-y-0.5">
          <h2 className="font-sans text-2xl text-ink">{module.title || module.handle || t("nav.shop")}</h2>
          {module.body && <p className="mt-2 text-ink-dim">{module.body}</p>}
        </SmartLink>
      );
    case "html":
      return <div className="whitespace-pre-wrap leading-relaxed text-ink-dim">{module.html || ""}</div>;
    default:
      return null;
  }
}
