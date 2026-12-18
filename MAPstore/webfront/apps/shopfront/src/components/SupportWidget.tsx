import { HeaderTool } from './HeaderTool';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { MessageCircle, X, ArrowLeft, Send, ChevronRight, Headphones, Store, RefreshCw } from 'lucide-react';
import { useSession } from '@/api/hooks';
import { buyerSupport, type Message, type Start } from '@/api/support';
import { useSupportCopy } from './support-copy';
import { useUI } from '@/state/ui';
import './support-widget.css';

function identity(token:string){try{const p=JSON.parse(atob(token.split('.')[1].replace(/-/g,'+').replace(/_/g,'/')));return `${p.tid||p.tenant_id||''}:${p.sub}`;}catch{return token?'signed-in':'guest';}}
function merge(a:Message[],b:Message[]){return [...new Map([...a,...b].map(m=>[m.id,m])).values()].sort((x,y)=>x.created_at.localeCompare(y.created_at)||x.id.localeCompare(y.id));}
function messageDate(raw: string) {
  return new Date(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw) ? raw : raw + 'Z');
}
function readDraft(key:string){try{const d=JSON.parse(sessionStorage.getItem(key)||'null');if(d&&Date.now()-d.at<86400000&&typeof d.body==='string'&&d.body.length<=10000&&typeof d.key==='string')return d;}catch{}return {body:'',key:crypto.randomUUID()};}
function saveDraft(key:string,d:{body:string;key:string}){try{if(d.body)sessionStorage.setItem(key,JSON.stringify({...d,at:Date.now()}));else sessionStorage.removeItem(key);}catch{}}

export function SupportWidget(){
 const auth=useSession();const copy=useSupportCopy();const navigate=useNavigate();const location=useLocation();const [params,setParams]=useSearchParams();
 const { cartOpen } = useUI();
 const user=identity(auth.token);const [offset,setOffset]=useState(0);const dialog=useRef<HTMLDialogElement>(null);const trigger=useRef<HTMLButtonElement>(null);
 const mode=params.get('support')||(location.pathname==='/messages'?'history':'');const open=Boolean(mode);const selected=params.get('supportTicket')||'';
 const target:Start={channel:mode==='merchant'?'merchant':'platform',...(params.get('supportProduct')?{product_id:params.get('supportProduct')!}:{}),...(params.get('supportOrder')?{order_id:params.get('supportOrder')!}:{})};
 const destination=useQuery({queryKey:['buyer-support',user,'destination',target],queryFn:()=>buyerSupport.destination(target),enabled:auth.isLoggedIn&&open&&!selected&&mode!=='history',staleTime:0,retry:false});
 const list=useQuery({queryKey:['buyer-support',user,'list',offset],queryFn:()=>buyerSupport.list(offset),enabled:auth.isLoggedIn,refetchInterval:open?5000:20000,refetchIntervalInBackground:false,retry:false});
 const change=(next:Record<string,string>)=>{const q=new URLSearchParams(params);['support','supportTicket','supportProduct','supportOrder'].forEach(k=>q.delete(k));Object.entries(next).forEach(([k,v])=>q.set(k,v));setParams(q);};
 const close=()=>{if(location.pathname==='/messages'){navigate('/shop',{replace:true});}else{const q=new URLSearchParams(params);['support','supportTicket','supportProduct','supportOrder'].forEach(k=>q.delete(k));setParams(q,{replace:true});}};
 useEffect(()=>{if(open&&!selected&&mode!=='history'&&destination.data?.ticket){const q=new URLSearchParams(params);q.set('supportTicket',destination.data.ticket.id);setParams(q,{replace:true});}},[destination.data,open,selected,mode]);
 useEffect(()=>{setOffset(0);},[user]);
 useEffect(()=>{if(auth.isLoggedIn){try{const pending=sessionStorage.getItem('map.support.pending-target');if(pending){sessionStorage.removeItem('map.support.pending-target');const q=new URLSearchParams(pending);const next:Record<string,string>={support:q.get('support')==='merchant'?'merchant':'platform'};for(const k of ['supportProduct','supportOrder','supportTicket']){if(q.get(k))next[k]=q.get(k)!;}change(next);}}catch{}}},[auth.isLoggedIn]);
 useEffect(()=>{if(!open)return;const d=dialog.current;if(!d)return;const previous=document.activeElement as HTMLElement;d.showModal();const old=document.body.style.overflow;document.body.style.overflow='hidden';return()=>{d.close();document.body.style.overflow=old;if(previous?.isConnected)previous.focus();else trigger.current?.focus();};},[open]);
 useEffect(()=>{const viewport=window.visualViewport;if(!open||!viewport)return;const resize=()=>{dialog.current?.style.setProperty('--support-vh',`${viewport.height}px`);dialog.current?.style.setProperty('--support-vtop',`${viewport.offsetTop}px`);};resize();viewport.addEventListener('resize',resize);viewport.addEventListener('scroll',resize);return()=>{viewport.removeEventListener('resize',resize);viewport.removeEventListener('scroll',resize);};},[open]);
 const login=()=>{try{sessionStorage.setItem('map.support.pending-target',params.toString()||'support=platform');}catch{}navigate('/account');};
 const inFlow = cartOpen || /^\/(cart|checkout|product\/[^/]+)\/?$/.test(location.pathname);
 const history=()=>change({support:'history'});const choose=(id:string)=>change({support:'history',supportTicket:id});
 return <>
  <HeaderTool inFlow={cartOpen}>
  <button ref={trigger} className="support-launch" title={copy.platform} data-support-placement={inFlow?'flow':'floating'} onClick={()=>change({support:'platform'})} aria-label={copy.platform} aria-haspopup="dialog"><MessageCircle size={22}/><span>{copy.platform}</span>{Boolean(list.data?.unread_count)&&<b aria-label={copy.unread}>{Math.min(list.data!.unread_count,99)}</b>}</button>
  </HeaderTool>
  {open&&<dialog ref={dialog} className="support-dialog" aria-labelledby="support-heading" onCancel={e=>{e.preventDefault();close();}} onClick={e=>{if(e.target===e.currentTarget){const r=e.currentTarget.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)close();}}}>
   <header className="support-top"><span className="support-brand"><Headphones size={23}/></span><div><h2 id="support-heading">{copy.messages}</h2><small>MAP Shop</small></div><button aria-label={copy.close} onClick={close}><X size={22}/></button></header>
   {!auth.isLoggedIn?<section className="support-welcome"><Headphones size={40}/><h3>{copy.intro}</h3><p>{copy.loginHint}</p><button className="support-primary" onClick={login}>{copy.login}</button><Link to="/orders" onClick={()=>{}}>{copy.guest}</Link><p className="support-muted">{copy.noOrder}</p><Link to="/contact">{copy.contact}</Link></section>:
    <div className="support-content" key={user}>
     {!selected&&mode!=='history'&&(destination.isPending||destination.isError)?<div className="support-state"><p>{destination.isError?copy.error:copy.loading}</p>{destination.isError&&<button onClick={()=>destination.refetch()}>{copy.retry}</button>}</div>:(selected||mode!=='history')?<ConversationView key={selected||JSON.stringify(target)} user={user} id={selected} target={target} onBack={history} onCreated={choose}/>:
      <section className="support-inbox"><div className="support-inbox-title"><h3>{copy.messages}</h3><button aria-label={copy.refresh} onClick={()=>list.refetch()}><RefreshCw size={17}/></button></div>
       <button className="support-new" onClick={()=>change({support:'platform'})}><Headphones size={21}/><span><strong>{copy.platform}</strong><small>{copy.platformHint}</small></span><ChevronRight className="rtl:rotate-180" size={18}/></button>
       {list.isPending?<p className="support-state" role="status">{copy.loading}</p>:list.isError?<div className="support-state" role="alert"><p>{copy.error}</p><button onClick={()=>list.refetch()}>{copy.retry}</button></div>:!list.data?.tickets.length?<div className="support-state"><MessageCircle size={32}/><h3>{copy.empty}</h3><p>{copy.emptyHint}</p></div>:list.data.tickets.map(t=><button key={t.id} className="support-thread" onClick={()=>choose(t.id)}><span className={'support-avatar '+(t.context.channel==='merchant'?'merchant':'')}>{t.context.channel==='merchant'?<Store size={20}/>:<Headphones size={20}/>}</span><span><strong>{t.context.channel==='merchant'?(t.context.shop_name||copy.merchant):copy.platform}</strong><small dir="auto">{t.preview||t.subject}</small></span>{Boolean(t.unread_count)&&<b>{t.unread_count}</b>}<ChevronRight className="rtl:rotate-180" size={16}/></button>)}
       <nav className="support-pager"><button disabled={!offset} onClick={()=>setOffset(Math.max(0,offset-30))}>{copy.previous}</button><button disabled={offset+30>=(list.data?.total||0)} onClick={()=>setOffset(offset+30)}>{copy.next}</button></nav>
      </section>}
    </div>}
  </dialog>}
 </>;
}

function ConversationView({user,id,target,onBack,onCreated}:{user:string;id:string;target:Start;onBack:()=>void;onCreated:(id:string)=>void}){
 const c=useSupportCopy();const client=useQueryClient();const storage=`map.support.buyer-draft:${user}:${id||JSON.stringify(target)}`;
 const [draft,setDraft]=useState(()=>readDraft(storage));const [busy,setBusy]=useState(false);const [error,setError]=useState(false);const [rows,setRows]=useState<Message[]>([]);const [after,setAfter]=useState('');const [hasOlder,setHasOlder]=useState(false);const [olderBusy,setOlderBusy]=useState(false);const [bottom,setBottom]=useState(true);const [newReply,setNewReply]=useState(false);
 const scroller=useRef<HTMLDivElement>(null);const input=useRef<HTMLTextAreaElement>(null);const atBottom=useRef(true);const initialized=useRef(false);const readId=useRef('');const readableLast=useRef<Message|undefined>(undefined);const olderHeight=useRef<number|null>(null);
 const detail=useQuery({queryKey:['buyer-support',user,id,'detail'],queryFn:()=>buyerSupport.detail(id),enabled:!!id,refetchInterval:5000,refetchIntervalInBackground:false,retry:false});
 const poll=useQuery({queryKey:['buyer-support',user,id,'messages',after],queryFn:()=>buyerSupport.messages(id,after?{after}:{}),enabled:!!id,refetchInterval:5000,refetchIntervalInBackground:false,retry:false});
 useEffect(()=>{saveDraft(storage,draft);},[storage,draft]);
 useEffect(()=>{const warn=(e:BeforeUnloadEvent)=>{if(draft.body){e.preventDefault();e.returnValue='';}};window.addEventListener('beforeunload',warn);return()=>window.removeEventListener('beforeunload',warn);},[draft.body]);
 useEffect(()=>{const page=poll.data;if(!page)return;if(!initialized.current){setHasOlder(page.has_more);initialized.current=true;}if(page.messages.length){readableLast.current=page.messages.at(-1);setRows(old=>merge(old,page.messages));setAfter(page.messages.at(-1)!.id);if(!atBottom.current)setNewReply(true);}},[poll.data]);
 useEffect(()=>{const el=scroller.current;if(!el||typeof ResizeObserver==='undefined')return;const observer=new ResizeObserver(()=>{if(atBottom.current)el.scrollTop=el.scrollHeight;});observer.observe(el);return()=>observer.disconnect();},[]);
 useLayoutEffect(()=>{const el=scroller.current;if(!el)return;if(olderHeight.current!==null){el.scrollTop+=el.scrollHeight-olderHeight.current;olderHeight.current=null;}else if(atBottom.current)el.scrollTop=el.scrollHeight;},[rows]);
 useEffect(()=>{const acknowledge=()=>{const last=readableLast.current;if(!id||!bottom||document.visibilityState==='hidden'||!last||readId.current===last.id)return;readId.current=last.id;buyerSupport.read(id,last.id).then(()=>client.invalidateQueries({queryKey:['buyer-support',user,'list']})).catch(()=>{readId.current='';});};acknowledge();document.addEventListener('visibilitychange',acknowledge);return()=>document.removeEventListener('visibilitychange',acknowledge);},[id,rows,bottom,poll.dataUpdatedAt]);
 const update=(body:string)=>{setDraft({body,key:crypto.randomUUID()});setError(false);};
 const send=async()=>{const body=draft.body.trim();if(busy||!body)return;setBusy(true);setError(false);try{if(id){const message=await buyerSupport.send(id,body,draft.key);setRows(old=>merge(old,[message]));atBottom.current=true;setBottom(true);setNewReply(false);await client.invalidateQueries({queryKey:['buyer-support',user,id,'detail']});}else{const created=await buyerSupport.start(target,body,draft.key);saveDraft(storage,{body:'',key:''});onCreated(created.id);}setDraft({body:'',key:crypto.randomUUID()});saveDraft(storage,{body:'',key:''});client.invalidateQueries({queryKey:['buyer-support',user,'list']});input.current?.focus();}catch{setError(true);}finally{setBusy(false);}};
 const older=async()=>{if(!rows.length||olderBusy)return;setOlderBusy(true);setError(false);try{const page=await buyerSupport.messages(id,{before:rows[0].id});olderHeight.current=scroller.current?.scrollHeight||0;atBottom.current=false;setBottom(false);setRows(old=>merge(old,page.messages));setHasOlder(page.has_more);}catch{setError(true);}finally{setOlderBusy(false);}};
 const t=detail.data;const channel=t?.context.channel||target.channel;const status=t?.status;
 const title=channel==='platform'?c.platform:t?.context.shop_name||c.merchant;
 return <section className="support-conversation">
  <div className="support-conversation-head"><button aria-label={c.back} onClick={onBack} disabled={busy}><ArrowLeft className="rtl:rotate-180" size={20}/></button><div><strong>{title}</strong><small>{!id?c.new:status==='closed'?c.closed:status==='resolved'?c.resolved:status==='pending_customer'?c.answered:c.waiting}</small></div><span className="support-channel">{channel==='platform'?<Headphones size={19}/>:<Store size={19}/>}</span></div>
  {t?.context.product_name||t?.order_no?<div className="support-context"><small>{c.context}</small><strong>{t.context.product_name||'#'+t.order_no}</strong></div>:null}
  <div className="support-chat" ref={scroller} onScroll={()=>{const el=scroller.current!;atBottom.current=el.scrollHeight-el.scrollTop-el.clientHeight<45;setBottom(atBottom.current);if(atBottom.current)setNewReply(false);}}>
   {!id?<div className="support-greeting"><span><Headphones size={30}/></span><h3>{c.intro}</h3><p>{channel==='platform'?c.platformHint:c.merchantHint}</p><small>{c.hint}</small></div>:detail.isError||poll.isError?<div className="support-state" role="alert"><p>{c.error}</p><button onClick={()=>{detail.refetch();poll.refetch();}}>{c.retry}</button></div>:!initialized.current?<p className="support-state" role="status">{c.loading}</p>:null}
   {hasOlder&&<button className="support-history" onClick={older} disabled={olderBusy}>{olderBusy?c.loading:c.history}</button>}
   {rows.map((m, i) => {
     const date = messageDate(m.created_at);
     const showDay = !i || messageDate(rows[i - 1].created_at).toDateString() !== date.toDateString();
     const mine = m.author_kind === 'customer';
     return <div key={m.id}>
       {showDay && <div className="support-date">{date.toLocaleDateString(c.lang)}</div>}
       <article className={'support-message ' + (mine ? 'mine' : 'theirs')}>
         <small>{mine ? c.you : m.author_name || title}</small>
         <div dir="auto">{m.body}</div>
         <time>{date.toLocaleTimeString(c.lang, { hour: '2-digit', minute: '2-digit' })}{mine ? ' · ' + c.sent : ''}</time>
       </article>
     </div>;
   })}
  </div>
  {newReply&&!bottom&&<button className="support-jump" onClick={()=>{scroller.current?.scrollTo({top:scroller.current.scrollHeight,behavior:'smooth'});}}>{c.latest}</button>}
  <form className="support-composer" onSubmit={e=>{e.preventDefault();send();}}>
   {(status==='closed'||status==='resolved')&&<p className="support-reopen">{c.reopen}</p>}
   {error&&<p role="alert" className="support-error">{c.error}</p>}
   <textarea dir="auto" ref={input} aria-label={c.placeholder} placeholder={c.placeholder} maxLength={10000} value={draft.body} disabled={busy||!!id&&(detail.isError||detail.isPending)} rows={3} onChange={e=>update(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing&&window.matchMedia('(pointer:fine)').matches){e.preventDefault();send();}}}/>
   <div className="support-composer-foot"><small>{draft.body?c.saved:c.keyboard}</small><button type="submit" className="support-primary" disabled={busy||!draft.body.trim()||!!id&&(detail.isError||detail.isPending)}>{busy?c.sending:error?c.retry:c.send}<Send size={16}/></button></div>
  </form>
 </section>;
}
