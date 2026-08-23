const SENSITIVE_KEY = /(?:token|password|secret|credential|authorization|cookie|api[\s_-]*key|private[\s_-]*key|access[\s_-]*key)/i;
const USERINFO = /([a-z][a-z0-9+.-]*:\/\/)([^\s/@]+)@/gi;
const INLINE_VALUE = /((?:token|password|secret|credential|authorization|cookie|api[\s_-]*key|private[\s_-]*key|access[\s_-]*key)\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;}]+)/gi;
const BEARER_VALUE = /(bearer\s+)[^\s,;}]+/gi;

function redactString(value: string): string {
  return value
    .replace(USERINFO, "$1[redacted]@")
    .replace(INLINE_VALUE, "$1[redacted]")
    .replace(BEARER_VALUE, "$1[redacted]");
}

function normalizedKey(key: string): string {
  return key.trim().toLowerCase().replace(/[\s_-]+/g, "");
}

/** Recursively produces values safe for display and error messages. */
export function redactForDisplay(value: unknown): unknown {
  if (typeof value === "string") return redactString(value);
  if (Array.isArray(value)) return value.map(redactForDisplay);
  if (value && typeof value === "object") {
    const output: Record<string, unknown> = {};
    for (const [key, nested] of Object.entries(value)) {
      if (normalizedKey(key) === "secretref") output[key] = "reference present";
      else if (SENSITIVE_KEY.test(key)) output[key] = "[redacted]";
      else output[key] = redactForDisplay(nested);
    }
    return output;
  }
  return value;
}

export function redactErrorBody(value: unknown): string {
  const safe = redactForDisplay(value);
  if (typeof safe === "string") return safe;
  try {
    return JSON.stringify(safe);
  } catch {
    return "Agent API error (unserializable body)";
  }
}
