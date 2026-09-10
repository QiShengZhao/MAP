import assert from "node:assert/strict";
import fs from "node:fs";
import ts from "typescript";

const source = fs.readFileSync(new URL("../pages/ProductsPage.tsx", import.meta.url), "utf8");
const tree = ts.createSourceFile("ProductsPage.tsx", source, ts.ScriptTarget.ES2022, true, ts.ScriptKind.TSX);
const names = ["parseMatrixDimensions", "matrixSize", "matrixCombinations", "matrixSourceErrors", "variantReadiness"];
const helpers = tree.statements.filter((statement) =>
  (ts.isFunctionDeclaration(statement) && names.includes(statement.name?.text)) ||
  (ts.isVariableStatement(statement) && statement.declarationList.declarations.some((declaration) => declaration.name.getText(tree) === "SKU_RE")),
).map((statement) => statement.getText(tree)).join("\n");
assert.equal(helpers.match(/function /g)?.length, names.length);
const compiled = ts.transpileModule(`${helpers}\nexport { ${names.join(", ")} };`, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
}).outputText;
const { parseMatrixDimensions, matrixSize, matrixCombinations, matrixSourceErrors, variantReadiness } =
  await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);

const dimensions = parseMatrixDimensions("颜色=黑色,白色\n尺寸：S，M，L");
assert.equal(matrixSize(dimensions), 6);
assert.equal(matrixCombinations(dimensions).length, 6);
assert.deepEqual(matrixCombinations(dimensions)[0], { 颜色: "黑色", 尺寸: "S" });
assert.deepEqual(matrixSourceErrors("颜色=黑色,白色\n尺寸：S，M，L"), []);
assert.deepEqual(parseMatrixDimensions("比例=1:2,1:3")[0].values, ["1:2", "1:3"]);
assert.equal(matrixSize([]), 0);
assert.deepEqual(matrixCombinations([]), []);
assert(matrixSourceErrors("").length);
assert(matrixSourceErrors("颜色=").length);
assert(matrixSourceErrors("Color=Red,red").some((message) => message.includes("重复")));
assert(matrixSourceErrors("Color=Red\ncolor=Blue").some((message) => message.includes("重复")));
assert(matrixSourceErrors(Array.from({ length: 6 }, (_, index) => `维度${index}=选项`).join("\n")).some((message) => message.includes("5")));
const huge = Array.from({ length: 5 }, (_, index) => `维度${index}=${Array.from({ length: 100 }, (_, value) => value).join(",")}`).join("\n");
assert.equal(matrixSize(parseMatrixDimensions(huge)), 10_000_000_000);
assert.deepEqual(matrixCombinations(parseMatrixDimensions(huge)), []);
assert(matrixSourceErrors(huge).some((message) => message.includes("100")));
const variant = { sku: "TEE-S", options: { Size: "S" }, price_cents: 0, stock: 6, safety_stock: 5, image_url: "/product.png", active: true };
assert.deepEqual(variantReadiness(variant, ["Size"], 1000), { blocking: [], warnings: [] });
assert(variantReadiness(variant, ["Size"], 0).blocking.includes("缺少有效售价"));
assert(variantReadiness(variant, ["Color"], 1000).blocking.includes("缺少Color"));
assert(variantReadiness({ ...variant, stock: 0, image_url: "" }, ["Size"], 1000).warnings.includes("未配置规格图"));
assert.match(source, /createVariantMatrix\(detailId/);
assert.match(source, /fieldset disabled=\{createMatrix\.isPending\}/);
assert.match(source, /setMatrixError\(e instanceof Error/);
const navigation = fs.readFileSync(new URL("../navigation.tsx", import.meta.url), "utf8");
assert(!navigation.includes('route: "/b2b"'), "Retail navigation and command search must not expose wholesale pricing");
console.log("SKU matrix: parser, size guard, duplicate dimensions/options, readiness and submission contract passed");
