import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { req, shopApi, ShopApiError } from "@/api/client";
import type { BlogPost } from "@/api/types";
import { BlogProductShelf } from "@/components/blog-product-shelf";
import { Container, Spinner } from "@/components/ui";
import { useI18n } from "@/i18n";
import { journalPageOffset, shopJournalPath } from "@/lib/shop-journal";
import { useSeo } from "@/seo/useSeo";

function JournalList({ shop }: { shop: string }) {
  const { t, lang } = useI18n();
  const zh = lang.startsWith("zh");
  const [params, setParams] = useSearchParams();
  const offset = journalPageOffset(params.get("page"));
  const posts = useQuery({
    queryKey: ["merchant-journal", shop, lang, offset],
    queryFn: () => req<{ posts: BlogPost[]; total: number }>("/v1/shop/blog", { query: { shop, offset, limit: 12 } }),
    retry: false,
  });
  if (posts.isPending) return <div className="py-12" role="status"><Spinner /></div>;
  if (posts.isError) return <div className="py-10" role="alert"><p>{t("common.loadError")}</p><button className="btn-outline mt-3" onClick={() => posts.refetch()}>{t("common.retry")}</button></div>;
  const move = (next: number) => { const query = new URLSearchParams(params); query.set("page", String(next)); setParams(query); };
  return <>
    {!posts.data.posts.length ? <p className="py-12 text-ink-dim">{t("blog.empty")}</p>
      : <div className="mt-8 grid gap-6 sm:grid-cols-2 lg:grid-cols-3" data-journal-shop={shop}>
        {posts.data.posts.map(post => <Link key={post.id} to={shopJournalPath(shop, post.slug)} className="overflow-hidden rounded-xl border border-line bg-white">
          {post.cover_url && <img src={post.cover_url} alt="" loading="lazy" className="aspect-[16/10] w-full object-cover" />}
          <div className="p-5"><h2 className="text-xl font-semibold text-ink">{post.title}</h2>
            {post.excerpt && <p className="mt-3 line-clamp-3 text-sm leading-6 text-ink-dim">{post.excerpt}</p>}
            {post.author && <p className="mt-4 text-xs text-ink-dim">{t("blog.publishedBy", { author: post.author })}</p>}
          </div>
        </Link>)}
      </div>}
    {(offset > 0 || posts.data.total > 12) && <nav className="mt-8 flex items-center gap-4" aria-label={zh ? "文章分页" : "Article pages"}>
      <button className="btn-outline disabled:opacity-40" disabled={offset === 0} onClick={() => move(offset / 12)}>{zh ? "上一页" : "Previous"}</button>
      <span className="text-sm text-ink-dim">{offset / 12 + 1}</span>
      <button className="btn-outline disabled:opacity-40" disabled={offset + 12 >= posts.data.total} onClick={() => move(offset / 12 + 2)}>{zh ? "下一页" : "Next"}</button>
    </nav>}
  </>;
}

function JournalArticle({ shop, article }: { shop: string; article: string }) {
  const { t, lang } = useI18n();
  const post = useQuery({
    queryKey: ["merchant-journal-article", shop, article, lang],
    queryFn: () => req<BlogPost>(`/v1/shop/blog/${encodeURIComponent(article)}`, { query: { shop } }),
    retry: false, refetchOnWindowFocus: true,
  });
  useSeo({ title: post.data?.title || t("blog.title"), description: post.data?.excerpt, type: "article" });
  if (post.isPending) return <div className="py-12" role="status"><Spinner /></div>;
  if (post.isError) return <div className="py-10" role="alert"><p>{post.error instanceof ShopApiError && post.error.status === 404 ? t("content.notFound") : t("common.loadError")}</p><button className="btn-outline mt-3" onClick={() => post.refetch()}>{t("common.retry")}</button></div>;
  return <article className="mt-8 max-w-3xl" data-journal-shop={shop} data-journal-article={article}>
    <h2 className="text-3xl font-semibold text-ink">{post.data.title}</h2>
    {post.data.author && <p className="mt-3 text-sm text-ink-dim">{t("blog.publishedBy", { author: post.data.author })}</p>}
    {post.data.cover_url && <img src={post.data.cover_url} alt="" className="mt-6 aspect-[16/9] w-full rounded-xl object-cover" />}
    <p className="mt-6 whitespace-pre-wrap break-words leading-8 text-ink-dim">{post.data.body || post.data.excerpt || t("blog.empty")}</p>
    <BlogProductShelf key={`${shop}:${article}`} slug={article} shop={shop} />
  </article>;
}

export function ShopJournalPage() {
  const { slug = "", article } = useParams();
  const { t, lang } = useI18n();
  const merchant = useQuery({ queryKey: ["shop", slug, lang], queryFn: () => shopApi.getShop(slug), enabled: !!slug, retry: false });
  return <Container className="py-10 sm:py-14">
    <Link className="link-action text-sm" to={`/shop/${encodeURIComponent(slug)}`}>{merchant.data?.store_name || t("market.merchants")}</Link>
    <h1 className="mt-4 text-3xl font-semibold text-ink">{t("blog.title")}</h1>
    {article && <Link className="link-action mt-4 inline-block text-sm" to={shopJournalPath(slug)}>{t("blog.title")}</Link>}
    {merchant.isPending ? <div className="py-12" role="status"><Spinner /></div>
      : merchant.isError ? <div className="py-10" role="alert"><p>{t("shop.notFound")}</p><button className="btn-outline mt-3" onClick={() => merchant.refetch()}>{t("common.retry")}</button></div>
        : article ? <JournalArticle key={`${slug}:${article}`} shop={slug} article={article} /> : <JournalList key={slug} shop={slug} />}
  </Container>;
}
