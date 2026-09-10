import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { req } from "@/api/client";
import { useProducts } from "@/api/hooks";
import { Container, ProductCard, Spinner } from "@/components/ui";
import type { Shop } from "@/api/types";

type Module = { id: string; type: string; config?: Record<string, unknown>; visibility?: { enabled?: boolean; countries?: string[] } };
type PublishedPage = { modules?: Module[]; revision?: number; shop_slug?: string };

declare global {
  interface Window {
    __MAP_STOREFRONT_PREVIEW__?: { token: string; dataUrl: string };
  }
}

function text(value: unknown) { return typeof value === "string" ? value : ""; }

function ProductCollection({ shop, config }: { shop: string; config: Record<string, unknown> }) {
  const { data, isLoading } = useProducts({ shop, q: text(config.query) || undefined, limit: Number(config.limit) || 8 }, !!shop);
  if (!shop) return <section className="py-7 text-sm text-ink-dim">This preview has no public shop binding for its product collection.</section>;
  if (isLoading) return <div className="flex justify-center py-6"><Spinner /></div>;
  return <section className="py-7"><h2 className="text-xl font-semibold text-ink">{text(config.title) || "Products"}</h2><div className="mt-4 grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">{(data?.items ?? []).map((product) => <ProductCard key={product.id} p={product} shop={shop} />)}</div></section>;
}

function ModuleView({ module, shop }: { module: Module; shop: string }) {
  const config = module.config ?? {};
  if (module.type === "grid" || module.type === "collection") return <ProductCollection shop={shop} config={config} />;
  if (module.type === "hero" || module.type === "image_banner") return <section className="my-5 overflow-hidden rounded-2xl bg-action-50 p-6 sm:p-10">{text(config.eyebrow) && <p className="text-sm font-medium text-action-700">{text(config.eyebrow)}</p>}<h2 className="mt-2 max-w-2xl text-3xl font-semibold text-ink">{text(config.title)}</h2>{text(config.body) && <p className="mt-3 max-w-xl text-sm text-ink-dim">{text(config.body)}</p>}{text(config.link_url) && <Link className="btn-primary mt-5 inline-flex" to={text(config.link_url)}>{text(config.link_label) || "Explore"}</Link>}</section>;
  if (module.type === "rich_text" || module.type === "about") return <section className="my-6 max-w-3xl"><h2 className="text-xl font-semibold text-ink">{text(config.title)}</h2><p className="mt-3 whitespace-pre-wrap leading-7 text-ink-dim">{text(config.body)}</p></section>;
  if (module.type === "contact" || module.type === "policy_links") return <section className="my-6 flex flex-wrap gap-3 border-y border-line py-5"><span className="font-medium text-ink">{text(config.title) || "Store information"}</span>{text(config.contact_url) && <Link className="link-action" to={text(config.contact_url)}>Contact</Link>}{text(config.policy_url) && <Link className="link-action" to={text(config.policy_url)}>Policies</Link>}</section>;
  return null;
}

function StorefrontModules({ modules, shop }: { modules: Module[]; shop: string }) {
  return <>{modules.map((module) => <ModuleView key={module.id} module={module} shop={shop} />)}</>;
}

export function ConfiguredStorefront({ shop }: { shop: Shop }) {
  const page = useQuery({ queryKey: ["storefront-page", shop.store_slug], queryFn: () => req<PublishedPage>(`/v1/shop/storefront/pages/${encodeURIComponent(shop.store_slug)}`, { query: { shop: shop.store_slug } }), retry: false });
  const modules = Array.isArray(page.data?.modules) ? page.data.modules.filter((module) => module.visibility?.enabled !== false) : [];
  if (!modules.length) return null;
  return <Container className="pt-5" data-storefront-revision={page.data?.revision}><StorefrontModules modules={modules} shop={shop.store_slug} /></Container>;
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
