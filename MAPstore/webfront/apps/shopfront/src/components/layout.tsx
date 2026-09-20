import { variantText } from "@/lib/variant-text";
import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { SmartLink } from "@/router/SmartLink";
import { useI18n, type Lang } from "@/i18n";
import { checkoutPath } from "@/lib/cart-groups";
import { useCart } from "@/state/cart";
import { useUI } from "@/state/ui";
import { useCategories, useSubscribeNewsletter } from "@/api/hooks";
import { mockState } from "@/api/client";
import { cn } from "@/lib/cn";
import { money } from "@/lib/format";
import { categoryIcon, Container, Img } from "./ui";
import { DestinationPicker } from "./shopping";
import { Minus, Plus, X } from "lucide-react";

function BrandMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 40 40" className={cn("h-8 w-8", className)} aria-hidden="true">
      <rect x="1" y="1" width="38" height="38" rx="11" fill="#fff" stroke="#DCE5F1" />
      <path d="M8 29V11" fill="none" stroke="#2D6CDF" strokeWidth="6" strokeLinecap="round" />
      <path d="M8 11l12 12" fill="none" stroke="#EF6A5B" strokeWidth="6" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M20 23l12-12" fill="none" stroke="#F2B84B" strokeWidth="6" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M32 11v18" fill="none" stroke="#2FA36B" strokeWidth="6" strokeLinecap="round" />
    </svg>
  );
}

function Logo() {
  return (
    <SmartLink to="/" className="flex items-center gap-2">
      <BrandMark />
      <span className="font-sans text-lg font-semibold tracking-tight text-ink">
        MAP <span className="text-action-700">Shop</span>
      </span>
    </SmartLink>
  );
}

function SearchBox({ className, onSubmit }: { className?: string; onSubmit?: () => void }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { search } = useLocation();
  const [q, setQ] = useState(() => new URLSearchParams(search).get("q") || "");
  useEffect(() => { setQ(new URLSearchParams(search).get("q") || ""); }, [search]);
  return (
    <form
      className={cn("relative", className)}
      onSubmit={(e) => {
        e.preventDefault();
        navigate(`/search?q=${encodeURIComponent(q.trim())}`);
        onSubmit?.();
      }}
    >
      <input
        value={q}
        maxLength={128}
        onChange={(e) => setQ(e.target.value)}
        placeholder={t("common.searchPlaceholder")}
        className="input min-h-11 pe-12"
        aria-label={t("nav.search")}
      />
      <button type="submit" className="absolute right-2 top-1/2 -translate-y-1/2 text-action-600" aria-label={t("nav.search")}>
        <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2">
          <circle cx="11" cy="11" r="7" />
          <path d="M21 21l-4-4" strokeLinecap="round" />
        </svg>
      </button>
    </form>
  );
}

function MegaMenu() {
  const { t } = useI18n();
  const { data: cats } = useCategories();
  const [open, setOpen] = useState(false);
  const [activeId, setActiveId] = useState("");
  const menuRef = useRef<HTMLDivElement>(null);
  const { pathname } = useLocation();
  useEffect(() => { setOpen(false); }, [pathname]);
  const parents = (cats ?? []).filter((category) => !category.parent_id);
  const active = parents.find((category) => category.id === activeId) ?? parents[0];
  const children = (cats ?? []).filter((category) => category.parent_id === active?.id);
  return (
    <div ref={menuRef} className="relative" onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)} onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOpen(false); }} onKeyDown={e => { if (e.key === "Escape") { setOpen(false); menuRef.current?.querySelector("button")?.focus(); } }}>
      <button type="button" className="nav-link font-semibold" aria-expanded={open} aria-controls="market-departments" onClick={() => setOpen(v => !v)}>
        {t("nav.categories")}
        <svg viewBox="0 0 20 20" className="ml-1 h-3.5 w-3.5 fill-current">
          <path d="M5 7l5 5 5-5z" />
        </svg>
      </button>
      {open && (
        <div id="market-departments" className="absolute start-0 top-full z-50 grid h-[520px] w-[760px] max-w-[90vw] grid-cols-[280px_1fr] overflow-hidden rounded-2xl border border-line bg-white shadow-lift animate-fadeIn">
          <div className="overflow-y-auto border-r border-line bg-action-50/40 p-2">
            <div className="px-3 pb-2 pt-2 text-xs font-semibold uppercase tracking-widest text-ink-faint">{t("nav.categories")}</div>
            {parents.map((category) => (
              <SmartLink
                key={category.id}
                to={`/c/${category.slug || category.id}`}
                onMouseEnter={() => setActiveId(category.id)}
                onFocus={() => setActiveId(category.id)}
                className={cn("flex items-center justify-between rounded-xl px-3 py-2.5 text-sm", active?.id === category.id ? "bg-white font-medium text-action-700 shadow-sm" : "text-ink hover:bg-white/80")}
              >
                <span className="flex min-w-0 items-center gap-2"><span className="w-6 text-center text-base">{categoryIcon(category)}</span><span className="truncate">{category.name}</span></span>
                <span className="text-ink-faint">›</span>
              </SmartLink>
            ))}
          </div>
          <div className="overflow-y-auto p-6">
            {active && <>
              <div className="mb-5 flex items-center justify-between gap-4 border-b border-line pb-4">
                <SmartLink to={`/c/${active.slug || active.id}`} className="flex items-center gap-3 font-sans text-2xl font-semibold text-ink hover:text-action-700"><span>{categoryIcon(active)}</span>{active.name}</SmartLink>
                <SmartLink to={`/c/${active.slug || active.id}`} className="shrink-0 text-sm link-action">{t("common.viewAll")} →</SmartLink>
              </div>
              <div className="grid grid-cols-2 gap-2">
                {children.map((category) => <SmartLink key={category.id} to={`/c/${category.slug || category.id}`} className="rounded-xl border border-transparent px-3 py-3 text-sm text-ink-dim hover:border-action-100 hover:bg-action-50 hover:text-action-700">{category.name}</SmartLink>)}
              </div>
            </>}
          </div>
        </div>
      )}
    </div>
  );
}

function LanguageSwitcher({ className }: { className?: string }) {
  const { t, lang, setLang, langs } = useI18n();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  const changeLang = (l: Lang) => {
    setLang(l);
    qc.invalidateQueries();
  };

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [open]);

  const current = langs.find((l) => l.code === lang) || langs[0];

  return (
    <div className={cn("relative", className)} ref={ref}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex items-center gap-1.5 rounded-full border border-line px-3 py-1.5 text-xs font-medium text-ink-dim hover:border-action-300 hover:text-action-700"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={t("nav.language")}
      >
        <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2">
          <circle cx="12" cy="12" r="9" />
          <path d="M3 12h18M12 3c2.6 2.7 2.6 15.3 0 18M12 3c-2.6 2.7-2.6 15.3 0 18" strokeLinecap="round" />
        </svg>
        <span className="hidden sm:inline">{current.name}</span>
        <span className="sm:hidden">{lang.split("-")[0].toUpperCase()}</span>
        <svg viewBox="0 0 24 24" className="h-3 w-3 opacity-60" fill="none" stroke="currentColor" strokeWidth="2">
          <path d="M6 9l6 6 6-6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
      {open && (
        <div
          role="listbox"
          className="absolute right-0 z-50 mt-2 max-h-80 w-52 overflow-auto rounded-2xl border border-line bg-white p-1 shadow-lift"
        >
          {langs.map((l) => (
            <button
              key={l.code}
              role="option"
              aria-selected={l.code === lang}
              onClick={() => {
                changeLang(l.code);
                setOpen(false);
              }}
              className={cn(
                "flex w-full items-center justify-between rounded-xl px-3 py-2 text-left text-sm",
                l.code === lang ? "bg-action-50 font-medium text-action-700" : "text-ink hover:bg-action-50",
              )}
            >
              <span>{l.name}</span>
              {l.code === lang && (
                <svg viewBox="0 0 24 24" className="h-4 w-4 text-action-600" fill="none" stroke="currentColor" strokeWidth="2.5">
                  <path d="M5 13l4 4L19 7" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              )}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function HeaderActions() {
  const { t } = useI18n();
  const { count } = useCart();
  const { openCart } = useUI();
  const [bump, setBump] = useState(false);
  const prevCount = useRef(count);
  useEffect(() => {
    if (count > prevCount.current) {
      setBump(true);
      const id = setTimeout(() => setBump(false), 520);
      prevCount.current = count;
      return () => clearTimeout(id);
    }
    prevCount.current = count;
  }, [count]);
  return (
    <div className="flex items-center gap-2 sm:gap-3">
      <LanguageSwitcher />
      <SmartLink to="/wishlist" className="hidden min-h-11 items-center px-2 text-sm sm:flex" aria-label={t("wishlist.title")}>♡</SmartLink>
      <SmartLink to="/account" className="hidden p-2 text-ink hover:text-action-700 sm:block" aria-label={t("nav.account")}>
        <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2">
          <circle cx="12" cy="8" r="4" />
          <path d="M4 20c0-4 4-6 8-6s8 2 8 6" strokeLinecap="round" />
        </svg>
      </SmartLink>
      <button onClick={openCart} className="relative p-2 text-ink hover:text-action-700" aria-label={t("nav.cart")} aria-controls="cart-drawer">
        <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2">
          <path d="M6 6h15l-1.5 9h-12z" strokeLinejoin="round" />
          <circle cx="9" cy="20" r="1.4" />
          <circle cx="18" cy="20" r="1.4" />
          <path d="M6 6L5 3H2" strokeLinecap="round" />
        </svg>
        {count > 0 && (
          <span className={cn("absolute -right-0.5 -top-0.5 flex h-5 min-w-5 items-center justify-center rounded-full bg-action-600 px-1 text-[11px] font-semibold text-white", bump && "cart-bump")}>
            {count}
          </span>
        )}
      </button>
    </div>
  );
}

function MobileNav({ onClose }: { onClose: () => void }) {
  const dialogRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const keydown = (event: KeyboardEvent) => {
      if (event.key === "Escape") { onClose(); return; }
      if (event.key !== "Tab") return;
      const controls = Array.from(dialogRef.current?.querySelectorAll<HTMLElement>("a[href],button:not([disabled]),input,select:not([disabled])") ?? []).filter(el => el.getClientRects().length);
      const first = controls[0], last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    };
    document.addEventListener("keydown", keydown);
    return () => { document.body.style.overflow = overflow; document.removeEventListener("keydown", keydown); previous?.focus(); };
  }, [onClose]);
  const { t } = useI18n();
  const { data: cats } = useCategories();
  const links = [
    { to: "/", label: t("nav.home") },
    { to: "/shop", label: t("nav.shop") },
    { to: "/sale", label: t("sale.title") },
    { to: "/wishlist", label: t("wishlist.title") },
    { to: "/orders", label: t("account.orders") },
    { to: "/account", label: t("nav.account") },
    { to: "/faq", label: t("nav.faq") },
    { to: "/contact", label: t("nav.contact") },
  ];
  return (
    <div className="fixed inset-0 z-50 flex" role="dialog" aria-modal="true" aria-label={t("nav.menu")}>
      <div className="absolute inset-0 bg-ink/40" onClick={onClose} />
      <div ref={dialogRef} className="relative h-full w-[82%] max-w-sm overflow-y-auto bg-white p-5 shadow-lift animate-slideUp">
        <div className="mb-4 flex items-center justify-between">
          <Logo />
          <button onClick={onClose} autoFocus className="rounded-full p-2 text-ink hover:bg-action-50" aria-label={t("common.close")}>
            ✕
          </button>
        </div>
        <SearchBox className="mb-4" onSubmit={onClose} />
        <nav className="flex flex-col gap-1" aria-label={t("nav.primary")}>
          {links.map((l) => (
            <SmartLink key={l.to} to={l.to} onClick={onClose} className="rounded-xl px-3 py-2.5 text-ink hover:bg-action-50">
              {l.label}
            </SmartLink>
          ))}
        </nav>
        <div className="mt-5">
          <p className="eyebrow mb-2">{t("nav.categories")}</p>
          <div className="flex flex-col gap-1">
            {(cats ?? []).filter(c => !c.parent_id).map((c) => (
              <SmartLink key={c.id} to={`/c/${c.slug || c.id}`} onClick={onClose} className="px-3 py-2 text-sm text-ink-dim hover:text-action-700">
                {c.name}
              </SmartLink>
            ))}
          </div>
        </div>
        <div className="mt-5 border-t border-line pt-4">
          <p className="eyebrow mb-2">{t("nav.language")}</p>
          <LanguageSwitcher className="w-full" />
        </div>
      </div>
    </div>
  );
}

export function Header() {
  const { t } = useI18n();
  const [mobile, setMobile] = useState(false);
  const [elevated, setElevated] = useState(false);
  useEffect(() => {
    const onScroll = () => setElevated(window.scrollY > 8);
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);
  const navLinks = [
    { to: "/shops", label: t("market.merchants") },
    { to: "/shop?sort=new", label: t("shop.sortNew") },
    { to: "/sale", label: t("sale.title") },
    { to: "/shop?sort=rating", label: t("shop.sortRating") },
    { to: "/compare", label: t("compare.title") },
    { to: "/wishlist", label: t("wishlist.title") },
    { to: "/orders", label: t("account.orders") },
  ];
  return (
    <header className={cn("sticky top-0 z-40 border-b border-line bg-white", elevated && "header-elevated")}>
      <Container className="flex flex-wrap items-center gap-3 py-3">
        <button className="min-h-11 min-w-11 text-ink lg:hidden" onClick={() => setMobile(true)} aria-label={t("nav.menu")}>☰</button>
        <Logo />
        <div className="order-3 w-full lg:order-none lg:flex-1"><SearchBox /></div>
        <div className="ms-auto"><HeaderActions /></div>
      </Container>
      <div className="border-t border-line bg-surface-50">
        <Container className="flex flex-wrap items-center gap-x-4">
          <div className="hidden shrink-0 lg:block"><MegaMenu /></div>
          <nav className="flex min-w-0 flex-1 items-center overflow-x-auto" aria-label={t("nav.primary")}>
            {navLinks.map(l => <SmartLink key={l.to} to={l.to} className="nav-link">{l.label}</SmartLink>)}
          </nav>
          <div className="py-1"><DestinationPicker /></div>
        </Container>
      </div>
      {mobile && <MobileNav onClose={() => setMobile(false)} />}

    </header>
  );
}

export function CartDrawer({ fallbackFocusRef }: { fallbackFocusRef?: RefObject<HTMLElement | null> }) {
  const { t } = useI18n();
  const { items, groups, notice, clearNotice, setQty, remove } = useCart();
  const { cartOpen, setCartOpen } = useUI();
  const navigate = useNavigate();
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const previousFocus = useRef<HTMLElement | null>(null);
  const restoreFocus = () => {
    const trigger = previousFocus.current;
    if (trigger?.isConnected && !trigger.hasAttribute("disabled") && trigger.getAttribute("aria-hidden") !== "true") {
      trigger.focus();
      if (document.activeElement === trigger) return;
    }
    const fallback = fallbackFocusRef?.current;
    if (fallback?.isConnected) fallback.focus();
  };
  useEffect(() => {
    if (!cartOpen) return;
    previousFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    window.requestAnimationFrame(() => closeRef.current?.focus());
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setCartOpen(false);
        return;
      }
      if (event.key !== "Tab" || !panelRef.current) return;
      const focusable = Array.from(panelRef.current.querySelectorAll<HTMLElement>("a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])"))
        .filter((element) => !element.hasAttribute("hidden") && element.getAttribute("aria-hidden") !== "true");
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
      restoreFocus();
      previousFocus.current = null;
    };
  }, [cartOpen, fallbackFocusRef, setCartOpen]);
  if (!cartOpen) return null;
  return (
    <div id="cart-drawer" className="cart-drawer-shell fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-labelledby="cart-drawer-title" data-cart-drawer>
      <div className="cart-drawer-scrim absolute inset-0" data-cart-drawer-backdrop onClick={() => setCartOpen(false)} />
      <div ref={panelRef} className="cart-drawer-panel cart-drawer-enter relative flex h-full w-[92%] max-w-md flex-col bg-white">
        <div className="cart-drawer-header flex items-center justify-between border-b border-line p-5">
          <h3 id="cart-drawer-title" className="font-sans text-xl text-ink">{t("cart.title")}</h3>
          <button ref={closeRef} type="button" onClick={() => setCartOpen(false)} className="flex h-11 w-11 items-center justify-center rounded-full text-ink-dim hover:bg-action-50" aria-label={t("common.close")} data-cart-drawer-close="true">
            <X className="h-5 w-5" aria-hidden="true" />
          </button>
        </div>
        <div className="cart-drawer-content flex-1 overflow-y-auto p-5">
          {notice && (
            <div className="mb-4 flex items-start justify-between gap-3 rounded-xl border border-err/30 bg-err/10 p-3 text-sm text-err" role="alert">
              <span>{t(notice)}</span>
              <button type="button" className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full" onClick={clearNotice} aria-label={t("common.close")}><X className="h-4 w-4" aria-hidden="true" /></button>
            </div>
          )}
          {items.length === 0 ? (
            <p className="py-12 text-center text-ink-dim">{t("cart.empty")}</p>
          ) : (
            <div className="cart-drawer-groups space-y-6">
              <p className="text-sm text-ink-dim">{t("cart.groupHint")}</p>
              {groups.map(group => <section key={group.key} className="cart-drawer-group border-b border-line pb-5">
              <h4 className="cart-drawer-group-title mb-3 font-semibold">{t("cart.groupLabel", { seller: group.shop || t("cart.platformStore"), currency: group.currency })}</h4>
              <ul className="flex flex-col gap-4">
              {group.items.map((i) => (
                <li key={i.id} className="cart-drawer-item flex gap-3">
                  <div className="h-20 w-20 shrink-0 overflow-hidden rounded-xl bg-action-50">
                    {i.image_url ? <Img src={i.image_url} alt={i.name} className="h-full w-full" /> : null}
                  </div>
                  <div className="flex flex-1 flex-col">
                    <p className="line-clamp-2 text-sm font-medium text-ink">{i.name}</p>
                    <p className="text-xs text-ink-faint">{variantText(i.variant_label, t)}</p>
                    <p className="text-sm text-action-700">{money(i.price_cents, i.currency)}</p>
                    <div className="mt-auto flex items-center gap-2">
                      <button type="button" aria-label={t("product.qtyDec")} disabled={i.qty <= 1} className="flex h-11 min-w-11 w-11 items-center justify-center rounded-full border border-line disabled:cursor-not-allowed disabled:opacity-40" onClick={() => setQty(i.id, i.qty - 1)}>
                        <Minus className="h-4 w-4" aria-hidden="true" />
                      </button>
                      <span className="w-6 text-center text-sm" aria-live="polite">{i.qty}</span>
                      <button type="button" aria-label={t("product.qtyInc")} disabled={i.qty >= 99} className="flex h-11 min-w-11 w-11 items-center justify-center rounded-full border border-line" onClick={() => setQty(i.id, i.qty + 1)}>
                        <Plus className="h-4 w-4" aria-hidden="true" />
                      </button>
                      <button type="button" aria-label={t("cart.removeItem", { name: i.name })} className="ml-auto min-h-11 min-w-11 px-2 text-xs text-ink-faint hover:text-err" onClick={() => remove(i.id)}>
                        {t("cart.remove")}
                      </button>
                    </div>
                  </div>
                </li>
              ))}
            </ul>
              <div className="my-3 flex justify-between gap-3 text-sm"><span>{t("cart.subtotal")}</span><strong>{money(group.subtotalCents, group.currency)}</strong></div>
              <button type="button" className="cart-drawer-group-cta btn-outline w-full" onClick={() => { setCartOpen(false); navigate(checkoutPath(group.shop, group.currency)); }}>{t("cart.checkoutGroup")}</button>
              </section>)}
            </div>
          )}
        </div>
        {items.length > 0 && (
          <div className="cart-drawer-footer border-t border-line p-5">
            <button
              className="cart-drawer-primary btn-primary w-full"
              onClick={() => {
                setCartOpen(false);
                navigate("/cart");
              }}
            >
              {t("cart.reviewGroups")}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * 「演示数据」角标：请求回落本地 mock 时，固定在左下角提示，
 * 让用户知道当前展示的是 mock 目录而非真实后端数据。
 */
export function MockBadge() {
  const { t } = useI18n();
  const [on, setOn] = useState(mockState.active);
  useEffect(() => mockState.subscribe(() => setOn(mockState.active)), []);
  if (!on) return null;
  return (
    <div className="fixed bottom-4 left-4 z-50 flex items-center gap-1.5 rounded-full border border-action-200 bg-white/95 px-3 py-1.5 text-xs font-medium text-action-700 shadow-soft">
      <span className="h-2 w-2 rounded-full bg-success" aria-hidden="true" />
      {t("common.demoData")}
    </div>
  );
}

export function Footer() {
  const { t } = useI18n();
  const subscribe = useSubscribeNewsletter();
  const [email, setEmail] = useState("");
  const cols = [
    {
      title: t("nav.shop"),
      links: [
        { label: t("nav.shop"), to: "/shop" },
        { label: t("sale.title"), to: "/sale" },
        { label: t("kits.title"), to: "/kits" },
        { label: t("wishlist.title"), to: "/wishlist" },
        { label: t("coverage.title"), to: "/coverage" },
      ],
    },
    {
      title: t("nav.about"),
      links: [
        { label: t("nav.about"), to: "/about" },
        { label: t("nav.blog"), to: "/journal" },
        { label: t("tutorials.title"), to: "/tutorials" },
        { label: t("refer.title"), to: "/refer" },
        { label: t("reviews.title"), to: "/reviews" },
      ],
    },
    {
      title: t("nav.contact"),
      links: [
        { label: t("nav.contact"), to: "/contact" },
        { label: t("faq.title"), to: "/faq" },
        { label: t("policy.shipping"), to: "/policy/shipping" },
        { label: t("policy.returns"), to: "/policy/returns" },
        { label: t("policy.terms"), to: "/policy/terms" },
        { label: t("policy.privacy"), to: "/policy/privacy" },
      ],
    },
  ];
  return (
    <footer className="mt-20 border-t border-line bg-white">
      <Container className="grid gap-10 py-14 md:grid-cols-[1.4fr_1fr_1fr_1fr]">
        <div>
          <Logo />
          <p className="mt-4 max-w-xs text-sm text-ink-dim">
            MAP Shop · {t("home.heroSub").slice(0, 60)}…
          </p>
          <form
            className="mt-5 flex max-w-xs gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (!email.trim()) return;
              subscribe.mutate(email.trim(), {
                onSuccess: () => setEmail(""),
              });
            }}
          >
            <input className="input" type="email" required aria-label={t("newsletter.placeholder")} placeholder={t("newsletter.placeholder")} value={email} onChange={(e) => setEmail(e.target.value)} />
            <button className="btn-primary shrink-0 disabled:opacity-60" disabled={subscribe.isPending} type="submit">→</button>
          </form>
          {subscribe.isSuccess && <p className="mt-2 text-xs text-success">✓ {t("newsletter.success")}</p>}
          {subscribe.isError && <p className="mt-2 text-xs text-coral">{(subscribe.error as Error).message}</p>}
        </div>
        {cols.map((c) => (
          <div key={c.title}>
            <p className="mb-3 font-sans text-sm font-semibold text-ink">{c.title}</p>
            <ul className="flex flex-col gap-2 text-sm text-ink-dim">
              {c.links.map((l) => (
                <li key={l.to}>
                  <SmartLink to={l.to} className="hover:text-action-700">
                    {l.label}
                  </SmartLink>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </Container>
      <div className="border-t border-line">
        <Container className="flex flex-col items-center justify-between gap-2 py-5 text-xs text-ink-faint sm:flex-row">
          <span>{t("footer.copyright", { year: new Date().getFullYear(), trust: t("home.heroTrust") })}</span>
          <span className="flex gap-4">
            <SmartLink to="/email-preferences" className="hover:text-action-700">{t("emailPrefs.footerLink")}</SmartLink>
            <SmartLink to="/policy/terms" className="hover:text-action-700">{t("policy.terms")}</SmartLink>
            <SmartLink to="/policy/privacy" className="hover:text-action-700">{t("policy.privacy")}</SmartLink>
          </span>
        </Container>
      </div>
    </footer>
  );
}
