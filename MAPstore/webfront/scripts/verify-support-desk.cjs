const path=require('node:path');
const fs=require('node:fs');
const os=require('node:os');
const {createRequire}=require('node:module');
const repo=path.resolve(__dirname,'../../..');
const appRequire=createRequire(path.join(repo,'MAPstore/webfront/package.json'));
const sharedRequire=createRequire(path.join(repo,'webfront/package.json'));
const {JSDOM}=require(process.env.JSDOM_MODULE || 'jsdom');
const assert=require('node:assert/strict');
const dom=new JSDOM('<div id="root"></div>',{url:'http://localhost/',pretendToBeVisual:true});
Object.assign(global,{window:dom.window,document:dom.window.document,HTMLElement:dom.window.HTMLElement,Event:dom.window.Event,MouseEvent:dom.window.MouseEvent,KeyboardEvent:dom.window.KeyboardEvent,IS_REACT_ACT_ENVIRONMENT:true,requestAnimationFrame:cb=>setTimeout(cb,0),cancelAnimationFrame:clearTimeout});
Object.defineProperty(global,'navigator',{value:dom.window.navigator,configurable:true});
dom.window.HTMLElement.prototype.scrollTo=function({top}){this.scrollTop=top};
const React=appRequire('react');const {act}=React;const {createRoot}=appRequire('react-dom/client');const {QueryClient,QueryClientProvider}=appRequire('@tanstack/react-query');
let fail=true;const calls=[];const now='2026-09-08T10:00:00';
const tickets=[{id:'one',customer_name:'陈女士',subject:'查询订单物流',order_no:'MAP-001'},{id:'two',customer_name:'Alex',subject:'Sizing enquiry',order_no:''}].map(t=>({...t,tenant_id:'buyer',seller_tenant_id:'merchant',status:'open',priority:'normal',timezone:'Asia/Shanghai',sla_due_at:null,first_reply_at:null,sla_breached:false,assignee_id:null,order_id:null,message_count:1,is_guest:false,created_at:now,last_reply_at:now,updated_at:now,unread_count:1,last_message:'Could you check my order?',last_author_kind:'customer',assigned_to_me:false}));
const messages=Object.fromEntries(tickets.map(t=>[t.id,[{id:'m-'+t.id,author_kind:'customer',author_name:'',body:'Could you check my order?',created_at:now}]]));
const api={get:async(url,q)=>{calls.push(['get',url,q]);if(url.endsWith('/templates'))return {templates:[{id:'tpl',locale:'en',category:'shipping',title:'Check shipping',body:'Please confirm your order number.'}]};if(url.endsWith('/tickets')){let rows=tickets.filter(t=>(!q.q || t.subject.includes(q.q)||t.customer_name.includes(q.q))&&(!q.status||t.status===q.status));return {tickets:structuredClone(rows),total:rows.length,counts:{open:rows.length,all:rows.length}}}let id=url.split('/')[5];let t=tickets.find(t=>t.id===id);if(url.endsWith('/messages'))return {messages:structuredClone(messages[id]),has_more:false,next_cursor:null};return {...t,customer:{id:'buyer',name:t.customer_name,email:'buyer@example.com'},assignee_name:'',context_errors:[],order:null};},post:async(url,body)=>{calls.push(['post',url,structuredClone(body)]);const id=url.split('/')[5];if(url.includes('/read'))return {ok:true};if(url.includes('/messages')){if(fail){fail=false;throw new Error('offline')};const message={id:'reply-'+calls.length,author_kind:body.kind==='note'?'note':'agent',author_name:'Support',body:body.body,created_at:'2026-09-08T10:01:00'};messages[id].push(message);return {message,status:'pending_customer',replayed:false}}return {ok:true}}};
global.__deskAuth={api,session:{tenantId:'merchant',userEmail:'operator@example.com'},isAdmin:true,isPlatformAdmin:false};
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'map-support-react-'));
async function buildPage(){
 await sharedRequire('esbuild').build({entryPoints:[path.join(repo,'MAPstore/webfront/apps/erp/src/pages/SupportPage.tsx')],bundle:true,platform:'node',format:'cjs',outfile:path.join(tmp,'SupportPage.cjs'),jsx:'automatic',loader:{'.css':'empty'},logLevel:'error',plugins:[{name:'isolated-test',setup(build){
  build.onResolve({filter:/commerceAuth$/},()=>({path:'auth',namespace:'fixture'}));
  build.onLoad({filter:/.*/,namespace:'fixture'},()=>({contents:'export function useCommerceAuth(){return globalThis.__deskAuth}',loader:'js'}));
  build.onResolve({filter:/^(react(?:\/.*)?|react-dom(?:\/.*)?|@tanstack\/react-query)$/},args=>({path:appRequire.resolve(args.path),external:true}));
 }}],alias:{'@shop/shared':path.join(repo,'MAPstore/webfront/packages/shared/src/index.ts')}});
 return require(path.join(tmp,'SupportPage.cjs')).SupportPage;
}
const client=new QueryClient({defaultOptions:{queries:{retry:false},mutations:{retry:false}}});const root=createRoot(document.getElementById('root'));
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const settle=()=>act(async()=>{await wait(35)});
const buttons=()=>[...document.querySelectorAll('button')];
const button=text=>buttons().find(b=>b.textContent.trim()===text);
async function click(el){assert(el,'element exists');await act(async()=>el.dispatchEvent(new MouseEvent('click',{bubbles:true})));await settle()}
async function input(el,value){await act(async()=>{const proto=el.tagName==='TEXTAREA'?window.HTMLTextAreaElement.prototype:window.HTMLInputElement.prototype;Object.getOwnPropertyDescriptor(proto,'value').set.call(el,value);el.dispatchEvent(new Event('input',{bubbles:true}));});await settle()}
(async()=>{const SupportPage=await buildPage();await act(async()=>root.render(React.createElement(QueryClientProvider,{client},React.createElement(SupportPage))));await settle();assert(document.querySelector('.desk-layout'));assert(document.querySelector('.desk-welcome'));assert.equal(document.querySelectorAll('.desk-conversation').length,2);
await click(document.querySelectorAll('.desk-conversation')[0]);assert(document.querySelector('[role="log"]'));assert(document.querySelector('.desk-customer-summary').textContent.includes('陈女士'));
await input(document.querySelector('textarea'),'A draft for customer one');await click(document.querySelectorAll('.desk-conversation')[1]);assert.equal(document.querySelector('textarea').value,'');await input(document.querySelector('textarea'),'Draft for Alex');await click(document.querySelectorAll('.desk-conversation')[0]);assert.equal(document.querySelector('textarea').value,'A draft for customer one');
await click(button('发送'));assert(document.querySelector('.desk-send-error'));assert.equal(document.querySelector('textarea').value,'A draft for customer one');await click(button('重试发送'));assert.equal(document.querySelector('textarea').value,'');let sends=calls.filter(c=>c[0]==='post'&&c[1].includes('/messages'));assert.equal(sends.length,2);assert.equal(sends[0][2].client_message_id,sends[1][2].client_message_id);assert(sends.every(c=>c[1].includes('/one/')));
await click(button('内部备注'));assert(document.querySelector('.desk-private-note').textContent.includes('不会发送给买家'));await input(document.querySelector('textarea'),'Private supplier note');await click(button('保存备注'));sends=calls.filter(c=>c[0]==='post'&&c[1].includes('/messages'));assert.equal(sends.at(-1)[2].kind,'note');assert(document.querySelector('.desk-internal-message').textContent.includes('Private supplier note'));
await click(button('快捷话术'));assert(document.querySelector('.desk-template-list'));await click(document.querySelector('.desk-template-list button'));assert.equal(document.querySelector('textarea').value,'Please confirm your order number.');await click(document.querySelectorAll('.desk-conversation')[1]);assert.equal(document.querySelector('textarea').value,'Draft for Alex');
assert(calls.filter(c=>c[0]==='get'&&c[1].includes('/desk/')).every(c=>c[2].scope==='store'));
await input(document.querySelector('[aria-label="搜索会话"]'),'not-found');await act(async()=>wait(350));await settle();assert(document.querySelector('.desk-list-empty').textContent.includes('没有匹配'));
await act(async()=>root.unmount());client.clear();
const secondRoot=createRoot(document.getElementById('root'));
await act(async()=>secondRoot.render(React.createElement(QueryClientProvider,{client},React.createElement(SupportPage))));await settle();await click(document.querySelectorAll('.desk-conversation')[1]);assert.equal(document.querySelector('textarea').value,'Draft for Alex');
await act(async()=>secondRoot.unmount());client.clear();
global.__deskAuth={...global.__deskAuth,session:{tenantId:'merchant',userEmail:'another-operator@example.com'}};
const thirdRoot=createRoot(document.getElementById('root'));
await act(async()=>thirdRoot.render(React.createElement(QueryClientProvider,{client},React.createElement(SupportPage))));await settle();await click(document.querySelectorAll('.desk-conversation')[1]);assert.equal(document.querySelector('textarea').value,'');
await act(async()=>thirdRoot.unmount());client.clear();console.log('PASS: real React DOM; three-column empty and active states; isolated drafts and remount restore; failed send retry reuses id; internal notes; templates; server search; store-scoped requests');dom.window.close();fs.rmSync(tmp,{recursive:true,force:true});process.exit(0);})().catch(e=>{console.error(e);client.clear();dom.window.close();process.exit(1)});
