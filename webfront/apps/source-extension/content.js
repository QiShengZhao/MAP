(() => {
  function text(selector) {
    const node = document.querySelector(selector);
    return node ? (node.content || node.textContent || "").trim() : "";
  }

  function jsonLd() {
    for (const node of document.querySelectorAll('script[type="application/ld+json"]')) {
      try {
        const value = JSON.parse(node.textContent || "{}");
        const items = Array.isArray(value) ? value : [value];
        const product = items.find((x) => x && (x['@type'] === "Product" || x.name));
        if (product) return product;
      } catch (_) {}
    }
    return {};
  }

  function extractPage() {
    const ld = jsonLd();
    const host = location.hostname.toLowerCase();
    const channel = host.includes("1688") ? "1688" : host.includes("alibaba") ? "alibaba" : "wholesaler";
    const match = location.href.match(/(?:offer|product-detail|item)[^0-9]*(\d{5,})/i);
    const externalProductId = match ? match[1] : location.href;
    const title = ld.name || text('meta[property="og:title"]') || document.title;
    const description = ld.description || text('meta[name="description"]') || "";
    const image = ld.image || text('meta[property="og:image"]');
    const offers = ld.offers || {};
    const variants = Array.from(document.querySelectorAll(
      '[data-sku], [data-sku-id], [class*="sku-item"], [class*="skuItem"]'))
      .map((node) => ({
        external_sku: node.getAttribute("data-sku") ||
          node.getAttribute("data-sku-id") || "",
        options: {label: (node.textContent || "").trim().slice(0, 128)},
      }))
      .filter((item) => item.external_sku || item.options.label)
      .slice(0, 200);
    const price = Number(offers.price || 0);
    return {
      source_channel: channel,
      external_product_id: externalProductId,
      offer_id: externalProductId,
      seller_id: text('[data-seller-id]') || text('[class*="seller"]'),
      source_url: location.href,
      title: String(title || "").slice(0, 255),
      description: String(description || "").slice(0, 5000),
      currency: offers.priceCurrency || (channel === "1688" ? "CNY" : "USD"),
      supplier_cost_cents: Number.isFinite(price) ? Math.round(price * 100) : 0,
      price_cents: 0,
      images: image ? [String(image)] : [],
      variants
    };
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message.type === "MAP_EXTRACT") sendResponse(extractPage());
    return true;
  });

  const button = document.createElement("button");
  button.textContent = "MAP Agent";
  button.title = "打开 MAP Supplier Agent 扩展采集当前商品";
  button.style.cssText = "position:fixed;right:18px;bottom:18px;z-index:2147483647;padding:8px 12px;border:0;border-radius:8px;background:#2563eb;color:white;font:12px sans-serif;box-shadow:0 2px 8px #0004;cursor:pointer";
  button.addEventListener("click", () => chrome.runtime.sendMessage({type: "MAP_OPEN_POPUP"}));
  document.documentElement.appendChild(button);
})();
