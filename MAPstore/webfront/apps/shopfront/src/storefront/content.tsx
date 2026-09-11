import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { req, ShopApiError } from "@/api/client";
import { useStorefrontCategories, useStorefrontProducts } from "@/api/hooks";
import { Container, ProductCard, Spinner } from "@/components/ui";
import type { Shop } from "@/api/types";
import { useI18n } from "@/i18n";
import { useShopping } from "@/state/shopping";
import { gridColumnClass, heroPresentation, richTextBody } from "./module-presentation";

type Module = { id: string; type: string; config?: Record<string, unknown>; visibility?: { enabled?: boolean; countries?: string[] } };
type PublishedPage = { modules?: Module[]; revision?: number; variant_id?: string; shop_slug?: string };

declare global {
  interface Window {
    __MAP_STOREFRONT_PREVIEW__?: { token: string; dataUrl: string };
  }
}

function text(value: unknown) { return typeof value === "string" ? value : ""; }

function collectionLimit(value: unknown) {
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed >= 1 ? Math.min(parsed, 48) : 8;
}

function ProductCollection({ shop, config, requiresCategory = false }: { shop: string; config: Record<string, unknown>; requiresCategory?: boolean }) {
  const { country } = useShopping();
  const categoryId = text(config.category_id).trim();
  const categories = useStorefrontCategories(shop, requiresCategory && !!shop);
  const category = categories.data?.find((item) => item.id === categoryId);
  const categoryReady = !requiresCategory || (!!categoryId && !!category);
  const products = useStorefrontProducts({ shop, country: country || undefined, category: requiresCategory ? categoryId : undefined, limit: collectionLimit(config.limit) }, !!shop && categoryReady);
  if (!shop) return <section className="py-7 text-sm text-ink-dim">This preview has no public shop binding for its product collection.</section>;
  if (requiresCategory && !categoryId) return <section className="py-7"><h2 className="text-xl font-semibold text-ink">{text(config.title) || "Products"}</h2><p role="status" className="mt-3 text-sm text-ink-dim">This collection has not been assigned a category.</p></section>;
  if (requiresCategory && categories.isPending) return <div className="flex justify-center py-6"><Spinner /></div>;
  if (requiresCategory && categories.isError) return <section className="py-7"><h2 className="text-xl font-semibold text-ink">{text(config.title) || "Products"}</h2><p role="alert" className="mt-3 text-sm text-err">This collection category could not be verified for this store.</p></section>;
  if (requiresCategory && !category) return <section className="py-7"><h2 className="text-xl font-semibold text-ink">{text(config.title) || "Products"}</h2><p role="status" className="mt-3 text-sm text-ink-dim">This collection category is not available in this store.</p></section>;
  if (products.isLoading) return <div className="flex justify-center py-6"><Spinner /></div>;
  if (products.isError) return <section className="py-7"><h2 className="text-xl font-semibold text-ink">{text(config.title) || "Products"}</h2><p role="alert" className="mt-3 text-sm text-err">Products in this collection are unavailable right now.</p></section>;
  const items = products.data?.items ?? [];
  return <section className="py-7"><h2 className="text-xl font-semibold text-ink">{text(config.title) || "Products"}</h2>{items.length ? <div className={`mt-4 grid gap-4 ${gridColumnClass(config.columns)}`}>{items.map((product) => <ProductCard key={product.id} p={product} shop={shop} />)}</div> : <p role="status" className="mt-3 text-sm text-ink-dim">No products are currently available in this collection.</p>}</section>;
}

function HeroModule({ config }: { config: Record<string, unknown> }) {
  const { t } = useI18n();
  const hero = heroPresentation(config);
  const [failedImage, setFailedImage] = useState("");
  const showImage = !!hero.image && failedImage !== hero.image;
  const button = hero.href && (hero.href.startsWith("/")
    ? <Link className="btn-primary mt-6 inline-flex" to={hero.href}>{hero.label || t("nav.shop")}</Link>
    : <a className="btn-primary mt-6 inline-flex" href={hero.href}>{hero.label || t("nav.shop")}</a>);
  return <section className={`my-5 overflow-hidden rounded-2xl border border-line bg-action-50 ${showImage ? "grid lg:grid-cols-2" : ""}`}>
    <div className="flex flex-col justify-center p-6 sm:p-10 lg:p-12">
      {hero.eyebrow && <p className="text-sm font-medium text-action-700">{hero.eyebrow}</p>}
      <h2 className="mt-2 max-w-2xl break-words text-3xl font-semibold leading-tight text-ink sm:text-4xl">{hero.title}</h2>
      {hero.subtitle && <p className="mt-4 max-w-xl whitespace-pre-wrap break-words text-base leading-7 text-ink-dim">{hero.subtitle}</p>}
      <div>{button}</div>
      {!!hero.image && !showImage && <p role="status" className="mt-3 text-sm text-ink-dim">{t("common.loadError")}</p>}
    </div>
    {showImage && <img src={hero.image} alt="" width={1600} height={1000} className="aspect-[8/5] h-full w-full object-cover" onError={() => setFailedImage(hero.image)} />}
  </section>;
}

function ModuleView({ module, shop }: { module: Module; shop: string }) {
  const config = module.config ?? {};
  if (module.type === "grid") return <ProductCollection shop={shop} config={config} />;
  if (module.type === "collection") return <ProductCollection shop={shop} config={config} requiresCategory />;
  if (module.type === "hero" || module.type === "image_banner") return <HeroModule config={config} />;
  if (module.type === "rich_text" || module.type === "about") return <section className="my-6 max-w-3xl"><h2 className="text-xl font-semibold text-ink">{text(config.title)}</h2><p className="mt-3 whitespace-pre-wrap break-words leading-7 text-ink-dim">{richTextBody(config)}</p></section>;
  if (module.type === "contact" || module.type === "policy_links") return <section className="my-6 flex flex-wrap gap-3 border-y border-line py-5"><span className="font-medium text-ink">{text(config.title) || "Store information"}</span>{text(config.contact_url) && <Link className="link-action" to={text(config.contact_url)}>Contact</Link>}{text(config.policy_url) && <Link className="link-action" to={text(config.policy_url)}>Policies</Link>}</section>;
  return null;
}

function StorefrontModules({ modules, shop }: { modules: Module[]; shop: string }) {
  return <>{modules.map((module) => <ModuleView key={module.id} module={module} shop={shop} />)}</>;
}

export function ConfiguredStorefront({ shop }: { shop: Shop }) {
  const { country } = useShopping();
  const { t, lang } = useI18n();
  const page = useQuery({ queryKey: ["storefront-page", shop.store_slug, country, lang], queryFn: () => req<PublishedPage>(`/v1/shop/storefront/pages/${encodeURIComponent(shop.store_slug)}`, { query: { shop: shop.store_slug, country } }), retry: false });
  if (page.isError) return page.error instanceof ShopApiError && page.error.status === 404 ? null : <Container className="pt-5"><div role="alert" className="rounded-xl border border-line p-4"><p>{t("common.loadError")}</p><button className="btn-outline mt-3" onClick={() => page.refetch()}>{t("common.retry")}</button></div></Container>;
  const modules = Array.isArray(page.data?.modules) ? page.data.modules.filter((module) => module.visibility?.enabled !== false) : [];
  if (!modules.length) return null;
  return <Container className="pt-5" data-storefront-revision={page.data?.variant_id || page.data?.revision}><StorefrontModules modules={modules} shop={shop.store_slug} /></Container>;
}

export function StorefrontPreviewFrame() {
  const meta = window.__MAP_STOREFRONT_PREVIEW__;
  const preview = useQuery({ queryKey: ["storefront-preview", meta?.token], queryFn: () => req<PublishedPage>(meta!.dataUrl), enabled: !!meta?.dataUrl, retry: false });
  if (!meta) return null;
  if (preview.isPending) return <Container className="py-12 text-sm text-ink-dim">Loading storefront preview…</Container>;
  if (preview.isError || !preview.data) return <Container className="py-12 text-sm text-err">This storefront preview is unavailable or has expired.</Container>;
  const modules = Array.isArray(preview.data.modules) ? preview.data.modules.filter((module) => module.visibility?.enabled !== false) : [];
  return <Container className="py-5" data-storefront-preview={meta.token} data-storefront-revision={preview.data.revision}><StorefrontModules modules={modules} shop={preview.data.shop_slug || ""} /></Container>;
}
