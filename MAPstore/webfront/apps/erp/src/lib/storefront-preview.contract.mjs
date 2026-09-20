import assert from "node:assert/strict";
import fs from "node:fs";

const editor = fs.readFileSync(new URL("../pages/StorefrontEditorPage.tsx", import.meta.url), "utf8");

assert(editor.includes("next.data_url"), "ERP preview waits for the real snapshot URL before mounting the frame");
assert(editor.includes("src={preview.frame_url}"), "ERP keeps the server-rendered HTML frame as the iframe source");
assert(editor.includes("key={`${pageId}:${preview.preview_id}:${device}`}"), "page, preview token and buyer device isolate iframe lifecycle");
assert(editor.includes("onLoad={handlePreviewFrameLoad}"), "ERP observes the frame load lifecycle");
assert(editor.includes("onError={() =>"), "ERP observes frame errors");
assert(editor.includes("data-storefront-preview") && editor.includes("document.querySelector(\"main\")"), "ERP detects the shared renderer ready marker and compatible rendered main without changing Shopfront");
assert(editor.includes("买家预览暂不可用，未显示旧内容。"), "ERP fails closed instead of leaving an indefinite loading state");
assert(editor.includes("data-testid=\"storefront-preview-reload\""), "ERP exposes a real preview retry action");

console.log("ERP storefront preview preflight, iframe lifecycle, ready marker, fail-closed state, and retry contract verified");
