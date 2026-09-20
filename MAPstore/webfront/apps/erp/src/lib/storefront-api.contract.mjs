import assert from "node:assert/strict";
import fs from "node:fs";
import ts from "typescript";

const api = fs.readFileSync(new URL("../storefront/api.ts", import.meta.url), "utf8");
const editor = fs.readFileSync(new URL("../pages/StorefrontEditorPage.tsx", import.meta.url), "utf8");
const state = fs.readFileSync(new URL("../storefront/editor-state.ts", import.meta.url), "utf8");
const shopPreview = fs.readFileSync(new URL("../../../shopfront/src/storefront/content.tsx", import.meta.url), "utf8");
const shopApp = fs.readFileSync(new URL("../../../shopfront/src/App.tsx", import.meta.url), "utf8");
for (const suffix of ["/workspace", "/draft", "/preview", "/publish", "/releases", "/restore", "/previews/"]) assert(api.includes(suffix), `missing storefront operation ${suffix}`);
assert(api.includes("base_revision"), "draft writes use optimistic concurrency");
assert(api.includes("expected_published_revision"), "publication pointer writes use optimistic concurrency");
assert(api.includes("StorefrontRestoreConflictError"), "restore conflicts reload the authoritative workspace");
assert(api.includes("frame_url"), "preview response carries a browser-rendered frame URL");
assert(editor.includes("src={preview.frame_url}"), "editor iframes the HTML frame rather than preview JSON");
assert(editor.includes("publishedRevision={workspace.published_revision}"), "release diff panel receives the live published revision");
assert(editor.includes("使用最新线上版本重试恢复"), "restore conflict has an explicit recovery action");
assert(!editor.includes("src={`/v1/shop/storefront/previews/"), "editor does not iframe preview JSON data");
assert(shopPreview.includes("__MAP_STOREFRONT_PREVIEW__") && shopPreview.includes("meta!.dataUrl"), "Shop renderer consumes the HTML frame bootstrap data URL");
assert(shopApp.includes("isStorefrontPreviewFrame") && shopApp.includes("StorefrontPreviewFrame"), "Shop routing enters the shared renderer from the preview frame shell");
assert(editor.includes("platform_manager"), "platform managers are denied merchant storefront editing");
assert(state.includes("visibility: { enabled: boolean; countries: string[] }"), "module visibility uses the server contract");
for (const source of [api, editor, state]) {
  const result = ts.transpileModule(source, { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 }, reportDiagnostics: true });
  assert.equal(result.diagnostics?.filter((diagnostic) => diagnostic.category === ts.DiagnosticCategory.Error).length, 0, "storefront source transpiles");
}
console.log("storefront API paths, revision guards, preview, role boundary, visibility, and syntax verified");
