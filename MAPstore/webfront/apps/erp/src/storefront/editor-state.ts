export interface StorefrontModule {
  id: string;
  type: string;
  config: Record<string, unknown>;
  visibility: { enabled: boolean; countries: string[] };
}

export interface LocalDraftRecovery {
  page_id: string;
  revision: number;
  template: string;
  modules: StorefrontModule[];
}

export function serializeLocalDraft(pageId: string, draft: Pick<LocalDraftRecovery, "revision" | "template" | "modules">): string {
  return JSON.stringify({ page_id: pageId, revision: draft.revision, template: draft.template, modules: draft.modules });
}

export function parseLocalDraft(raw: string | null, pageId: string): LocalDraftRecovery | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<LocalDraftRecovery>;
    if (parsed.page_id !== pageId || typeof parsed.revision !== "number" || typeof parsed.template !== "string" || !Array.isArray(parsed.modules)) return null;
    if (!parsed.modules.every((module) => module && typeof module.id === "string" && typeof module.type === "string" && module.config && typeof module.config === "object" && module.visibility && typeof module.visibility === "object")) return null;
    return structuredClone(parsed) as LocalDraftRecovery;
  } catch {
    return null;
  }
}

export interface ModuleDefinition {
  type: string;
  label: string;
  description?: string;
  default_config: Record<string, unknown>;
  schema?: Record<string, unknown>;
}

export interface ModuleAvailability {
  editable: boolean;
  reason?: string;
}

export function getModuleAvailability(type: string, registry: ReadonlyArray<ModuleDefinition>): ModuleAvailability {
  if (registry.some((definition) => definition.type === type)) return { editable: true };
  return { editable: false, reason: `模块类型“${type}”未在当前装修器注册，可能已下线或来自更新版本。原配置会保留，暂不可编辑。` };
}

export type StorefrontPresetId = "product_grid" | "brand" | "campaign";
export interface StorefrontPreset {
  id: StorefrontPresetId;
  label: string;
  description: string;
  modules: ReadonlyArray<Pick<StorefrontModule, "type" | "config" | "visibility">>;
}

const visibleModule = (type: string, config: Record<string, unknown>) => ({ type, config, visibility: { enabled: true, countries: [] } });

export const STOREFRONT_PRESETS: ReadonlyArray<StorefrontPreset> = [
  { id: "product_grid", label: "商品密集型", description: "首屏直达真实商品集合，适合快速浏览。", modules: [
    visibleModule("hero", { title: "从商品开始发现", subtitle: "首屏直达真实商品集合。", image_url: "/store/images/marketplace/global-discovery-v1.jpg", cta_url: "/shop" }),
    visibleModule("grid", { title: "全部商品", columns: 4 }),
  ] },
  { id: "brand", label: "品牌展示型", description: "让品牌主视觉与精选商品并列呈现。", modules: [
    visibleModule("hero", { title: "让店铺先讲清楚自己", subtitle: "品牌故事与精选商品并列呈现。", image_url: "/store/images/marketplace/crafted-parcel-v1.jpg", cta_url: "/shop" }),
    visibleModule("grid", { title: "精选商品", columns: 3 }),
  ] },
  { id: "campaign", label: "活动促销型", description: "把活动主题放在前面，商品仍来自真实目录。", modules: [
    visibleModule("hero", { title: "把本次主题放在前面", subtitle: "活动内容承接真实商品集合。", image_url: "/store/images/marketplace/global-discovery-v1.jpg", cta_url: "/shop" }),
    visibleModule("grid", { title: "主题商品", columns: 4 }),
  ] },
];

export function createStorefrontPresetContent(presetId: StorefrontPresetId, makeId: (type: string, index: number) => string = (type, index) => `preset-${presetId}-${type}-${index}-${Date.now()}`): { template: StorefrontPresetId; modules: StorefrontModule[] } {
  const preset = STOREFRONT_PRESETS.find(({ id }) => id === presetId);
  if (!preset) throw new Error(`Unknown storefront preset: ${presetId}`);
  return {
    template: preset.id,
    modules: preset.modules.map((module, index) => ({ ...module, id: makeId(module.type, index), config: { ...module.config }, visibility: { ...module.visibility, countries: [...module.visibility.countries] } })),
  };
}

export interface ModuleConfigField {
  key: string;
  label: string;
  help?: string;
  kind: string;
  control: "checkbox" | "number" | "textarea" | "text" | "url";
  min?: number;
  max?: number;
  maxLength?: number;
  placeholder?: string;
}

const KNOWN_FIELD_PRESENTATION: Record<string, Omit<ModuleConfigField, "key" | "kind">> = {
  title: { label: "标题", help: "显示在模块标题位置，最多 500 个字符。", control: "text", maxLength: 500 },
  subtitle: { label: "副标题", help: "显示在主标题下方的补充说明，最多 500 个字符。", control: "text", maxLength: 500 },
  image_url: { label: "图片地址", help: "支持 http(s) 完整 URL，或以 / 开头的站内相对路径；不支持以 // 开头的路径。", control: "url", placeholder: "https://… 或 /assets/…" },
  cta_url: { label: "按钮跳转地址", help: "支持 http(s) 完整 URL，或以 / 开头的站内相对路径；不支持以 // 开头的路径。", control: "url", placeholder: "https://… 或 /collections/…" },
  text: { label: "正文", help: "仅支持纯文本和换行，不支持 HTML；最多 12,000 个字符。", control: "textarea", maxLength: 12_000 },
  category_id: { label: "商品分类 ID", help: "指定集合展示的商品分类；必须是当前店铺租户中的已有分类，最多 36 个字符。", control: "text", maxLength: 36 },
  limit: { label: "展示数量", help: "集合模块最多展示的商品数量，范围为 1 至 48。", control: "number", min: 1, max: 48 },
  columns: { label: "列数", help: "商品网格列数，范围为 1 至 6。", control: "number", min: 1, max: 6 },
  collection_handle: { label: "集合标识", help: "当前店铺集合标识，最多 64 个字符。", control: "text", maxLength: 64 },
  activity_handle: { label: "活动标识", help: "当前店铺活动标识，最多 64 个字符。", control: "text", maxLength: 64 },
};

export function copyModule(module: StorefrontModule): StorefrontModule {
  return {
    ...module,
    id: crypto.randomUUID(),
    config: structuredClone(module.config),
  };
}

export function moveModule(modules: StorefrontModule[], from: number, to: number): StorefrontModule[] {
  if (from < 0 || to < 0 || from >= modules.length || to >= modules.length || from === to) return modules;
  const next = [...modules];
  const [module] = next.splice(from, 1);
  next.splice(to, 0, module);
  return next;
}

export function replaceModule(modules: StorefrontModule[], nextModule: StorefrontModule): StorefrontModule[] {
  return modules.map((module) => module.id === nextModule.id ? nextModule : module);
}

export function moduleConfigFields(schema?: Record<string, unknown>): ModuleConfigField[] {
  const properties = schema?.properties;
  if (!properties || typeof properties !== "object" || Array.isArray(properties)) return [];
  return Object.entries(properties as Record<string, unknown>).flatMap(([key, value]) => {
    if (!value || typeof value !== "object" || Array.isArray(value)) return [];
    const field = value as Record<string, unknown>;
    const kind = typeof field.type === "string" ? field.type : "string";
    const presentation = KNOWN_FIELD_PRESENTATION[key];
    return [{
      key,
      label: presentation?.label ?? (typeof field.title === "string" ? field.title : key),
      help: presentation?.help,
      kind,
      control: presentation?.control ?? (kind === "boolean" ? "checkbox" : kind === "number" ? "number" : "text"),
      min: presentation?.min,
      max: presentation?.max,
      maxLength: presentation?.maxLength,
      placeholder: presentation?.placeholder,
    }];
  });
}
