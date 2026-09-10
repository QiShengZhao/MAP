import { useSyncExternalStore } from "react";

export type AnalyticsConsent = "unknown" | "granted" | "denied";
export const ANALYTICS_POLICY_VERSION = "shop-analytics-v1";
const ENDPOINT = "/v1/shop/analytics-consent";
const REVOCATION_KEY = "mapshop.analytics.revoked";

export interface AnalyticsConsentSnapshot {
  consent: AnalyticsConsent;
  policyVersion: string;
  loaded: boolean;
  pending: boolean;
  error: boolean;
}

const unknown = (overrides: Partial<AnalyticsConsentSnapshot> = {}): AnalyticsConsentSnapshot => ({
  consent: "unknown", policyVersion: ANALYTICS_POLICY_VERSION, loaded: false, pending: false, error: false, ...overrides,
});
let state = unknown();
let requestGeneration = 0;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((listener) => listener());
const setState = (next: AnalyticsConsentSnapshot) => { state = next; emit(); };

function parseResponse(value: unknown): Pick<AnalyticsConsentSnapshot, "consent" | "policyVersion"> | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const payload = value as Record<string, unknown>;
  if ((payload.consent !== "granted" && payload.consent !== "denied" && payload.consent !== "unknown")
    || payload.policy_version !== ANALYTICS_POLICY_VERSION) return null;
  return { consent: payload.consent, policyVersion: payload.policy_version };
}

function receiveRevocation() {
  requestGeneration += 1;
  setState({ consent: "denied", policyVersion: ANALYTICS_POLICY_VERSION, loaded: true, pending: false, error: false });
}

let channel: BroadcastChannel | undefined;
if (typeof window !== "undefined" && typeof window.BroadcastChannel === "function") {
  channel = new window.BroadcastChannel("mapshop.analytics-consent");
  channel.onmessage = (event) => { if (event.data?.type === "revoked") receiveRevocation(); };
}
if (typeof window !== "undefined") window.addEventListener("storage", (event) => {
  if (event.key === REVOCATION_KEY && event.newValue) receiveRevocation();
});

function announceRevocation() {
  try { localStorage.setItem(REVOCATION_KEY, String(Date.now())); } catch { /* BroadcastChannel remains best effort. */ }
  channel?.postMessage({ type: "revoked" });
}

async function readResponse(response: Response) {
  if (!response.ok) throw new Error("analytics consent request failed");
  const parsed = parseResponse(await response.json());
  if (!parsed) throw new Error("invalid analytics consent response");
  return parsed;
}

export const analyticsConsentStore = {
  getSnapshot: () => state,
  subscribe(listener: () => void) { listeners.add(listener); return () => listeners.delete(listener); },
  async refresh() {
    const generation = ++requestGeneration;
    setState(unknown({ pending: true }));
    try {
      const result = await readResponse(await fetch(ENDPOINT, { credentials: "same-origin", headers: { Accept: "application/json" } }));
      if (generation === requestGeneration) setState({ ...result, loaded: true, pending: false, error: false });
      return result.consent;
    } catch {
      if (generation === requestGeneration) setState(unknown({ loaded: true, error: true }));
      return "unknown" as const;
    }
  },
  async setConsent(consent: Exclude<AnalyticsConsent, "unknown">) {
    const generation = ++requestGeneration;
    // The transition is fail-closed while waiting for the cookie authority.
    setState(unknown({ loaded: true, pending: true }));
    if (consent === "denied") announceRevocation();
    try {
      const result = await readResponse(await fetch(ENDPOINT, {
        method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ consent }),
      }));
      if (generation === requestGeneration) setState({ ...result, loaded: true, pending: false, error: false });
      return result.consent;
    } catch {
      if (generation === requestGeneration) setState(unknown({ loaded: true, error: true }));
      return "unknown" as const;
    }
  },
};

export function useAnalyticsConsent() {
  return useSyncExternalStore(analyticsConsentStore.subscribe, analyticsConsentStore.getSnapshot, analyticsConsentStore.getSnapshot);
}
