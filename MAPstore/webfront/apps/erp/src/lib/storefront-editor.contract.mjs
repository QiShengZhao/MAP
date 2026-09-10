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
assert.deepEqual(state.moduleConfigFields({ properties: { title: { type: "string", title: "标题" }, enabled: { type: "boolean" } } }), [{ key: "title", label: "标题", kind: "string" }, { key: "enabled", label: "enabled", kind: "boolean" }]);
assert.notEqual(state.copyModule(modules[0]).id, modules[0].id);
console.log("storefront editor ordering, schema fields, and copying verified");
