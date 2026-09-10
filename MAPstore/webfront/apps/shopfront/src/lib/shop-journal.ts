export function shopJournalPath(shop: string, article?: string) {
  const root = `/shop/${encodeURIComponent(shop)}/journal`;
  return article ? `${root}/${encodeURIComponent(article)}` : root;
}

export function journalPageOffset(value: string | null) {
  const page = Number(value || "1");
  return Number.isSafeInteger(page) && page >= 1 && page <= 100000 ? (page - 1) * 12 : 0;
}
