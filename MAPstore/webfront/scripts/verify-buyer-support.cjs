const path=require('node:path'),fs=require('node:fs'),os=require('node:os'),assert=require('node:assert/strict');
const {createRequire}=require('node:module');const repo=path.resolve(__dirname,'../../..');const appRequire=createRequire(path.join(repo,'MAPstore/webfront/package.json'));const {JSDOM}=require('jsdom');
const dom=new JSDOM('<div id="root"></div>',{url:'http://localhost/',pretendToBeVisual:true});Object.assign(global,{window:dom.window,document:dom.window.document,HTMLElement:dom.window.HTMLElement,Event:dom.window.Event,MouseEvent:dom.window.MouseEvent,KeyboardEvent:dom.window.KeyboardEvent,localStorage:dom.window.localStorage,sessionStorage:dom.window.sessionStorage,IS_REACT_ACT_ENVIRONMENT:true});Object.defineProperty(global,'navigator',{value:dom.window.navigator,configurable:true});window.matchMedia=()=>({matches:true});dom.window.HTMLDialogElement.prototype.showModal=function(){this.open=true;this.querySelector('button')?.focus()};dom.window.HTMLDialogElement.prototype.close=function(){this.open=false};dom.window.HTMLElement.prototype.scrollTo=function({top}){this.scrollTop=top;this.dispatchEvent(new Event('scroll',{bubbles:true}))};
const React=appRequire('react'),{act}=React,{createRoot}=appRequire('react-dom/client'),{MemoryRouter}=appRequire('react-router-dom'),{QueryClient,QueryClientProvider}=appRequire('@tanstack/react-query');
const calls=[];let fail=true;let afterOverride=[];const row={id:'one',subject:'Platform help',context:{channel:'platform'},status:'pending_customer',order_no:'',updated_at:'2026-09-09T00:00:00',unread_count:1};const messages=[{id:'first',author_kind:'agent',author_name:'MAP',body:'Hello from support',created_at:'2026-09-09T00:00:00'}];
global.__buyerAuth={token:'x.'+Buffer.from(JSON.stringify({sub:'buyer',tid:'tenant'})).toString('base64')+'.x',isLoggedIn:true,email:'buyer@example.com'};
global.__buyerApi={list:async()=>({tickets:[row],total:1,unread_count:1}),destination:async()=>({ticket:row}),detail:async()=>row,messages:async(id,cursor={})=>{calls.push(['messages',id,cursor]);return {messages:cursor.after?afterOverride:messages,has_more:false}},read:async(id,message_id)=>{calls.push(['read',id,message_id]);return {ok:true}},send:async(id,body,key)=>{calls.push(['send',id,body,key]);if(fail){fail=false;throw Error('offline')}return {id:'sent',body,author_kind:'customer',author_name:'',created_at:'2026-09-09T00:01:00'}},start:async()=>{throw Error('must resume existing conversation')}};
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'buyer-support-dom-'));
async function run(){await appRequire('esbuild').build({stdin:{
  resolveDir:path.join(repo,'MAPstore/webfront/apps/shopfront/src'),
  contents:`
    export { SupportWidget } from './components/SupportWidget';
    export { UIProvider } from './state/ui';
    export { I18nProvider, useI18n } from './i18n';
  `,
},bundle:true,platform:'node',format:'cjs',outfile:path.join(tmp,'widget.cjs'),jsx:'automatic',loader:{'.css':'empty'},alias:{'@':path.join(repo,'MAPstore/webfront/apps/shopfront/src')},plugins:[{name:'fixtures',setup(build){build.onResolve({filter:/^@\/api\/(hooks|support)$/},a=>({path:a.path,namespace:'fixture'}));build.onLoad({filter:/.*/,namespace:'fixture'},a=>({contents:a.path.endsWith('hooks')?'export const useSession=()=>globalThis.__buyerAuth':'export const buyerSupport=globalThis.__buyerApi',loader:'js'}));build.onResolve({filter:/^(react(?:\/.*)?|react-dom(?:\/.*)?|react-router-dom|@tanstack\/react-query)$/},a=>({path:appRequire.resolve(a.path),external:true}));}}]});
const { SupportWidget, UIProvider, I18nProvider, useI18n }=require(path.join(tmp,'widget.cjs'));
localStorage.setItem('mapshop_lang','zh-CN');
let language;
function Widget() {
  language = useI18n();
  return React.createElement(SupportWidget);
}
const client=new QueryClient({defaultOptions:{queries:{retry:false}}});let root=createRoot(document.getElementById('root'));const wait=ms=>new Promise(r=>setTimeout(r,ms));const settle=()=>act(async()=>{await wait(50)});const button=text=>[...document.querySelectorAll('button')].find(b=>b.textContent===text||b.getAttribute('aria-label')===text);const click=async b=>{assert(b,'button required');await act(async()=>b.click());await settle()};const input=async text=>{const e=document.querySelector('textarea');assert(e);await act(async()=>{Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set.call(e,text);e.dispatchEvent(new Event('input',{bubbles:true}));});await settle()};const mount=async()=>{await act(async()=>root.render(React.createElement(QueryClientProvider,{client},React.createElement(MemoryRouter,{initialEntries:['/?support=platform']},React.createElement(I18nProvider,null,React.createElement(UIProvider,null,React.createElement(Widget)))))));await settle();await settle();await settle();};
await mount();assert(document.querySelector('dialog').open);assert(document.querySelector('.support-message').textContent.includes('Hello from support'));assert(!calls.some(c=>c[0]==='start'));await input('A question to keep');await click(button('返回会话列表'));assert(document.querySelector('.support-inbox'));await click(document.querySelector('.support-thread'));assert.equal(document.querySelector('textarea').value,'A question to keep');await click(button('发送'));assert(document.querySelector('[role="alert"]'));assert.equal(document.querySelector('textarea').value,'A question to keep');
// Switch languages without discarding a failed send, its draft or its retry key.
const original = new Date(messages[0].created_at + 'Z');
for (const {code: lang} of language.langs) {
  await act(async () => { language.setLang(lang); });
  assert.equal(language.lang, lang);
  assert.equal(document.documentElement.dir, ['ar', 'he'].includes(lang) ? 'rtl' : 'ltr');
  assert.equal(document.getElementById('support-heading').textContent, language.t('support.messages'));
  assert.equal(document.querySelector('.support-top button').getAttribute('aria-label'), language.t('support.close'));
  assert.equal(document.querySelector('.support-launch span').textContent, language.t('support.platform'));
  assert.equal(document.querySelector('textarea').placeholder, language.t('support.placeholder'));
  assert.equal(document.querySelector('[role="alert"]').textContent, language.t('support.error'));
  assert.equal(document.querySelector('textarea').value, 'A question to keep');
  assert.equal(document.querySelector('.support-date').textContent, original.toLocaleDateString(lang));
  assert.equal(document.querySelector('.support-message time').textContent, original.toLocaleTimeString(lang,{hour:'2-digit',minute:'2-digit'}));
  assert(button(language.t('common.retry')));
}
await act(async () => { language.setLang('zh-CN'); });
await click(button('重试'));const sends=calls.filter(c=>c[0]==='send');assert.equal(sends.length,2);assert.equal(sends[0][3],sends[1][3]);assert.equal(document.querySelector('textarea').value,'');assert(document.querySelector('.support-message.mine').textContent.includes('A question to keep'));assert(!calls.some(c=>c[0]==='read'&&c[2]==='sent'),'own send must not acknowledge unseen intervening replies');
await input('Persistent draft');await click(button('关闭会话窗口'));assert(!document.querySelector('dialog'));await click(button(language.t('support.platform')));assert.equal(document.querySelector('textarea').value,'Persistent draft');await act(async()=>root.unmount());client.clear();root=createRoot(document.getElementById('root'));await mount();assert.equal(document.querySelector('textarea').value,'Persistent draft');await act(async()=>root.unmount());client.clear();
global.__buyerAuth={...global.__buyerAuth,token:'x.'+Buffer.from(JSON.stringify({sub:'other-buyer',tid:'tenant'})).toString('base64')+'.x'};root=createRoot(document.getElementById('root'));await mount();assert.equal(document.querySelector('textarea').value,'');await act(async()=>root.unmount());client.clear();console.log('PASS: actual React dialog; live switch across all languages with localized timestamps and errors; resume; history/back; draft close/remount/account isolation; send failure/retry same key; no unseen reply acknowledgement');}
run().finally(()=>fs.rmSync(tmp,{recursive:true,force:true})).then(()=>process.exit(0)).catch(e=>{console.error(e);process.exit(1)});
