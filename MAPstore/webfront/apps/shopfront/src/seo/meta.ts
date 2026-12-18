// 低层 head 标签操作：创建或更新 <meta> / <link> / JSON-LD <script>。
// 设计为幂等，可在路由切换时反复调用而不产生重复节点。

export function setMeta(opts: { name?: string; property?: string; content: string }): void {
  const attr = opts.name ? "name" : "property";
  const key = (opts.name ?? opts.property)!;
  let el = document.head.querySelector<HTMLMetaElement>(`meta[${attr}="${key}"]`);
  if (!el) {
    el = document.createElement("meta");
    el.setAttribute(attr, key);
    document.head.appendChild(el);
  }
  el.setAttribute("content", opts.content);
}

export function removeMeta(opts: { name?: string; property?: string }): void {
  const attr = opts.name ? "name" : "property";
  const key = (opts.name ?? opts.property)!;
  document.head.querySelector(`meta[${attr}="${key}"]`)?.remove();
}

export function removeLink(rel: string) {
  document.head.querySelectorAll(`link[rel="${rel}"]`).forEach(link => link.remove());
}

export function setLink(rel: string, href: string, attrs: Record<string, string> = {}): void {
  let el = document.head.querySelector<HTMLLinkElement>(`link[rel="${rel}"]`);
  if (!el) {
    el = document.createElement("link");
    el.setAttribute("rel", rel);
    document.head.appendChild(el);
  }
  el.setAttribute("href", href);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
}

export function setJsonLd(id: string, data: unknown, managed = false): void {
  let el = document.getElementById(id) as HTMLScriptElement | null;
  if (!el) {
    el = document.createElement("script");
    el.type = "application/ld+json";
    el.id = id;
    if (managed) el.setAttribute("data-seo", "1");
    document.head.appendChild(el);
  }
  el.textContent = JSON.stringify(data).replace(/</g, "\\u003c");
}

// 清除由 useSeo 托管的页面级 JSON-LD（保留全局 org/website 等固定节点）
export function clearManagedJsonLd(): void {
  document.head
    .querySelectorAll('script[type="application/ld+json"][data-seo="1"]')
    .forEach((e) => e.remove());
}
