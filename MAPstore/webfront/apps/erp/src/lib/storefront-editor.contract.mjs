import assert from "node:assert/strict";
import fs from "node:fs";
import ts from "typescript";

const source = fs.readFileSync(new URL("../storefront/editor-state.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } });
const state = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);
const modules = [{ id: "one", type: "hero", config: { title: "A" }, visibility: { enabled: true, countries: [] } }, { id: "two", type: "collection", config: {}, visibility: { enabled: true, countries: [] } }];
assert.deepEqual(state.moveModule(modules, 0, 1).map((item) => item.id), ["two", "one"]);
assert.equal(state.moveModule(modules, 0, 4), modules);
assert.deepEqual(state.replaceModule(modules, { ...modules[1], visibility: { enabled: false, countries: [] } }).map((item) => item.visibility.enabled), [true, false]);
assert.deepEqual(state.moduleConfigFields({ properties: { title: { type: "string", title: "Title" }, enabled: { type: "boolean" } } }), [
  { key: "title", label: "标题", help: "显示在模块标题位置，最多 500 个字符。", kind: "string", control: "text", min: undefined, max: undefined, maxLength: 500, placeholder: undefined },
  { key: "enabled", label: "enabled", help: undefined, kind: "boolean", control: "checkbox", min: undefined, max: undefined, maxLength: undefined, placeholder: undefined },
]);
const fieldMap = Object.fromEntries(state.moduleConfigFields({ properties: {
  subtitle: { type: "string" }, image_url: { type: "string" }, cta_url: { type: "string" }, text: { type: "string" }, category_id: { type: "string" }, limit: { type: "number" },
} }).map((field) => [field.key, field]));
assert.deepEqual(fieldMap.subtitle, { key: "subtitle", label: "副标题", help: "显示在主标题下方的补充说明，最多 500 个字符。", kind: "string", control: "text", min: undefined, max: undefined, maxLength: 500, placeholder: undefined });
assert.equal(fieldMap.image_url.control, "url");
assert.match(fieldMap.image_url.help, /以 \/ 开头的站内相对路径/);
assert.equal(fieldMap.cta_url.control, "url");
assert.equal(fieldMap.text.control, "textarea");
assert.equal(fieldMap.text.maxLength, 12_000);
assert.equal(fieldMap.category_id.label, "商品分类 ID");
assert.deepEqual([fieldMap.limit.control, fieldMap.limit.min, fieldMap.limit.max], ["number", 1, 48]);
assert.notEqual(state.copyModule(modules[0]).id, modules[0].id);
console.log("storefront editor ordering, schema fields, and copying verified");
