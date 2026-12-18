import { ShieldCheck } from "lucide-react";
import { HeaderTool } from "./HeaderTool";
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

export function AnalyticsConsentPreferences() {
  const { t } = useI18n();
  const consent = useAnalyticsConsent();
  const [open, setOpen] = useState(false);
  const [dismissed, setDismissed] = useState(readDismissed);
  const panelRef = useRef<HTMLElement>(null);
  const entryRef = useRef<HTMLButtonElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const triggerRef = useRef<HTMLElement | null>(null);
  const [restoreFocus, setRestoreFocus] = useState(false);
  const initialChoice = consent.consent === "unknown";
  const visible = open || (initialChoice && !dismissed);
  useEffect(() => { void analyticsConsentStore.refresh(); }, []);
  useEffect(() => {
    if (open) {
      titleRef.current?.focus();
      panelRef.current?.scrollIntoView({ block: "nearest" });
    }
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
    void analyticsConsentStore.setConsent(next).then(result => {
      if (result !== "unknown" && open) setRestoreFocus(true);
      setOpen(false);
    });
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
    <HeaderTool>
      <button ref={entryRef} type="button" className="analytics-consent-entry shop-icon flex" title={t("analytics.entry")} aria-label={t("analytics.entry")} aria-expanded={visible} aria-controls={visible ? "analytics-consent" : undefined} onClick={event => {
        triggerRef.current = event.currentTarget;
        if (open) titleRef.current?.focus();
        setOpen(true);
      }}>
        <ShieldCheck size={19} aria-hidden="true" />
      </button>
    </HeaderTool>
    {visible && <aside ref={panelRef} id="analytics-consent" className={`analytics-consent-panel${initialChoice ? " analytics-consent-panel--initial" : ""}`} aria-label={t("analytics.entry")} aria-labelledby="analytics-consent-title" aria-describedby="analytics-consent-purpose" role="dialog" aria-modal="false" onKeyDown={(event) => { if (event.key === "Escape") { event.preventDefault(); if (initialChoice) continueWithoutAnalytics(); else closePanel(); } }}>
      <div className="analytics-consent-panel-header"><div><h2 ref={titleRef} id="analytics-consent-title" className="font-sans text-lg font-semibold text-ink" tabIndex={-1}>{t("analytics.title")}</h2><p id="analytics-consent-purpose" className="mt-2 text-sm leading-relaxed text-ink-dim">{t("analytics.purpose")}</p></div>{!initialChoice && <button type="button" className="analytics-consent-close text-sm text-ink-dim hover:text-ink" onClick={closePanel}>{t("common.close")}</button>}</div>
      {!consent.loaded || consent.pending ? <p className="mt-4 text-sm text-ink-dim" role="status" aria-live="polite">{consent.pending ? t("analytics.saving") : t("analytics.checking")}</p> : <>
        {consent.error ? <p className="mt-4 text-sm text-err" role="alert" aria-live="assertive">{t("analytics.error")}</p> : consent.consent === "granted" ? <p className="mt-4 text-sm text-ink-dim" role="status">{t("analytics.granted")}</p> : consent.consent === "denied" ? <p className="mt-4 text-sm text-ink-dim" role="status">{t("analytics.denied")}</p> : null}
        <div className="analytics-consent-actions mt-4 grid gap-3 sm:grid-cols-2"><button type="button" className="btn-outline w-full" onClick={() => choose("granted")}>{t("analytics.grant")}</button><button type="button" className="btn-outline w-full" onClick={() => choose("denied")}>{t("analytics.deny")}</button></div>
        {consent.error && <button type="button" className="mt-3 w-full text-sm text-ink-dim underline underline-offset-4 hover:text-ink" onClick={continueWithoutAnalytics}>{t("analytics.continueWithout")}</button>}
        <p className="mt-3 text-xs text-ink-faint">{t("analytics.withdraw")}</p>
      </>}
    </aside>}
  </>;
}
