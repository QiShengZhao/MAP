import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { req, shopApi, ShopApiError } from "@/api/client";
import { Container, Spinner } from "@/components/ui";
import { useI18n } from "@/i18n";
import { publishedPolicySections, type ShopPolicySnapshot } from "@/lib/shop-policy";
import { useSeo } from "@/seo/useSeo";
import { useShopping } from "@/state/shopping";

export function ShopPolicyPage() {
  const { slug = "" } = useParams();
  const { t, lang } = useI18n();
  const { country } = useShopping();
  const merchant = useQuery({
    queryKey: ["shop", slug, lang], queryFn: () => shopApi.getShop(slug),
    enabled: !!slug, retry: false, refetchOnWindowFocus: true,
  });
  const policy = useQuery({
    queryKey: ["shop-policy", slug, "returns", country, lang],
    queryFn: () => req<ShopPolicySnapshot>("/v1/shop/storefront/pages/returns", { query: { shop: slug, country } }),
    enabled: !!slug && merchant.isSuccess, retry: false, refetchOnWindowFocus: true,
  });
  useSeo({ title: `${t("policy.returns")}${merchant.data ? ` · ${merchant.data.store_name}` : ""}` });
  const sections = policy.data ? publishedPolicySections(policy.data, country) : [];
  const missing = policy.error instanceof ShopApiError && policy.error.status === 404;
  return <Container className="py-10 sm:py-14">
    <Link className="link-action text-sm" to={`/shop/${encodeURIComponent(slug)}`}>{merchant.data?.store_name || t("market.merchants")}</Link>
    <h1 className="mt-4 text-3xl font-semibold text-ink">{t("policy.returns")}</h1>
    <p className="mt-3 max-w-3xl text-sm text-ink-dim">{t("policy.merchantNotice")}</p>
    <p className="mt-2 text-sm text-ink-dim">{country
      ? `${t("checkout.country")}: ${country}`
      : t("policy.noDestination")}</p>
    {merchant.isPending || (merchant.isSuccess && policy.isPending)
      ? <div className="py-10" role="status" aria-label={t("policy.returns")}><Spinner /></div>
      : merchant.isError
        ? <div className="mt-8" role="alert"><p>{t("shop.notFound")}</p><button className="btn-outline mt-3" onClick={() => merchant.refetch()}>{t("common.retry")}</button></div>
        : policy.isError && !missing
          ? <div className="mt-8" role="alert"><p>{t("common.loadError")}</p><button className="btn-outline mt-3" onClick={() => policy.refetch()}>{t("common.retry")}</button></div>
          : missing || !sections.length
            ? <p className="mt-8 rounded-xl border border-line p-6 text-ink-dim" role="status">{t("policy.noPublishedText")}</p>
            : <article className="mt-8 max-w-3xl space-y-8" data-policy-release={policy.data?.variant_id} data-policy-shop={slug}>
              {sections.map(section => <section key={section.key}>
                {section.title && <h2 className="text-xl font-semibold text-ink">{section.title}</h2>}
                <p className="mt-3 whitespace-pre-wrap break-words leading-8 text-ink-dim">{section.body}</p>
              </section>)}
            </article>}
    <Link className="link-action mt-10 inline-block text-sm" to="/policy/terms">{t("policy.terms")}</Link>
  </Container>;
}
