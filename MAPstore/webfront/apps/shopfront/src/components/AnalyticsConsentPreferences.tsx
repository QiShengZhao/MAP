import { useEffect, useState } from "react";
import { useI18n } from "@/i18n";
import { analyticsConsentStore, useAnalyticsConsent } from "@/state/analytics-consent";

const copy = {
  en: {
    entry: "Analytics preferences", title: "Help improve the shop", purpose: "With your permission, we collect page-view and add-to-cart usage signals to understand how the shop performs. This never affects shopping, payment, orders, refunds, or support.",
    granted: "Analytics is currently enabled.", denied: "Analytics is currently disabled.", checking: "Checking your saved preference…", error: "We could not confirm your saved preference. Analytics remains off until you choose.",
    grant: "Allow analytics", deny: "Decline analytics", saving: "Saving…", close: "Close", withdraw: "You can change or withdraw this choice at any time.",
  },
  zh: {
    entry: "分析偏好", title: "帮助改进店铺体验", purpose: "经你同意后，我们会收集页面浏览和加购等使用情况，用于了解店铺功能表现。不会影响购物、付款、订单、退款或客服服务。",
    granted: "当前已同意分析。", denied: "当前已拒绝分析。", checking: "正在读取你的已保存偏好…", error: "暂时无法确认已保存的偏好。在你主动选择前，分析保持关闭。",
    grant: "同意分析", deny: "拒绝分析", saving: "正在保存…", close: "关闭", withdraw: "你可以随时重新设置或撤回此选择。",
  },
};

export function AnalyticsConsentPreferences() {
  const { lang } = useI18n();
  const text = lang.toLowerCase().startsWith("zh") ? copy.zh : copy.en;
  const consent = useAnalyticsConsent();
  const [open, setOpen] = useState(false);
  useEffect(() => { void analyticsConsentStore.refresh(); }, []);
  const choose = (next: "granted" | "denied") => { void analyticsConsentStore.setConsent(next).then(() => setOpen(false)); };
  const initialChoice = consent.consent === "unknown";
  const visible = initialChoice || open;
  return <>
    <button type="button" className="fixed bottom-3 left-3 z-40 rounded-full border border-line bg-white px-3 py-2 text-xs font-medium text-ink shadow-sm hover:border-action-500 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-action-700" onClick={() => setOpen(true)}>
      {text.entry}
    </button>
    {visible && <aside className="fixed inset-x-3 bottom-16 z-40 mx-auto max-w-xl rounded-2xl border border-line bg-white p-5 shadow-xl" aria-label={text.entry} role="dialog" aria-modal="false">
      <div className="flex items-start justify-between gap-4"><div><h2 className="font-sans text-lg font-semibold text-ink">{text.title}</h2><p className="mt-2 text-sm leading-relaxed text-ink-dim">{text.purpose}</p></div>{!initialChoice && <button type="button" className="text-sm text-ink-dim hover:text-ink" onClick={() => setOpen(false)}>{text.close}</button>}</div>
      {!consent.loaded || consent.pending ? <p className="mt-4 text-sm text-ink-dim" role="status">{consent.pending ? text.saving : text.checking}</p> : <>
        {consent.error ? <p className="mt-4 text-sm text-err" role="alert">{text.error}</p> : consent.consent === "granted" ? <p className="mt-4 text-sm text-ink-dim">{text.granted}</p> : consent.consent === "denied" ? <p className="mt-4 text-sm text-ink-dim">{text.denied}</p> : null}
        <div className="mt-4 grid grid-cols-2 gap-3"><button type="button" className="btn-outline w-full" onClick={() => choose("granted")}>{text.grant}</button><button type="button" className="btn-outline w-full" onClick={() => choose("denied")}>{text.deny}</button></div>
        <p className="mt-3 text-xs text-ink-faint">{text.withdraw}</p>
      </>}
    </aside>}
  </>;
}
