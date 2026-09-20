import type { JwtPayload } from "../types";

/** 解码 JWT 载荷（不校验签名，仅取 tid/role/padm 等前端展示用信息）。 */
export function decodeJwt(token: string): JwtPayload | null {
  try {
    const part = token.split(".")[1];
    const b64 = part.replace(/-/g, "+").replace(/_/g, "/");
    const json = decodeURIComponent(
      atob(b64)
        .split("")
        .map((c) => "%" + c.charCodeAt(0).toString(16).padStart(2, "0"))
        .join(""),
    );
    return JSON.parse(json) as JwtPayload;
  } catch {
    return null;
  }
}
