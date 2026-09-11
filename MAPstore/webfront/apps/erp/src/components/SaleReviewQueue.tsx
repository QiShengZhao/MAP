import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Button } from '@shop/shared';
import { useCommerceAuth } from '../commerceAuth';
import { Card, inputCls } from './ui';

type Row = {id:string;tenant_id:string;name:string;active:boolean;review:{status:string;note?:string};sale_policy:Record<string,unknown>;certifications:Array<{type:string;number:string;markets:string[];expires_at?:string;document_key?:string;document_name?:string}>};
export function SaleReviewQueue() {
  const {api,session,isPlatformAdmin}=useCommerceAuth();
  const [offset,setOffset]=useState(0), [note,setNote]=useState(''), [message,setMessage]=useState(''), [busy,setBusy]=useState(false);
  const query=useQuery({queryKey:['sale-review-queue',offset],enabled:isPlatformAdmin,queryFn:()=>api.get<{items:Row[];has_more:boolean}>(`/v1/shop/catalog-admin/sale-reviews?offset=${offset}`)});
  if (!isPlatformAdmin) return null;
  async function review(row:Row,approved:boolean) {
    setBusy(true);setMessage('');
    try {await api.post(`/v1/shop/catalog-admin/products/${row.id}/sale-review`,{tenant_id:row.tenant_id,approved,note});setMessage('审核记录已保存；商家通过上架校验后可发布');await query.refetch();}
    catch(e) {setMessage(e instanceof Error?e.message:'审核失败');} finally {setBusy(false);}
  }
  async function download(row:Row,cert:Row['certifications'][number]) {
    setMessage('');
    try {const id=cert.document_key?.split('/').pop();if(!id) throw new Error('尚未上传证明文件');
      const response=await fetch(`/v1/erp/products/${row.id}/compliance-files/${encodeURIComponent(id)}?tenant_id=${encodeURIComponent(row.tenant_id)}`,{headers:{Authorization:`Bearer ${session?.accessToken || ''}`}});
      if(!response.ok) throw new Error('证明文件读取失败');const url=URL.createObjectURL(await response.blob());const a=document.createElement('a');a.href=url;a.download=cert.document_name || 'document';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
    } catch(e) {setMessage(e instanceof Error?e.message:'读取失败');}
  }
  return <Card title="平台商品资质审核"><p className="text-sm text-muted">核对商品、目标市场与附件。批准记录绑定当前资料，修改资料后需重新审核。</p>
    <input aria-label="审核意见" className={inputCls} value={note} onChange={e=>setNote(e.target.value)} placeholder="填写审核依据或退回原因" maxLength={2000}/>
    {query.isLoading&&<p>正在读取审核队列…</p>}{query.isError&&<button onClick={()=>query.refetch()}>读取失败，重试</button>}
    {query.data?.items.map(row=><details key={row.id} className="my-3 rounded-lg border border-border p-3"><summary>{row.name} · {row.review.status} · {row.active?'已上架':'草稿'}</summary><p className="text-sm">商家：{row.tenant_id} · {row.review.note}</p><dl className="text-sm">{Object.entries(row.sale_policy).filter(([key])=>['regulated_category','markets','shipping_flags','minimum_shelf_life_days'].includes(key)).map(([key,value])=><div key={key}><dt>{({regulated_category:'监管类别',markets:'销售国家',shipping_flags:'运输属性',minimum_shelf_life_days:'最低剩余效期'} as Record<string,string>)[key]}</dt><dd>{Array.isArray(value)?value.join('、'):String(value)}</dd></div>)}</dl>
      {row.certifications.map((cert,i)=><div key={i} className="py-2 text-sm">{cert.type} · {cert.number} · {cert.markets.join('、')} · {cert.expires_at || '未填写有效期'} <button className="underline" onClick={()=>download(row,cert)}>查看证明文件</button></div>)}
      <div className="flex gap-2"><Button disabled={busy||!note.trim()} onClick={()=>review(row,true)}>批准当前资料</Button><Button disabled={busy||!note.trim()} onClick={()=>review(row,false)}>退回并下架</Button></div>
    </details>)}{query.data?.items.length===0&&<p>暂无审核商品</p>}
    <div className="flex gap-2"><Button disabled={offset===0} onClick={()=>setOffset(Math.max(0,offset-50))}>上一页</Button><Button disabled={!query.data?.has_more} onClick={()=>setOffset(offset+50)}>下一页</Button></div>{message&&<p role="status">{message}</p>}
  </Card>;
}
