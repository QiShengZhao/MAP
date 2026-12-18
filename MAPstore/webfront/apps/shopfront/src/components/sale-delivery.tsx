import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { shopApi } from '@/api/client';
import { guestOrderStore } from '@/api/session';
import type { OrderSummary } from '@/api/types';
import { useI18n } from '@/i18n';
import { money } from '@/lib/format';

export function SaleDelivery({ order }: { order: OrderSummary }) {
  const { t, lang } = useI18n();
  const token = guestOrderStore.get().find(x=>x.order_no===order.order_no)?.token || '';
  const [busy,setBusy]=useState(false), [error,setError]=useState('');
  const subscription = order.items?.some(i=>i.sale_policy?.kind==='subscription');
  const paid = ['paid','partially_shipped','shipped','delivered'].includes(order.status);
  const status = useQuery({queryKey:['subscription',order.id], queryFn:()=>shopApi.subscriptionAction(order.id,'',token),enabled:!!subscription && paid,retry:false});
  const run = async (task:()=>Promise<unknown>) => {setBusy(true);setError('');try {await task();}catch(e){setError(e instanceof Error?e.message:t('order.actionError'));}finally{setBusy(false);}};
  return <div className="mt-3 space-y-3 text-sm">
    {order.items?.map(item=><div key={item.id || item.product_name}>
      {Object.entries(item.customization || {}).map(([key,value])=><p key={key}>{item.sale_policy?.custom_fields?.find(f=>f.key===key)?.label || key}: {value}</p>)}
      {item.sale_policy?.dispatch_by && <p>{t('sale.dispatchBy',{date:new Date(item.sale_policy.dispatch_by).toLocaleDateString(lang)})}</p>}
      {paid && item.id && ['digital','subscription'].includes(item.sale_policy?.kind || '') && <button className="btn-outline" disabled={busy} onClick={()=>run(()=>shopApi.downloadOrderFile(order.id,item.id!,token,item.sale_policy?.digital_name || 'download'))}>{t('sale.download')} · {item.product_name}</button>}
    </div>)}
    {subscription && paid && <div className="space-y-2 rounded-xl border border-line p-3">
      {status.isLoading && <p>{t('common.loading')}</p>}
      {status.isError && <button className="link-action" onClick={()=>status.refetch()}>{t('common.retry')}</button>}
      {status.data && <><p>{t('sale.subscription')} · {status.data.status} · {new Date(status.data.period_end*1000).toLocaleDateString(lang)}</p><div className="flex flex-wrap gap-2"><button className="btn-outline" disabled={busy} onClick={()=>run(async()=>{const result=await shopApi.subscriptionAction(order.id,'portal',token);window.location.assign(result.url);})}>{t('sale.manageBilling')}</button><button className="btn-outline" disabled={busy || status.data.cancel_at_period_end || status.data.status==='canceled'} onClick={()=>run(async()=>{await shopApi.subscriptionAction(order.id,'cancel',token);await status.refetch();})}>{status.data.cancel_at_period_end?t('sale.cancelScheduled'):t('sale.cancelRenewal')}</button></div>{status.data.invoices?.map((i:{id:string;amount_paid:number;currency:string;status:string;url:string})=><p key={i.id}>{money(i.amount_paid,i.currency)} · {i.status} {i.url&&<a href={i.url} target="_blank" rel="noopener noreferrer" className="link-action">{t('sale.invoice')}</a>}</p>)}</>}
    </div>}
    {error&&<p role="alert" className="text-err">{error}</p>}
  </div>;
}
