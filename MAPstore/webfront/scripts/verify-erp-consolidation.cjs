const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert=require('node:assert/strict');
const base=process.env.ERP_PREVIEW_URL || 'http://127.0.0.1:4181';
assert(['localhost','127.0.0.1'].includes(new URL(base).hostname), 'Fixtures must only run against a local preview');
(async()=>{
 const browser=await chromium.launch({channel:'chrome',headless:true});
 const errors=[];
 async function setup(platform,role='owner'){
  const context=await browser.newContext({viewport:{width:1440,height:1050}});
  await context.addInitScript(({p,role})=>localStorage.setItem('map.erp.session',JSON.stringify({accessToken:'ui-fixture',refreshToken:'',tenantId:'shop-a',role,isPlatformAdmin:p,tenants:[{id:'shop-a',name:'测试店铺 A',role:'owner'},{id:'shop-b',name:'测试店铺 B',role:'owner'}]})),{p:platform,role});
  const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
  const requests=[];
  await page.route('**/v1/**',async route=>{
   const url=new URL(route.request().url());requests.push(url.pathname);
   if(url.pathname.includes('switch-tenant'))return route.fulfill({status:503,json:{detail:'isolated failure'}});
   if(url.pathname.endsWith('/coupons'))return route.fulfill({json:{coupons:[{id:url.pathname.startsWith('/v1/platform')?'platform-coupon':'shop-coupon',code:url.pathname.startsWith('/v1/platform')?'PLATFORM':'SHOP',kind:'percent',value:10,min_subtotal_cents:0,max_uses:0,used_count:0,expires_at:null,active:true}]}});
   return route.fulfill({json:{products:[],categories:[],orders:[],items:[],posts:[],total:0,variants:[],warehouses:[],suppliers:[],listings:[],tasks:[],jobs:[],events:[],documents:[],shipments:[],tables:[],datasets:[],inventory:[],shop:null,product_active:0,product_total:0,hint:'尚未入驻',sites:[],channels:[],policies:[],lots:[],data:[],rows:[]}});
  });return {page,requests,context};
 }
 const {page,requests}=await setup(true);
 const paths={categories:['/stock?tab=categories','公共分类'],orders:['/orders?tab=platform','全平台订单 · 只读'],coupons:['/marketing?tab=platform-coupons','自营店优惠券'],content:['/store?tab=content','商城公告与页面'],blog:['/store?tab=articles','商城文章']};
 for(const [old,[dest,label]] of Object.entries(paths)){
  await page.goto(base+'/erp/commerce/'+old);await page.waitForURL('**/erp'+dest);
  await page.getByRole('tabpanel',{name:label,exact:true}).waitFor();
  assert.equal(await page.getByText('商城运营',{exact:true}).count(),0);
 }
 await page.goto(base+'/erp/commerce/coupons');await page.getByText('PLATFORM',{exact:true}).waitFor();
 await page.getByRole('tab',{name:'店铺优惠券',exact:true}).click();await page.getByText('SHOP',{exact:true}).waitFor();assert.equal(await page.getByText('PLATFORM',{exact:true}).count(),0);
 await page.screenshot({path:'/tmp/map-erp-merged-marketing.png',fullPage:true});
 await page.goto(base+'/erp/store?tab=orders');await page.waitForURL('**/erp/orders');await page.getByRole('tab',{name:'店铺订单',exact:true}).waitFor();
 await page.screenshot({path:'/tmp/map-erp-merged-orders.png',fullPage:true});
 await page.goto(base+'/erp/commerce/products');await page.getByRole('link',{name:'选择工作空间'}).waitFor();
 await page.getByRole('link',{name:'选择工作空间'}).click();await page.getByRole('button',{name:'切换工作空间',exact:true}).click();await page.getByRole('alert').filter({hasText:'切换工作空间失败'}).waitFor();
 assert.equal(await page.evaluate(()=>JSON.parse(localStorage.getItem('map.erp.session')).tenantId),'shop-a');
 const merchant=await setup(false);
 for(const path of ['/stock?tab=categories','/orders?tab=platform','/marketing?tab=platform-coupons','/store?tab=content','/store?tab=articles']){
  await merchant.page.goto(base+'/erp'+path);await merchant.page.getByText('此功能仅限平台管理员',{exact:true}).waitFor();
 }
 assert.equal(merchant.requests.filter(p=>p.startsWith('/v1/platform/')).length,0,'merchant must not request platform APIs');
 await page.goto(base+'/erp/stock');await page.getByRole('tab',{name:'商品与 SKU',exact:true}).waitFor();
 assert.equal(await page.locator('aside nav a').count(),11);
 await page.getByRole('button',{name:'收起侧边栏'}).click();await page.reload();await page.getByRole('button',{name:'展开侧边栏'}).click();
 await page.getByRole('tab',{name:'商品与 SKU',exact:true}).focus();await page.keyboard.press('ArrowRight');await page.waitForURL('**/erp/stock?tab=inventory');
 await page.goBack();await page.getByRole('tab',{name:'商品与 SKU',exact:true}).waitFor();
 await page.goto(base+'/erp/trade-documents?order_id=fixture#draft');await page.waitForURL(url=>url.pathname==='/erp/logistics' && url.searchParams.get('tab')==='documents' && url.searchParams.get('order_id')==='fixture' && url.hash==='#draft');
 await page.getByRole('tabpanel',{name:'贸易单据'}).waitFor();
 await page.goto(base+'/erp/sourcing?tab=migration');await page.waitForURL('**/erp/stock?tab=migration');
 await page.getByRole('tab',{name:'商品导入'}).waitFor();
 await page.getByRole('button',{name:'打开全局搜索与命令面板'}).click();
 await page.getByRole('combobox',{name:'搜索业务功能'}).fill('贸易单据');
 await page.getByRole('option').filter({hasText:'贸易单据'}).first().waitFor();
 await page.keyboard.press('Shift+Tab');assert.equal(await page.evaluate(()=>document.activeElement?.textContent),'关闭');await page.keyboard.press('Tab');assert(await page.getByRole('combobox',{name:'搜索业务功能'}).evaluate(el=>document.activeElement===el));
 await page.keyboard.press('Escape');assert(await page.getByRole('button',{name:'打开全局搜索与命令面板'}).evaluate(el=>document.activeElement===el));
 const viewer=await setup(false,'viewer');await viewer.page.goto(base+'/erp/tools');await viewer.page.getByRole('tabpanel',{name:'数据资产'}).waitFor();
 await viewer.page.goto(base+'/erp/tools?tab=integrations');await viewer.page.getByText('当前角色无权访问此功能',{exact:true}).waitFor();
 assert(!viewer.requests.some(p=>p.includes('webhook') || p.includes('api-keys')));
 const platformViewer=await setup(true,'viewer');await platformViewer.page.goto(base+'/erp/stock');await platformViewer.page.getByRole('tabpanel',{name:'公共分类'}).waitFor();assert.equal(await platformViewer.page.getByRole('tab',{name:'商品与 SKU',exact:true}).count(),0);
 assert.equal(errors.length,0,errors.join('\n'));
 console.log('PASS: five legacy platform redirects, product/workspace link, removed navigation, unified order redirect, coupon scope/cache isolation, rejected workspace switch preserves session, five merchant forbidden tabs issue zero platform requests, 11 primary entries, sidebar persistence, arrow-key tab navigation, history, nested search/focus trap, read-only tool and platform-only viewer isolation, no JS errors.');
 await browser.close();
})().catch(e=>{console.error(e);process.exit(1)});
