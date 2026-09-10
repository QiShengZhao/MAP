export interface StorefrontModule {
  id: string;
  type: string;
  config: Record<string, unknown>;
  visibility: { enabled: boolean; countries: string[] };
}

export interface ModuleDefinition {
  type: string;
  label: string;
  description?: string;
  default_config: Record<string, unknown>;
  schema?: Record<string, unknown>;
}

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

export function moduleConfigFields(schema?: Record<string, unknown>): Array<{ key: string; label: string; kind: string }> {
  const properties = schema?.properties;
  if (!properties || typeof properties !== "object" || Array.isArray(properties)) return [];
  return Object.entries(properties as Record<string, unknown>).flatMap(([key, value]) => {
    if (!value || typeof value !== "object" || Array.isArray(value)) return [];
    const field = value as Record<string, unknown>;
    return [{ key, label: typeof field.title === "string" ? field.title : key, kind: typeof field.type === "string" ? field.type : "string" }];
  });
}
