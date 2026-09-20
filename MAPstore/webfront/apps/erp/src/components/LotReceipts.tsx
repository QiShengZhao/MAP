import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Button } from '@shop/shared';
import { useCommerceAuth } from '../commerceAuth';
import { erpApi } from '../api';
import { Field, inputCls, selectCls } from './ui';

export function LotReceipts({ productId }: { productId: string }) {
  const { api }=useCommerceAuth();
  const [form,setForm]=useState({variant_id:'',warehouse_id:'',lot_no:'',qty:1,expires_at:'',existing_stock:false});
  const [message,setMessage]=useState('');
  const detail=useQuery({queryKey:['lot-product',productId],queryFn:()=>erpApi(api).product(productId),enabled:!!productId});
  const warehouses=useQuery({queryKey:['lot-warehouses'],queryFn:()=>api.get<{warehouses:Array<{id:string;name:string}>}>('/v1/erp/warehouses')});
  const lots=useQuery({queryKey:['product-lots',productId],queryFn:()=>api.get<{lots:Array<{id:string;lot_no:string;warehouse_id:string;variant_id:string;qty:number;locked_qty:number;expires_at:string}>}>(`/v1/erp/inventory-integrity/lots?product_id=${encodeURIComponent(productId)}`),enabled:!!productId});
  const receive=useMutation({mutationFn:()=>api.post('/v1/erp/inventory-integrity/lots/receive',{...form,product_id:productId,expires_at:new Date(form.expires_at).toISOString()}),onSuccess:()=>{setMessage('批次已保存，库存同步已入队');void lots.refetch();},onError:(e)=>setMessage(e instanceof Error?e.message:'入库失败')});
  return <div className="space-y-3 rounded-xl border border-border p-4"><h4 className="font-semibold">批次入库与效期</h4><div className="grid gap-3 sm:grid-cols-2">
    <Field label="仓库"><select className={selectCls} value={form.warehouse_id} onChange={e=>setForm({...form,warehouse_id:e.target.value})}><option value="">请选择</option>{warehouses.data?.warehouses?.map(w=><option key={w.id} value={w.id}>{w.name}</option>)}</select></Field>
    <Field label="SKU"><select className={selectCls} value={form.variant_id} onChange={e=>setForm({...form,variant_id:e.target.value})}><option value="">{detail.data?.variants.length?'请选择规格':'无规格商品'}</option>{detail.data?.variants.map(v=><option key={v.id} value={v.id}>{v.sku} · {Object.values(v.options).join(' / ')}</option>)}</select></Field>
    <Field label="批次号（重复提交同一批次不会重复入库）"><input className={inputCls} value={form.lot_no} onChange={e=>setForm({...form,lot_no:e.target.value})}/></Field>
    <Field label="数量"><input className={inputCls} type="number" min="1" value={form.qty} onChange={e=>setForm({...form,qty:Number(e.target.value)})}/></Field>
    <Field label="失效时间（本地时间）"><input className={inputCls} type="datetime-local" value={form.expires_at} onChange={e=>setForm({...form,expires_at:e.target.value})}/></Field>
    <label><input type="checkbox" checked={form.existing_stock} onChange={e=>setForm({...form,existing_stock:e.target.checked})}/> 为已有实物库存补齐批次，不增加库存</label>
  </div><Button disabled={!productId||!form.warehouse_id||!form.lot_no||!form.expires_at||receive.isPending} onClick={()=>receive.mutate()}>保存批次</Button>{message&&<p role="status">{message}</p>}
  {lots.isError&&<p role="alert">批次读取失败 <button onClick={()=>lots.refetch()}>重试</button></p>}
  <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr><th>批次</th><th>仓库</th><th>数量 / 已分配</th><th>失效时间</th></tr></thead><tbody>{lots.data?.lots.map(l=><tr key={l.id}><td>{l.lot_no}</td><td>{warehouses.data?.warehouses.find(w=>w.id===l.warehouse_id)?.name || '待分配仓库'}</td><td>{l.qty} / {l.locked_qty}</td><td>{l.expires_at?new Date(l.expires_at+'Z').toLocaleString():'未填写'}</td></tr>)}</tbody></table></div></div>;
}
