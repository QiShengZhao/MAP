import { LotReceipts } from "./LotReceipts";
import { useEffect, useState } from 'react';
import { Button } from '@shop/shared';
import { useCommerceAuth } from '../commerceAuth';
import { Field, inputCls, selectCls } from './ui';

type CustomField = { key: string; label: string; kind: 'text' | 'choice'; required: boolean; max_length: number; choices: string[] };
type Policy = { kind?: string; regulated_category?: string; markets?: string[]; shipping_flags?: string[]; lot_tracking?: boolean; minimum_shelf_life_days?: number; production_days?: number; custom_fields?: CustomField[]; digital_name?: string; interval?: string; interval_count?: number; sale_starts_at?: string; sale_ends_at?: string; dispatch_by?: string; preorder_capacity?: number };
type Certificate = { type: string; number: string; markets: string[]; expires_at?: string; document_key?: string; document_sha256?: string; document_name?: string };
const kinds = [['physical', '现货实物'], ['digital', '数字文件'], ['subscription', '定期订阅内容'], ['custom', '定制实物'], ['preorder', '预售实物']];
const split = (s: string) => s.split(/[,，\s]+/).filter(Boolean);
const toLocal = (value?: string) => value ? new Date(new Date(value).getTime() - new Date(value).getTimezoneOffset() * 60000).toISOString().slice(0,16) : '';

export function ProductSalePolicy({ id, product, refresh, onDirtyChange }: { id: string; product: Record<string, unknown>; refresh: () => unknown; onDirtyChange?: (dirty: boolean) => void }) {
  const { api, session } = useCommerceAuth();
  const [cfg, setCfg] = useState<Policy>((product.sale_policy || {}) as Policy);
  const [certs, setCerts] = useState<Certificate[]>((product.certifications || []) as Certificate[]);
  const [baseline, setBaseline] = useState(JSON.stringify([product.sale_policy || {}, product.certifications || []]));
  const [version, setVersion] = useState(product.edit_version);
  const dirty = JSON.stringify([cfg, certs]) !== baseline;
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);
  const [busy, setBusy] = useState(false), [message, setMessage] = useState('');
  const [note, setNote] = useState('');
  useEffect(() => { if (!dirty) {
    setCfg((product.sale_policy || {}) as Policy); setCerts((product.certifications || []) as Certificate[]);
    setBaseline(JSON.stringify([product.sale_policy || {}, product.certifications || []])); setVersion(product.edit_version);
  } }, [id, product]);
  const kind = cfg.kind || 'physical';
  const physical = !['digital', 'subscription'].includes(kind);
  const change = (key: keyof Policy, value: unknown) => setCfg(old => ({ ...old, [key]: value }));
  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true); setMessage('');
    try { await fn(); await refresh(); setMessage('已保存'); }
    catch (error) { setMessage(error instanceof Error ? error.message : '保存失败'); }
    finally { setBusy(false); }
  };
  const review = product.sale_review as { status?: string; note?: string } | undefined;
  return <fieldset disabled={busy} className="min-w-0 space-y-4 rounded-xl border border-border bg-panel p-5">
    <h3 className="font-semibold">销售与交付规则</h3>
    <p className="text-sm text-dim">先保存草稿，再补齐交付文件或商品资质，最后在基本信息中上架。更改商品或资质后需要重新审核。</p>
    <div className="grid gap-3 sm:grid-cols-2">
      <Field label="销售类型"><select disabled={busy} className={selectCls} value={kind} onChange={e => { if (window.confirm('切换销售类型将清除原类型专属字段；销售国家和运输属性会保留。确认切换？')) setCfg({kind:e.target.value, markets:cfg.markets, regulated_category:cfg.regulated_category, shipping_flags:cfg.shipping_flags, lot_tracking:cfg.lot_tracking, minimum_shelf_life_days:cfg.minimum_shelf_life_days}); }}>{kinds.map(([k,l])=><option key={k} value={k}>{l}</option>)}</select></Field>
      <Field label="允许销售的国家（两位代码，逗号分隔）"><input className={inputCls} value={(cfg.markets || []).join(',')} onChange={e=>change('markets',split(e.target.value.toUpperCase()))} placeholder="US,DE,GB" /></Field>
      {physical && <>
        <Field label="商品监管分类"><select className={selectCls} value={cfg.regulated_category || 'none'} onChange={e=>change('regulated_category',e.target.value)}>{[['none','普通商品'],['food','食品'],['cosmetic','化妆品'],['supplement','营养补充剂'],['medical_device','医疗器械']].map(([k,l])=><option key={k} value={k}>{l}</option>)}</select></Field>
        <fieldset><legend className="mb-2 text-sm">运输属性</legend>{[['battery','含电池'],['liquid','含液体']].map(([k,l])=><label key={k} className="mr-4"><input type="checkbox" checked={(cfg.shipping_flags || []).includes(k)} onChange={e=>change('shipping_flags',e.target.checked?[...(cfg.shipping_flags||[]),k]:(cfg.shipping_flags||[]).filter(x=>x!==k))}/> {l}</label>)}</fieldset>
        <label><input type="checkbox" checked={cfg.lot_tracking || false} onChange={e=>change('lot_tracking',e.target.checked)}/> 按批次与效期出库</label>
        <Field label="出库时最少剩余保质天数"><input className={inputCls} type="number" min="0" max="3650" value={cfg.minimum_shelf_life_days || 0} onChange={e=>change('minimum_shelf_life_days',Number(e.target.value))}/></Field>
      </>}
      {kind==='custom' && <Field label="承诺制作天数"><input className={inputCls} type="number" min="1" max="365" value={cfg.production_days || 0} onChange={e=>change('production_days',Number(e.target.value))}/></Field>}
      {kind==='subscription' && <><Field label="计费周期"><select className={selectCls} value={cfg.interval || 'month'} onChange={e=>change('interval',e.target.value)}><option value="month">月</option><option value="year">年</option></select></Field><Field label="每隔几个周期计费"><input className={inputCls} type="number" min="1" max={cfg.interval==='year'?3:12} value={cfg.interval_count || 1} onChange={e=>change('interval_count',Number(e.target.value))}/></Field></>}
      {kind==='preorder' && <>{(['sale_starts_at','sale_ends_at','dispatch_by'] as const).map((key,i)=><Field key={key} label={['预售开始','预售结束','最迟发货'][i]}><input className={inputCls} type="datetime-local" value={toLocal(cfg[key])} onChange={e=>change(key,e.target.value?new Date(e.target.value).toISOString():null)}/></Field>)}<Field label="预售总名额（不增加现货库存）"><input className={inputCls} type="number" min="1" value={cfg.preorder_capacity || 0} onChange={e=>change('preorder_capacity',Number(e.target.value))}/></Field></>}
    </div>
    {kind==='custom' && <div className="space-y-3"><h4>买家填写内容</h4>{(cfg.custom_fields||[]).map((f,i)=><div key={i} className="grid gap-2 sm:grid-cols-3">
      <input aria-label="字段标识" placeholder="engraving" className={inputCls} value={f.key} onChange={e=>change('custom_fields',cfg.custom_fields!.map((x,j)=>j===i?{...x,key:e.target.value}:x))}/>
      <input aria-label="买家看到的名称" placeholder="刻字内容" className={inputCls} value={f.label} onChange={e=>change('custom_fields',cfg.custom_fields!.map((x,j)=>j===i?{...x,label:e.target.value}:x))}/>
      <select aria-label="填写方式" className={selectCls} value={f.kind} onChange={e=>change('custom_fields',cfg.custom_fields!.map((x,j)=>j===i?{...x,kind:e.target.value}:x))}><option value="text">文字</option><option value="choice">选项</option></select>
      {f.kind==='choice'&&<input aria-label="可选值" placeholder="选项，逗号分隔" className={inputCls} value={f.choices.join(',')} onChange={e=>change('custom_fields',cfg.custom_fields!.map((x,j)=>j===i?{...x,choices:e.target.value.split(',')}:x))}/>}
      <label><input type="checkbox" checked={f.required} onChange={e=>change('custom_fields',cfg.custom_fields!.map((x,j)=>j===i?{...x,required:e.target.checked}:x))}/> 必填</label>
      <Button variant="ghost" onClick={()=>change('custom_fields',cfg.custom_fields!.filter((_,j)=>j!==i))}>移除</Button>
    </div>)}<Button variant="ghost" onClick={()=>change('custom_fields',[...(cfg.custom_fields||[]),{key:`field_${(cfg.custom_fields||[]).length+1}`,label:'',kind:'text',required:true,max_length:200,choices:[]}])}>添加定制字段</Button></div>}
    {physical && <div className="space-y-2"><h4>商品与运输证明</h4>{certs.map((c,i)=><div key={i} className="grid gap-2 sm:grid-cols-4"><input aria-label="证明类型" className={inputCls} placeholder="证明类型" value={c.type} onChange={e=>setCerts(certs.map((x,j)=>i===j?{...x,type:e.target.value}:x))}/><input aria-label="证明编号" className={inputCls} placeholder="证明编号" value={c.number} onChange={e=>setCerts(certs.map((x,j)=>i===j?{...x,number:e.target.value}:x))}/><input aria-label="证明覆盖国家" className={inputCls} placeholder="US,DE" value={c.markets.join(',')} onChange={e=>setCerts(certs.map((x,j)=>i===j?{...x,markets:split(e.target.value.toUpperCase())}:x))}/><input aria-label="证明到期日" className={inputCls} type="date" value={c.expires_at||''} onChange={e=>setCerts(certs.map((x,j)=>i===j?{...x,expires_at:e.target.value}:x))}/><label className="text-xs">上传证明文件<input aria-label="上传证明文件" type="file" disabled={busy} onChange={async e=>{const file=e.target.files?.[0];if(!file)return;setBusy(true);try{const form=new FormData();form.append('file',file);const response=await fetch(api.url(`/v1/erp/products/${id}/compliance-files`),{method:'POST',headers:{Authorization:`Bearer ${api.accessToken()}`},body:form});const data=await response.json();if(!response.ok)throw new Error(data.detail);setCerts(old=>old.map((x,j)=>j===i?{...x,...data}:x));setMessage('证明已上传，请保存草稿');}catch(error){setMessage(error instanceof Error?error.message:'上传失败');}finally{setBusy(false);}}}/>{c.document_name}</label>
      {c.document_key && <Button variant="ghost" disabled={busy} onClick={()=>run(async()=>{const response=await fetch(api.url(`/v1/erp/products/${id}/compliance-files/${c.document_key!.split('/').pop()}`),{headers:{Authorization:`Bearer ${api.accessToken()}`}});if(!response.ok)throw new Error('请先保存草稿再查看文件');const url=URL.createObjectURL(await response.blob());const a=document.createElement('a');a.href=url;a.download=c.document_name||'document';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);})}>下载核验</Button>}
      <Button variant="ghost" onClick={()=>setCerts(certs.filter((_,j)=>j!==i))}>移除</Button></div>)}<Button variant="ghost" onClick={()=>setCerts([...certs,{type:'',number:'',markets:[]}])}>添加证明</Button><p className="text-xs text-dim">在下方录入批次库存；到物流管理的承运商表单选择可承运的电池、液体与目的地，并填写批准的运输申报码。</p></div>}
    {Boolean(product.active) && <p role="alert" className="text-sm text-warn">此商品正在商城上架。保存规则会立即下架，完成检查后需重新上架。</p>}
    <Button disabled={busy || !dirty} onClick={()=>run(async()=>{ await api.put(`/v1/erp/products/${id}`,{sale_policy:cfg,certifications:certs,active:false,expected_version:version}); setBaseline(JSON.stringify([cfg,certs])); onDirtyChange?.(false); })}>保存规则并转为下架草稿</Button>
    <Button variant="ghost" disabled={busy || !dirty} onClick={()=>{setCfg((product.sale_policy || {}) as Policy);setCerts((product.certifications || []) as Certificate[]);setBaseline(JSON.stringify([product.sale_policy || {},product.certifications || []]));setVersion(product.edit_version);}}>取消修改</Button>
    {!physical && <div className="space-y-2"><p>交付文件：{cfg.digital_name || '未上传'} · 最大 10 MB</p><input aria-label="上传私有交付文件" type="file" disabled={busy} onChange={e=>{const file=e.target.files?.[0];if(file)void run(async()=>{const form=new FormData();form.append('file',file);const res=await fetch(api.url(`/v1/erp/products/${id}/delivery-file`),{method:'POST',headers:{Authorization:`Bearer ${api.accessToken()}`},body:form});if(!res.ok)throw new Error((await res.json()).detail);});}}/><p className="text-xs text-dim">先保存数字商品规则，再上传文件。旧订单保留购买版本；订阅仅在当前周期已付费时开放下载。</p></div>}
    {cfg.lot_tracking && <LotReceipts productId={id} />}
    <p className="text-sm">审核：{review?.status || '未审核'} {review?.note || ''}</p>
    {session?.isPlatformAdmin && <div className="flex flex-wrap gap-2"><input aria-label="审核说明" className={inputCls} value={note} onChange={e=>setNote(e.target.value)} placeholder="核验资料与销售范围后填写说明"/>{[true,false].map(approved=><Button key={String(approved)} disabled={busy||!note.trim()} onClick={()=>run(()=>api.post(`/v1/shop/catalog-admin/products/${id}/sale-review`,{tenant_id:session.tenantId,approved,note}))}>{approved?'批准资料':'驳回并下架'}</Button>)}</div>}
    {message && <p role="status" className="text-sm">{message}</p>}
  </fieldset>;
}
