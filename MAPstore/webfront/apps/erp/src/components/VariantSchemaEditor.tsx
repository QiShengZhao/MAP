import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import type { ErpVariant } from "../api";
import { Field, inputCls, selectCls } from "./ui";

const templates = [ ["自定义", ""], ["服装 / 鞋靴", "颜色,尺码"], ["数码设备", "型号,颜色,容量"], ["美妆 / 个护", "色号,净含量"], ["家居用品", "材质,尺寸,颜色"], ["食品", "口味,净含量,包装数量"] ];
export function DimensionEditor({ value, onChange }: {value: string; onChange: (value: string) => void}) {
  const lines = value.split("\n");
  function patch(index: number, name: string, values: string) { onChange(lines.map((line, i) => i === index ? `${name}=${values}` : line).join("\n")); }
  return <div className="space-y-3">
    <Field label="品类规格模板"><select className={selectCls} defaultValue="" onChange={e => { if (e.target.value) onChange(e.target.value.split(",").map(name => `${name}=`).join("\n")); }}><option value="">选择维度模板（不填入商品选项）</option>{templates.filter(t => t[1]).map(([label, names]) => <option key={label} value={names}>{label}</option>)}</select></Field>
    {lines.map((line, index) => { const at = line.search(/[=：:]/); const name = at < 0 ? line : line.slice(0, at); const values = at < 0 ? "" : line.slice(at + 1); return <div key={index} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)_auto] items-end gap-2"><Field label={`维度 ${index + 1}`} className="mb-0"><input className={inputCls} value={name} onChange={e => patch(index, e.target.value, values)} placeholder="如颜色" /></Field><Field label={`维度 ${index + 1} 的选项`} className="mb-0"><input className={inputCls} value={values} onChange={e => patch(index, name, e.target.value)} placeholder="真实选项，用逗号分隔" /></Field><Button variant="ghost" onClick={() => onChange(lines.filter((_, i) => i !== index).join("\n"))} disabled={lines.length === 1}>移除</Button></div>; })}
    <Button variant="ghost" disabled={lines.length >= 5} onClick={() => onChange(value + "\n=")}>添加规格维度</Button>
    <p className="text-xs leading-5 text-dim">模板仅提供维度名称。请填写实际存在的选项；不售卖的组合可在预览中移除。</p>
  </div>;
}

export function VariantSchemaEditor({productId, dimensions, variants, onSaved, onClose}: {productId: string; dimensions: string[]; variants: ErpVariant[]; onSaved: () => void; onClose: () => void}) {
  const {api} = useCommerceAuth();
  const [original] = useState(() => ({option_names:[...dimensions], options:Object.fromEntries(variants.map(v => [v.id, {...v.options}]))}));
  const [names, setNames] = useState(dimensions.join(","));
  const [mapping, setMapping] = useState(original.options);
  const dims = names.split(/[,，]/).map(n => n.trim()).filter(Boolean);
  const invalid = dims.length > 5 || new Set(dims.map(n => n.toLowerCase())).size !== dims.length || variants.some(v => dims.some(n => !mapping[v.id]?.[n]?.trim())) || (!dims.length && variants.length !== 1);
  const save = useMutation({mutationFn: () => api.post(`/v1/erp/products/${productId}/variant-schema`, {option_names:dims, expected_option_names:original.option_names, expected_options:original.options, options:Object.fromEntries(variants.map(v => [v.id, Object.fromEntries(dims.map(n => [n, mapping[v.id]?.[n] || ""]))]))}), onSuccess: onSaved});
  return <fieldset disabled={save.isPending} className="mb-4 space-y-4 rounded-xl border border-accent/30 bg-surface p-4"><div><h3 className="font-semibold">调整规格结构</h3><p className="mt-1 text-xs leading-5 text-dim">为每个现有 SKU 填写新规格。编码、图片和库存保留；保存后商品转为草稿。存在未完成订单或预留库存时不能调整。</p></div>
    <Field label="新规格维度（逗号分隔）"><input className={inputCls} value={names} onChange={e => setNames(e.target.value)} placeholder="颜色,尺码；单一无规格 SKU 可留空" /></Field>
    <div className="overflow-auto"><table className="w-full text-sm"><thead><tr><th className="p-2 text-left">现有 SKU</th>{dims.map((n,i) => <th key={i} className="p-2 text-left">{n}</th>)}</tr></thead><tbody>{variants.map(v => <tr key={v.id}><td className="p-2"><b>{v.sku}</b><p className="text-xs text-dim">{Object.values(original.options[v.id]).join(" / ") || "无规格"}</p></td>{dims.map((n,i) => <td key={i} className="p-2"><input aria-label={`${v.sku} ${n}`} className={`${inputCls} min-w-28`} value={mapping[v.id]?.[n] || ""} onChange={e => setMapping({...mapping, [v.id]:{...mapping[v.id], [n]:e.target.value}})} /></td>)}</tr>)}</tbody></table></div>
    {save.isError && <p role="alert" className="text-sm text-err">{save.error instanceof Error ? save.error.message : "保存失败，请重试"}</p>}
    <div className="flex justify-end gap-2"><Button variant="ghost" onClick={onClose}>取消</Button><Button disabled={invalid || save.isPending} onClick={() => save.mutate()}>保存结构并转为草稿</Button></div>
  </fieldset>;
}
