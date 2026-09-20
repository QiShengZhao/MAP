import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = readFileSync(new URL("./OpeningReadinessChecklist.tsx", import.meta.url), "utf8");

assert.match(source, /retry:\s*false/, "readiness requests must not silently retry and overwrite the reported backend outcome");
assert.match(source, /type="button" disabled=\{query\.isFetching\} onClick=\{\(\) => \{ if \(!query\.isFetching\) void query\.refetch\(\); \}\}>刷新事实/, "refresh must prevent a duplicate request while one is active");
assert.match(source, /onSubmit=\{e => \{ e\.preventDefault\(\); if \(query\.isFetching\) return;/, "scope submission must not issue a duplicate request while one is active");
assert.match(source, /role="alert"/, "backend failure must be announced accessibly");
assert.match(source, /aria-label="重新读取开店准备状态"/, "backend failure must expose a named retry control");
assert.match(source, /重新读取<\/Button>/, "backend failure must render a retry control rather than only instructing the user to refresh");
assert.match(source, /\{query\.data && <>/, "a failed refetch must retain the last known readiness facts when React Query preserves data");
assert.match(source, /上次成功核对时间（最新读取失败）/, "retained facts must be marked stale after a failed refetch");
assert.match(source, /不计算完成率/, "the UI must explicitly avoid calculating completion from readiness facts");
assert.doesNotMatch(source, /已完成|全部完成/, "the UI must not infer or display completion beyond backend readiness facts");

console.log("opening readiness checklist contract: accessible retry, request de-duplication, stale-fact preservation, and no completion inference passed");
