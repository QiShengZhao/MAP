import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../../../..");
const read = (relative) => fs.readFileSync(path.join(repo, relative), "utf8");
const provider = read("MAPstore/webfront/packages/shared/src/auth/AuthProvider.tsx");
const endpoints = read("MAPstore/webfront/packages/shared/src/api/endpoints.ts");
const client = read("MAPstore/webfront/packages/shared/src/api/client.ts");
const login = read("MAPstore/webfront/apps/erp/src/pages/LoginPage.tsx");

assert(provider.includes("sendEmailCode: (email: string)") && provider.includes("code: string) => Promise<LoginResponse>"), "auth context must expose a required verification code");
assert(provider.includes("loginWithCode: (email: string, code: string)") && endpoints.includes('"/v1/auth/login-code"'), "existing users need the production OTP login path");
assert(endpoints.includes('"/v1/auth/email-code"') && endpoints.includes("{ email }") && endpoints.includes("anonymous: true"), "email-code endpoint must be anonymous and send only email");
assert(endpoints.includes("tenant_name: tenantName, code") && !endpoints.includes('code = ""'), "registration must carry a non-optional code");
assert(client.includes("proxyHtml") && client.includes("detail: proxyHtml ? undefined"), "HTML gateway responses must be sanitized in message and detail");
assert(login.includes('role="tablist"') && login.includes('role="tabpanel"') && login.includes('role="alert"'), "auth mode and errors need accessible semantics");
assert(login.includes('autoComplete="one-time-code"') && login.includes('pattern="[0-9]{6}"') && login.includes("maxLength={6}"), "verification input needs a six-digit accessible contract");
assert(login.includes("code.length !== 6") && login.includes("code.trim()"), "registration must remain disabled until six digits are present");
assert(login.includes('"验证码登录"') && login.includes("loginWithCode(e, code.trim())"), "ERP must expose OTP login without weakening password login");
console.log("registration frontend contract verified");
