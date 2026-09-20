import { useEffect, useRef, useState } from "react";
import { useI18n } from "@/i18n";
import { analyticsConsentStore, useAnalyticsConsent } from "@/state/analytics-consent";

const DISMISS_KEY = "mapshop.analytics.consent-dismissed";

function readDismissed() {
  try { return localStorage.getItem(DISMISS_KEY) === "1"; } catch { return false; }
}

function writeDismissed(value: boolean) {
  try {
    if (value) localStorage.setItem(DISMISS_KEY, "1");
    else localStorage.removeItem(DISMISS_KEY);
  } catch { /* dismissal is only a local presentation preference */ }
}

const copy = {
  en: {
    entry: "Analytics preferences", title: "Help improve the shop", purpose: "With your permission, we collect page-view and add-to-cart usage signals to understand how the shop performs. This never affects shopping, payment, orders, refunds, or support.",
    granted: "Analytics is currently enabled.", denied: "Analytics is currently disabled.", checking: "Checking your saved preference…", error: "We could not confirm your saved preference. Analytics remains off until you choose.",
    grant: "Allow analytics", deny: "Decline analytics", continueWithout: "Continue without analytics", saving: "Saving…", close: "Close", withdraw: "You can change or withdraw this choice at any time.",
  },
  zh: {
    entry: "分析偏好", title: "帮助改进店铺体验", purpose: "经你同意后，我们会收集页面浏览和加购等使用情况，用于了解店铺功能表现。不会影响购物、付款、订单、退款或客服服务。",
    granted: "当前已同意分析。", denied: "当前已拒绝分析。", checking: "正在读取你的已保存偏好…", error: "暂时无法确认已保存的偏好。在你主动选择前，分析保持关闭。",
    grant: "同意分析", deny: "拒绝分析", continueWithout: "继续且不采集", saving: "正在保存…", close: "关闭", withdraw: "你可以随时重新设置或撤回此选择。",
  },
};

export function AnalyticsConsentPreferences() {
  const { lang } = useI18n();
  const text = lang.toLowerCase().startsWith("zh") ? copy.zh : copy.en;
  const consent = useAnalyticsConsent();
  const [open, setOpen] = useState(false);
  const [dismissed, setDismissed] = useState(readDismissed);
  const entryRef = useRef<HTMLButtonElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const triggerRef = useRef<HTMLElement | null>(null);
  const [restoreFocus, setRestoreFocus] = useState(false);
  const initialChoice = consent.consent === "unknown";
  const visible = open || (initialChoice && !dismissed);
  useEffect(() => { void analyticsConsentStore.refresh(); }, []);
  useEffect(() => {
    if (open) titleRef.current?.focus();
  }, [open]);
  const isFocusableTarget = (element: HTMLElement | null) => {
    if (!element || !element.isConnected || element.hasAttribute("disabled")) return false;
    const style = window.getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.display !== "none" && style.visibility !== "hidden" && rect.width > 0 && rect.height > 0;
  };
  useEffect(() => {
    if (visible || !restoreFocus) return;
    const target = isFocusableTarget(triggerRef.current) ? triggerRef.current : entryRef.current;
    if (isFocusableTarget(target)) target?.focus();
    setRestoreFocus(false);
  }, [visible, restoreFocus]);
  const choose = (next: "granted" | "denied") => {
    writeDismissed(false);
    setDismissed(false);
    void analyticsConsentStore.setConsent(next).then(() => setOpen(false));
  };
  const continueWithoutAnalytics = () => {
    // This is deliberately not a consent receipt. It only suppresses the
    // presentation until the buyer reopens preferences or the service recovers.
    writeDismissed(true);
    setDismissed(true);
    setOpen(false);
    setRestoreFocus(true);
  };
  const closePanel = () => {
    setRestoreFocus(true);
    setOpen(false);
  };
  return <>
    <button ref={entryRef} type="button" className="analytics-consent-entry fixed bottom-3 left-3 z-40 rounded-full border border-line bg-white px-3 py-2 text-xs font-medium text-ink shadow-sm hover:border-action-500 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-action-700" onClick={(event) => { triggerRef.current = event.currentTarget; setOpen(true); }}>
      {text.entry}
    </button>
    {visible && <aside className={`analytics-consent-panel${initialChoice ? " analytics-consent-panel--initial" : ""}`} aria-label={text.entry} aria-labelledby="analytics-consent-title" aria-describedby="analytics-consent-purpose" role="dialog" aria-modal="false" onKeyDown={(event) => { if (event.key === "Escape") { event.preventDefault(); if (initialChoice) continueWithoutAnalytics(); else closePanel(); } }}>
      <div className="analytics-consent-panel-header"><div><h2 ref={titleRef} id="analytics-consent-title" className="font-sans text-lg font-semibold text-ink" tabIndex={-1}>{text.title}</h2><p id="analytics-consent-purpose" className="mt-2 text-sm leading-relaxed text-ink-dim">{text.purpose}</p></div>{!initialChoice && <button type="button" className="analytics-consent-close text-sm text-ink-dim hover:text-ink" onClick={closePanel}>{text.close}</button>}</div>
      {!consent.loaded || consent.pending ? <p className="mt-4 text-sm text-ink-dim" role="status" aria-live="polite">{consent.pending ? text.saving : text.checking}</p> : <>
        {consent.error ? <p className="mt-4 text-sm text-err" role="alert" aria-live="assertive">{text.error}</p> : consent.consent === "granted" ? <p className="mt-4 text-sm text-ink-dim" role="status">{text.granted}</p> : consent.consent === "denied" ? <p className="mt-4 text-sm text-ink-dim" role="status">{text.denied}</p> : null}
        <div className="analytics-consent-actions mt-4 grid gap-3 sm:grid-cols-2"><button type="button" className="btn-outline w-full" onClick={() => choose("granted")}>{text.grant}</button><button type="button" className="btn-outline w-full" onClick={() => choose("denied")}>{text.deny}</button></div>
        {consent.error && <button type="button" className="mt-3 w-full text-sm text-ink-dim underline underline-offset-4 hover:text-ink" onClick={continueWithoutAnalytics}>{text.continueWithout}</button>}
        <p className="mt-3 text-xs text-ink-faint">{text.withdraw}</p>
      </>}
    </aside>}
  </>;
}
