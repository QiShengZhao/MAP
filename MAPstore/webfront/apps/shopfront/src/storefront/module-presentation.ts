const value = (input: unknown) => typeof input === "string" ? input : "";
const preferred = (config: Record<string, unknown>, current: string, legacy: string) =>
  typeof config[current] === "string" ? value(config[current]) : value(config[legacy]);

export function safeStorefrontUrl(input: unknown) {
  const url = value(input).trim();
  if (!url || /[\u0000-\u0020\\]/.test(url)) return "";
  if (url.startsWith("/") && !url.startsWith("//")) return url;
  try {
    const parsed = new URL(url);
    return ["https:", "http:"].includes(parsed.protocol) && !parsed.username && !parsed.password ? url : "";
  } catch { return ""; }
}

export function heroPresentation(config: Record<string, unknown>) {
  return {
    title: value(config.title), eyebrow: value(config.eyebrow),
    subtitle: preferred(config, "subtitle", "body"),
    image: safeStorefrontUrl(config.image_url),
    href: safeStorefrontUrl(preferred(config, "cta_url", "link_url")),
    label: value(config.link_label),
  };
}

export function richTextBody(config: Record<string, unknown>) {
  return preferred(config, "text", "body");
}

export function gridColumnClass(value: unknown) {
  const classes: Record<number, string> = {
    1: "grid-cols-1", 2: "grid-cols-2", 3: "grid-cols-2 lg:grid-cols-3",
    4: "grid-cols-2 sm:grid-cols-3 lg:grid-cols-4",
    5: "grid-cols-2 sm:grid-cols-3 lg:grid-cols-5",
    6: "grid-cols-2 sm:grid-cols-3 lg:grid-cols-6",
  };
  return classes[typeof value === "number" ? value : 4] || classes[4];
}
