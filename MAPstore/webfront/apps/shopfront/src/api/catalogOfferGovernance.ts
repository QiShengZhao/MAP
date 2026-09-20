import { req } from "./client";

export type OfferPage = { offers: any[]; total: number; page: number; page_size: number };
export type HistoryPage = { history: any[]; total: number; page: number; page_size: number };

export const catalogOfferGovernanceApi = {
  listOffers: (page = 1, active?: boolean): Promise<OfferPage> =>
    req("/v1/shop/marketplace/admin/offers", { query: { page, page_size: 50, active }, auth: true }),
  listHistory: (offerId: string, page = 1): Promise<HistoryPage> =>
    req(`/v1/shop/marketplace/admin/offers/${encodeURIComponent(offerId)}/history`, {
      query: { page, page_size: 25 }, auth: true,
    }),
  approveOffer: (body: Record<string, unknown>) =>
    req("/v1/shop/marketplace/admin/offers", { method: "POST", body, auth: true }),
  revokeOffer: (id: string, reason: string) =>
    req(`/v1/shop/marketplace/admin/offers/${encodeURIComponent(id)}/revoke`, {
      method: "POST", body: { reason }, auth: true,
    }),
  validateOffers: (offerIds: string[]) =>
    req<{ results: any[] }>("/v1/shop/marketplace/admin/offers/validate", {
      method: "POST", body: { offer_ids: offerIds }, auth: true,
    }),
};
