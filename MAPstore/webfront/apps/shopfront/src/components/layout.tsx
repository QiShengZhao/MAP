import { CartGroupHeading, CartLines } from "./cart-lines";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { NavLink, useHref, useLocation, useNavigate } from "react-router-dom";
import { SmartLink } from "@/router/SmartLink";
import { useI18n, type Lang } from "@/i18n";
import { checkoutPath } from "@/lib/cart-groups";
import { useCart } from "@/state/cart";
import { useUI } from "@/state/ui";
import { useCategories, useSubscribeNewsletter } from "@/api/hooks";
import { mockState } from "@/api/client";
import { cn } from "@/lib/cn";
import { money } from "@/lib/format";
import { Container } from "./ui";
import { DepartmentIcon } from "./DepartmentIcon";
import { DestinationPicker } from "./shopping";
import { ChevronDown, Globe2, Heart, Home, LayoutGrid, Menu, ArrowRight, Search, ShoppingCart, UserRound, X } from "lucide-react";
import { isolateDialog, tabStops, useStickyOffsets } from "./accessibility";
import "@/styles/navigation.css";
import "@/styles/accessibility.css";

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
    <SmartLink to="/" className="shop-logo flex items-center gap-2" aria-label="MAP Shop">
      <BrandMark />
      <span className="font-sans text-lg font-semibold tracking-tight text-ink">
        MAP <span className="text-action-700">Shop</span>
      </span>
    </SmartLink>
  );
}

export function SearchBox() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { pathname, search } = useLocation();
  const searchPath = useHref("/search");
  const activeQuery = pathname === "/search" ? new URLSearchParams(search).get("q") ?? "" : "";
  const [q, setQ] = useState(activeQuery);
  useEffect(() => { setQ(activeQuery); }, [activeQuery, pathname]);
  return (
    <form
      id="catalog-search"
      className="shop-header-search"
      role="search"
      onSubmit={(e) => {
        e.preventDefault();
        // A filter change can already be in browser history while React Router
        // still renders the last results. Do not resurrect cleared conditions.
        const currentSearch = window.location.pathname === searchPath ? window.location.search : search;
        const params = new URLSearchParams(pathname === "/search" ? currentSearch : "");
        params.set("q", q.trim());
        params.delete("page");
        params.delete("shop");
        setQ(q.trim());
        // Release the on-screen keyboard before presenting the result list.
        e.currentTarget.querySelector("input")?.blur();
        navigate({ pathname: "/search", search: params.toString() });
      }}
    >
      <label className="sr-only" htmlFor="shop-search-query">{t("nav.search")}</label>
      <input
        id="shop-search-query"
        name="q"
        type="search"
        value={q}
        maxLength={128}
        onChange={(e) => setQ(e.target.value)}
        placeholder={t("common.searchPlaceholder")}
      />
      <button type="submit" aria-label={t("nav.search")}>
        <Search size={19} aria-hidden="true" />
        <span>{t("nav.search")}</span>
      </button>
    </form>
  );
}

function MegaMenu() {
  const { t } = useI18n();
  const { data: cats, isLoading, isError, refetch } = useCategories();
  const [open, setOpen] = useState(false);
  const [activeId, setActiveId] = useState("");
  const menuRef = useRef<HTMLDivElement>(null);
  const enterList = useRef(false);
  const focusFirstDepartment = () => menuRef.current?.querySelector<HTMLElement>("#market-departments :is(a, button)")?.focus();
  const { key } = useLocation();
  useEffect(() => { setOpen(false); }, [key]);
  useLayoutEffect(() => {
    if (!open) enterList.current = false;
    if (!open || isLoading || !enterList.current) return;
    focusFirstDepartment();
    enterList.current = false;
  }, [open, isLoading]);
  const parents = (cats ?? []).filter((category) => !category.parent_id);
  const active = parents.find((category) => category.id === activeId) ?? parents[0];
  const children = (cats ?? []).filter((category) => category.parent_id === active?.id);
  return (
    <div ref={menuRef} className="relative"
      onPointerEnter={e => { if (e.pointerType === "mouse") setOpen(true); }}
      onPointerLeave={e => {
        if (e.pointerType === "mouse" && !e.currentTarget.querySelector("#market-departments :focus-visible")) setOpen(false);
      }}
      onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOpen(false); }}
      onKeyDown={e => {
        if (open && e.key === "Escape") {
          e.preventDefault();
          setOpen(false);
          menuRef.current?.querySelector("button")?.focus();
        }
      }}>
      <button type="button" className="nav-link font-semibold" aria-expanded={open}
        aria-controls="market-departments"
        onKeyDown={event => {
          if (event.key !== "ArrowDown") return;
          event.preventDefault();
          if (open && !isLoading) focusFirstDepartment();
          else { enterList.current = true; setOpen(true); }
        }}
        onClick={event => setOpen(v => event.detail > 0 || !v)}>
        <LayoutGrid size={17} className="me-2" aria-hidden="true" />
        {t("nav.categories")}
        <svg viewBox="0 0 20 20" className="ml-1 h-3.5 w-3.5 fill-current">
          <path d="M5 7l5 5 5-5z" />
        </svg>
      </button>
      {open ? (
        <div id="market-departments" className="absolute start-0 top-full z-50 grid h-[min(520px,calc(100dvh-140px))] w-[760px] max-w-[90vw] grid-cols-[280px_1fr] overflow-hidden rounded-2xl border border-line bg-white shadow-lift animate-fadeIn">
          <div className="overflow-y-auto border-r border-line bg-action-50/40 p-2">
            <div className="px-3 pb-2 pt-2 text-xs font-semibold uppercase tracking-widest text-ink-faint">{t("nav.categories")}</div>
            {isLoading ? <p className="p-3" role="status">{t("common.loading")}</p> : isError ?
              <button className="btn-outline" onClick={() => refetch()}>{t("common.retry")}</button> :
              !parents.length && <SmartLink className="nav-link" to="/shop">{t("common.viewAll")}</SmartLink>}
            {parents.map((category) => (
              <SmartLink
                key={category.id}
                to={`/c/${encodeURIComponent(category.slug || category.id)}`}
                onMouseEnter={() => setActiveId(category.id)}
                onFocus={() => setActiveId(category.id)}
                className={cn("flex items-center justify-between rounded-xl px-3 py-2.5 text-sm", active?.id === category.id ? "bg-white font-medium text-action-700 shadow-sm" : "text-ink hover:bg-white/80")}
              >
                <span className="flex min-w-0 items-center gap-2"><span className="w-6 text-center text-base"><DepartmentIcon category={category} /></span><span className="truncate">{category.name}</span></span>
                <span className="text-ink-faint">›</span>
              </SmartLink>
            ))}
          </div>
          <div className="overflow-y-auto p-6">
            {active && <>
              <div className="mb-5 flex items-center justify-between gap-4 border-b border-line pb-4">
                <SmartLink to={`/c/${encodeURIComponent(active.slug || active.id)}`} className="flex items-center gap-3 font-sans text-2xl font-semibold text-ink hover:text-action-700"><span><DepartmentIcon category={active} /></span>{active.name}</SmartLink>
                <SmartLink to={`/c/${encodeURIComponent(active.slug || active.id)}`} className="shrink-0 text-sm link-action">{t("common.viewAll")} →</SmartLink>
              </div>
              <div className="grid grid-cols-2 gap-2">
                {children.map((category) => <SmartLink key={category.id} to={`/c/${encodeURIComponent(category.slug || category.id)}`} className="rounded-xl border border-transparent px-3 py-3 text-sm text-ink-dim hover:border-action-100 hover:bg-action-50 hover:text-action-700">{category.name}</SmartLink>)}
              </div>
            </>}
          </div>
        </div>
      ) : <div id="market-departments" hidden />}
    </div>
  );
}

function LanguageSwitcher() {
  const { t, lang, requested, setLang, langs } = useI18n();
  const current = langs.find((l) => l.code === lang) ?? langs[0];
  return (
    <label className="shop-language" title={current.name}>
      <Globe2 size={17} aria-hidden="true" />
      <span className="hidden lg:inline" aria-hidden="true">{current.name}</span>
      <span className="lg:hidden" aria-hidden="true">{lang === "zh-TW" ? "繁" : lang === "zh-CN" ? "简" : lang.toUpperCase()}</span>
      <ChevronDown size={14} aria-hidden="true" />
      <select aria-label={t("nav.language")} value={requested} aria-busy={requested !== lang} onChange={event => {
        setLang(event.target.value as Lang);
      }}>
        {langs.map(l => <option key={l.code} value={l.code}>{l.name}</option>)}
      </select>
    </label>
  );
}

function HeaderActions({ checkout }: { checkout: boolean }) {
  const { t } = useI18n();
  const { count } = useCart();
  const { openCart, cartOpen } = useUI();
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
    <div className="shop-header-actions">
      <LanguageSwitcher />
      <div id="shop-header-tools" />
      {!checkout && <>
        <SmartLink to="/wishlist" className="shop-icon hidden lg:flex" aria-label={t("wishlist.title")} title={t("wishlist.title")}><Heart size={20} aria-hidden="true" /></SmartLink>
        <SmartLink to="/account" className="shop-icon hidden lg:flex" aria-label={t("nav.account")} title={t("nav.account")}><UserRound size={20} aria-hidden="true" /></SmartLink>
        <button type="button" onClick={event => { event.currentTarget.focus(); openCart(); }} aria-haspopup="dialog"
          aria-expanded={cartOpen} aria-controls={cartOpen ? "cart-drawer" : undefined}
          className="shop-icon relative flex" aria-label={t("nav.cart")} title={t("nav.cart")}>
          <ShoppingCart size={20} aria-hidden="true" />
          {count > 0 && (
            <span className={cn("absolute -right-0.5 -top-0.5 flex h-5 min-w-5 items-center justify-center rounded-full bg-action-600 px-1 text-[11px] font-semibold text-white", bump && "cart-bump")}>
              {count}
            </span>
          )}
        </button>
      </>}
    </div>
  );
}

function useDialogFocus(open: boolean, close: () => void, fallbackFocusRef?: RefObject<HTMLElement | null>) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const previousFocus = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!open || !dialog) return;
    previousFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const release = isolateDialog(dialog);
    const focusClose = () => closeRef.current?.focus({ preventScroll: true });
    const containFocus = (event: FocusEvent) => {
      if (!dialog.contains(event.target as Node)) focusClose();
    };
    const keydown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing) return;
      if (event.key === "Escape") {
        event.preventDefault();
        close();
        return;
      }
      if (event.key !== "Tab") return;
      const controls = tabStops(dialog);
      const first = controls[0], last = controls[controls.length - 1];
      if (!dialog.contains(document.activeElement) || document.activeElement === (event.shiftKey ? first : last)) {
        event.preventDefault();
        (event.shiftKey ? last : first)?.focus();
      }
    };
    const restoreFocus = () => {
      const trigger = previousFocus.current;
      if (trigger?.isConnected && !trigger.closest('[inert],[hidden],[aria-hidden="true"]') && !trigger.matches(":disabled")) {
        trigger.focus();
        if (trigger !== document.body && document.activeElement === trigger) return;
      }
      const fallback = fallbackFocusRef?.current ?? document.getElementById("shop-main");
      if (fallback?.isConnected) fallback.focus();
    };
    document.addEventListener("focusin", containFocus);
    document.addEventListener("keydown", keydown);
    focusClose();
    return () => {
      document.removeEventListener("focusin", containFocus);
      document.removeEventListener("keydown", keydown);
      release();
      document.body.style.overflow = overflow;
      restoreFocus();
      previousFocus.current = null;
    };
  }, [open, close, fallbackFocusRef]);
  return { dialogRef, closeRef };
}

function MobileNav({ categoriesFirst, onClose }: { categoriesFirst: boolean; onClose: () => void }) {
  const { dialogRef, closeRef } = useDialogFocus(true, onClose);
  const { t } = useI18n();
  const { data: cats, isLoading, isError, refetch } = useCategories();
  const links = [
    { to: "/", label: t("nav.home") },
    { to: "/shop", label: t("nav.shop") },
    { to: "/shop?sort=new", label: t("shop.sortNew") },
    { to: "/shop?sort=rating", label: t("shop.sortRating") },
    { to: "/compare", label: t("compare.title") },
    { to: "/sale", label: t("sale.title") },
    { to: "/wishlist", label: t("wishlist.title") },
    { to: "/orders", label: t("account.orders") },
    { to: "/account", label: t("nav.account") },
    { to: "/faq", label: t("nav.faq") },
    { to: "/contact", label: t("nav.contact") },
  ];
  const departments = (cats ?? []).filter(c => !c.parent_id);
  const categories = (
    <nav className="py-3" aria-label={t("nav.categories")}>
      <p className="eyebrow mb-2">{t("nav.categories")}</p>
      {isLoading ? <p role="status">{t("common.loading")}</p> : isError ?
        <button className="btn-outline" onClick={() => refetch()}>{t("common.retry")}</button> :
        departments.map(c => (
          <SmartLink key={c.id} to={`/c/${encodeURIComponent(c.slug || c.id)}`} onClick={onClose} className="flex min-h-11 items-center gap-3 break-words text-sm text-ink">
            <span className="shrink-0 text-action-700"><DepartmentIcon category={c} /></span>{c.name}
          </SmartLink>
        ))}
      <SmartLink className="flex min-h-11 items-center link-action" to="/shop" onClick={onClose}>{t("common.viewAll")}</SmartLink>
    </nav>
  );
  const primary = (
    <nav className="flex flex-col py-3" aria-label={t("nav.primary")}>
      {links.map(l => (
        <SmartLink key={l.to} to={l.to} onClick={onClose} className="flex min-h-11 items-center text-ink hover:text-action-700">
          {l.label}
        </SmartLink>
      ))}
    </nav>
  );
  return (
    <div ref={dialogRef} id="shop-menu" className="fixed inset-0 z-50 flex" role="dialog" aria-modal="true" aria-label={t(categoriesFirst ? "nav.categories" : "nav.menu")}>
      <div className="absolute inset-0 bg-ink/40" onClick={onClose} />
      <div className="relative h-full w-[85%] max-w-sm overflow-y-auto overscroll-contain bg-white p-5 shadow-lift">
        <div className="flex items-center justify-between">
          <Logo />
          <button ref={closeRef} type="button" onClick={onClose} className="shop-icon flex" aria-label={t("common.close")}><X size={21} aria-hidden="true" /></button>
        </div>
        <div className="divide-y divide-line">{categoriesFirst ? categories : primary}{categoriesFirst ? primary : categories}</div>
      </div>
    </div>
  );
}

function MobileBar({ expanded, onCategories }: { expanded: boolean; onCategories: () => void }) {
  const { t } = useI18n();
  return (
    <nav className="shop-bottom-nav" aria-label={t("nav.primary")}>
      <NavLink to="/" end><Home aria-hidden="true" />{t("nav.home")}</NavLink>
      <button type="button" aria-haspopup="dialog" aria-expanded={expanded} aria-controls={expanded ? "shop-menu" : undefined} onClick={event => { event.currentTarget.focus(); onCategories(); }}><LayoutGrid aria-hidden="true" />{t("nav.categories")}</button>
      <SmartLink to="/cart"><ShoppingCart aria-hidden="true" />{t("nav.cart")}</SmartLink>
      <SmartLink to="/account"><UserRound aria-hidden="true" />{t("nav.account")}</SmartLink>
    </nav>
  );
}

export function Header() {
  const { t } = useI18n();
  const location = useLocation();
  const [mobile, setMobile] = useState<"menu" | "categories" | null>(null);
  const closeMenu = useCallback(() => setMobile(null), []);
  useLayoutEffect(closeMenu, [closeMenu, location.key]);
  const checkout = /^\/checkout\/?$/.test(location.pathname);
  const header = useRef<HTMLElement>(null);
  useStickyOffsets(header, !checkout);
  const browsing = /^\/(?:shop|search|c\/[^/]+|sale|kits|wishlist|compare)?\/?$/.test(location.pathname);
  const [elevated, setElevated] = useState(false);
  useEffect(() => {
    const onScroll = () => setElevated(window.scrollY > 8);
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);
  const navLinks = [
    { to: "/shop", label: t("nav.shop") },
    { to: "/shop?sort=new", label: t("shop.sortNew") },
    { to: "/sale", label: t("sale.title") },
    { to: "/shop?sort=rating", label: t("shop.sortRating") },
    { to: "/compare", label: t("compare.title") },
    { to: "/orders", label: t("account.orders") },
  ];
  return (
    <>
      <header ref={header} className={cn("shop-header border-b border-line bg-white", checkout ? "checkout-header" : "sticky top-0 z-40", !checkout && elevated && "header-elevated")}>
        <Container className="shop-nav">
          <div className="shop-brand">
            {!checkout && <button type="button" className="shop-icon flex lg:hidden" onClick={event => { event.currentTarget.focus(); setMobile("menu"); }} aria-haspopup="dialog" aria-expanded={mobile === "menu"} aria-controls={mobile === "menu" ? "shop-menu" : undefined} aria-label={t("nav.menu")}><Menu size={21} aria-hidden="true" /></button>}
            <Logo />
          </div>
          {checkout ? <SmartLink to="/cart" className="checkout-cart-link" aria-label={t("cart.back")}>
            <ShoppingCart size={18} aria-hidden="true" /><span>{t("cart.back")}</span>
          </SmartLink> : <SearchBox />}
          <HeaderActions checkout={checkout} />
          {!checkout && <>
            <div className="shop-main-links">
              <MegaMenu />
              <nav aria-label={t("nav.primary")}>
                {navLinks.map(l => <SmartLink key={l.to} to={l.to} className="nav-link" aria-current={location.pathname + location.search === l.to ? "page" : undefined}>{l.label}</SmartLink>)}
              </nav>
            </div>
            {!/^\/cart\/?$/.test(location.pathname) && <DestinationPicker compact />}
          </>}
        </Container>
      </header>
      {browsing && <MobileBar expanded={mobile === "categories"} onCategories={() => setMobile("categories")} />}
      {mobile && <MobileNav categoriesFirst={mobile === "categories"} onClose={closeMenu} />}
    </>
  );
}

export function CartDrawer({ fallbackFocusRef }: { fallbackFocusRef?: RefObject<HTMLElement | null> }) {
  const { t } = useI18n();
  const { items, groups, notice, clearNotice } = useCart();
  const { cartOpen, setCartOpen } = useUI();
  const navigate = useNavigate();
  const single = groups.length === 1 ? groups[0] : undefined;
  const close = useCallback(() => setCartOpen(false), [setCartOpen]);
  const { dialogRef, closeRef } = useDialogFocus(cartOpen, close, fallbackFocusRef);
  if (!cartOpen) return null;
  return (
    <div ref={dialogRef} id="cart-drawer" className="cart-drawer-shell fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-labelledby="cart-drawer-title" data-cart-drawer>
      <div className="cart-drawer-scrim absolute inset-0" data-cart-drawer-backdrop onClick={() => setCartOpen(false)} />
      <div className="cart-drawer-panel cart-drawer-enter relative flex h-full w-[92%] max-w-md flex-col bg-white">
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
              {groups.map(group => <section key={group.key} className="cart-drawer-group">
                <CartGroupHeading group={group} drawer />
                <CartLines group={group} onFollow={() => setCartOpen(false)} />
                {!single && <>
                  <div className="cart-subtotal"><span>{t("cart.subtotal")}</span><strong>{money(group.subtotalCents, group.currency)}</strong></div>
                  <button type="button" className="cart-drawer-group-cta btn-outline w-full" onClick={() => { setCartOpen(false); navigate(checkoutPath("", group.currency)); }}>{t("cart.checkoutGroup")}</button>
                </>}
              </section>)}
            </div>
          )}
        </div>
        {items.length > 0 && (
          <div className="cart-drawer-footer border-t border-line p-5">
            {single && <>
              <div className="cart-subtotal"><span>{t("cart.subtotal")}</span><strong>{money(single.subtotalCents, single.currency)} {single.currency}</strong></div>
              <p className="text-xs text-ink-dim">{t("cart.charges")}</p>
            </>}
            <button type="button" className="cart-drawer-primary btn-primary w-full" data-action={single ? "checkout-group" : "review-groups"}
              onClick={() => {
                setCartOpen(false);
                navigate(single ? checkoutPath("", single.currency) : "/cart");
              }}>
              {t(single ? "cart.checkout" : "cart.reviewGroups")}<ArrowRight size={18} className="rtl:rotate-180" aria-hidden="true" />
            </button>
            {single && <SmartLink className="cart-review-link" to="/cart" onClick={() => setCartOpen(false)}>{t("cart.back")}</SmartLink>}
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
            {t("home.heroKicker")}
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
          <span className="flex min-w-0 max-w-full flex-wrap gap-x-4 gap-y-2 [overflow-wrap:anywhere]">
            <SmartLink to="/email-preferences" className="hover:text-action-700">{t("emailPrefs.footerLink")}</SmartLink>
            <SmartLink to="/policy/terms" className="hover:text-action-700">{t("policy.terms")}</SmartLink>
            <SmartLink to="/policy/privacy" className="hover:text-action-700">{t("policy.privacy")}</SmartLink>
          </span>
        </Container>
      </div>
    </footer>
  );
}
