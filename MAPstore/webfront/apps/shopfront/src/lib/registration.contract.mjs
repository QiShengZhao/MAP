/* Run with: node src/lib/registration.contract.mjs */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const client = fs.readFileSync(path.join(root, "api/client.ts"), "utf8");
const page = fs.readFileSync(path.join(root, "pages/shop.tsx"), "utf8");

if (!client.includes('"/v1/auth/email-code"')) throw new Error("shopfront must request the canonical email-code endpoint");
if (client.includes('"/v1/auth/request-code"')) throw new Error("obsolete request-code endpoint must not remain");
if (!client.includes("code: string")) throw new Error("register payload must require the verification code");
if (!client.includes("req<{ user_id: string; tenant_id: string }>")) throw new Error("register must model the non-session response");
const registerBlock = client.slice(client.indexOf("register:"), client.indexOf("requestEmailCode:"));
if (registerBlock.includes("session.set")) throw new Error("registration must not fabricate a session");
for (const marker of ["shopApi.requestEmailCode", 'setTab("login")', 'autoComplete="one-time-code"', 'pattern="[0-9]{6}"', "codeSeconds"]) {
  if (!page.includes(marker)) throw new Error(`registration UI missing ${marker}`);
}
if (!page.includes("shopApi.register({") || !page.includes("code }")) throw new Error("registration UI must submit the code");

console.log("shopfront registration contract: ok");
