const path = require('node:path'), fs = require('node:fs'), os = require('node:os'), assert = require('node:assert/strict');
const {createRequire} = require('node:module');
const repo = path.resolve(__dirname, '../../..');
const appRequire = createRequire(path.join(repo, 'MAPstore/webfront/package.json'));
const sharedRequire = createRequire(path.join(repo, 'webfront/package.json'));
const {JSDOM} = require(process.env.JSDOM_MODULE || 'jsdom');
const dom = new JSDOM('<div id="root"></div>', {url:'http://localhost/erp/'});
Object.assign(global, {window:dom.window, document:dom.window.document, localStorage:dom.window.localStorage, IS_REACT_ACT_ENVIRONMENT:true});
Object.defineProperty(global, 'navigator', {value:dom.window.navigator, configurable:true});
const React=appRequire('react'), {act}=React, {createRoot}=appRequire('react-dom/client');
const {QueryClient,QueryClientProvider}=appRequire('@tanstack/react-query');
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'erp-accounts-'));
const wait=()=>new Promise(r=>setTimeout(r,40));
const token=(padm,tid='shop')=>'e30.'+Buffer.from(JSON.stringify({sub:'u',tid,role:'owner',padm})).toString('base64url')+'.sig';
async function main(){
  await sharedRequire('esbuild').build({entryPoints:{auth:path.join(repo,'MAPstore/webfront/apps/erp/src/commerceAuth.tsx'),nav:path.join(repo,'MAPstore/webfront/apps/erp/src/navigation.tsx')},outdir:tmp,outExtension:{'.js':'.cjs'},bundle:true,platform:'node',format:'cjs',jsx:'automatic',logLevel:'error',alias:{'@shop/shared':path.join(repo,'MAPstore/webfront/packages/shared/src/index.ts')},plugins:[{name:'react',setup(b){b.onResolve({filter:/^(react(?:\/.*)?|react-dom(?:\/.*)?|react-router(?:-dom)?|@tanstack\/react-query)$/},a=>({path:appRequire.resolve(a.path),external:true}));}}]});
  const nav=require(path.join(tmp,'nav.cjs'));
  for(const admin of [false,true]){
    for(const [route,tabs] of Object.entries(nav.ERP_WORKSPACE_TABS))for(const tab of tabs){
      const expected=admin ? !!tab.platformOnly || route==='/customers'&&tab.key==='support' : !tab.platformOnly;
      assert.equal(nav.canAccessWorkspaceTab(route,tab,'owner',admin),expected,`${admin}: ${route}/${tab.key}`);
    }
  }
  assert(!nav.canAccessErpRoute('/marketing','owner',true));
  assert(!nav.canAccessErpRoute('/sourcing','owner',true));
  assert(nav.canAccessErpRoute('/','owner',true));
  const {CommerceAuthProvider,useCommerceAuth}=require(path.join(tmp,'auth.cjs'));
  let mounts=0;
  function Probe(){const {session}=useCommerceAuth();mounts++;return React.createElement('p',{'data-account':session?.accountType},session?.isPlatformAdmin?'MANAGER':'STORE');}
  for(const kind of ['merchant','self_operated','platform_manager','failure']){
    mounts=0;localStorage.clear();localStorage.setItem('test',JSON.stringify({accessToken:token(true),refreshToken:'r',tenantId:'shop',role:'owner',isPlatformAdmin:true,tenants:[]}));
    let release;global.fetch=async(url)=>{assert(url.endsWith('/v1/auth/erp-session'));await new Promise(r=>release=r);return new Response(JSON.stringify(kind==='failure'?{detail:'unavailable'}:{account_type:kind,access_token:token(kind==='platform_manager','verified'),refresh_token:'new',tenants:kind==='platform_manager'?[]:[{id:'verified',name:'Store',role:'owner'}]}),{status:kind==='failure'?503:200,headers:{'Content-Type':'application/json'}})};
    const client=new QueryClient();client.setQueryData(['sensitive'], 'OLD ACCOUNT DATA');
    const root=createRoot(document.getElementById('root'));
    await act(async()=>root.render(React.createElement(QueryClientProvider,{client},React.createElement(CommerceAuthProvider,{storageKey:'test'},React.createElement(Probe)))));
    assert.equal(mounts,0,'cached identity must not mount operational pages');
    await act(async()=>{release();await wait()});
    if(kind==='failure'){assert.equal(mounts,0);assert(document.querySelector('[role="alert"]'));}
    else{assert.equal(client.getQueryData(['sensitive']),undefined);assert.equal(document.querySelector('[data-account]').dataset.account,kind);assert.equal(document.querySelector('p').textContent,kind==='platform_manager'?'MANAGER':'STORE');}
    await act(async()=>root.unmount());client.clear();
  }
  fs.rmSync(tmp,{recursive:true,force:true});console.log('PASS: exclusive navigation; server identity overrides cached admin; self/merchant/manager bootstrap; identity failure never mounts operations');
}
main().then(()=>process.exit(0)).catch(e=>{console.error(e);process.exit(1)});
