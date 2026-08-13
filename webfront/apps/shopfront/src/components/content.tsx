// 平台内容渲染：顶部公告条 / 首页 banner 轮播 / CMS 落地页
import { useParams } from "react-router-dom";
import { useI18n } from "@/i18n";
import { useContent } from "@/api/hooks";
import { SmartLink } from "@/router/SmartLink";
import { Container } from "@/components/ui";

/** 顶部公告条：只取一条（sort_order 最小），整条可点击 */
export function AnnouncementBar() {
  const { data } = useContent("announcement");
  const item = data?.[0];
  if (!item?.title) return null;
  const inner = (
    <span className="text-sm font-medium">{item.title}</span>
  );
  if (item.link_url && !item.link_url.startsWith("/")) {
    return (
      <div className="bg-cobalt-700 px-4 py-1.5 text-center text-white">
        <a href={item.link_url} className="hover:underline">{inner}</a>
      </div>
    );
  }
  return (
    <div className="bg-cobalt-700 px-4 py-1.5 text-center text-white">
      {item.link_url ? (
        <SmartLink to={item.link_url} className="hover:underline">{inner}</SmartLink>
      ) : inner}
    </div>
  );
}

/** 首页 banner 轮播：CSS scroll-snap 横向滚动（无第三方依赖） */
export function BannerCarousel() {
  const { data } = useContent("banner");
  const banners = (data ?? []).filter((b) => b.image_url);
  if (banners.length === 0) return null;
  return (
    <Container className="py-4">
      <div className="flex snap-x snap-mandatory gap-3 overflow-x-auto pb-1">
        {banners.map((b) => {
          const tile = (
            <>
              <img src={b.image_url} alt={b.title || b.handle}
                className="h-44 w-full rounded-2xl bg-cobalt-50 object-cover" loading="lazy" />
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
  const { data, isLoading } = useContent("cms_page");
  const page = (data ?? []).find((p) => p.handle === handle);
  const paragraphs = (page?.body ?? "").split(/\n\s*\n/).filter(Boolean);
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
      <h1 className="font-serif text-3xl text-ink">{page.title}</h1>
      <div className="mt-6 max-w-3xl space-y-4 leading-relaxed text-ink-dim">
        {paragraphs.map((p, i) => <p key={i}>{p}</p>)}
      </div>
    </Container>
  );
}
