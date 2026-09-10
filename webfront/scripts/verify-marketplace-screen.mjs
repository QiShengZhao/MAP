import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const base = process.env.ADMIN_SCREEN_BASE || 'http://127.0.0.1:5187/admin';
assert(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), 'Local fixtures only');
const browser = await chromium.launch({ headless: true, ...(process.env.SCREEN_UI_CHROME ? { executablePath: process.env.SCREEN_UI_CHROME } : {}) });
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
const errors = [];page.on('pageerror', e => errors.push(e.message));
let fail = false, zero = false;
await page.addInitScript(() => localStorage.setItem('map.console.session', JSON.stringify({ accessToken: 'e30.'+btoa(JSON.stringify({ sub:'fixture',tid:'fixture',role:'owner',padm:true,exp:9999999999}))+'.sig', refreshToken:'',tenantId:'fixture',role:'owner',isPlatformAdmin:true,tenants:[] })));
await page.route('**/v1/**', async route => {
 const path = new URL(route.request().url()).pathname;assert.equal(route.request().method(),'GET');
 if(fail && path.endsWith('/overview'))return route.fulfill({status:503,json:{detail:'fixture failure'}});
 if(path.endsWith('/overview'))return route.fulfill({json:{users:zero?0:18420,disabled_users:2,shop:{gmv_cents:zero?0:84632800,orders_today:zero?0:128,pending_ship:35,open_refunds:6,low_stock:19,trend:Array.from({length:7},(_,i)=>({date:`09-0${i+1}`,orders:zero?0:[34,58,46,88,65,102,128][i],gmv_cents:zero?0:120000+i*32000})),funnel:zero?{}:{product_view:18200,add_to_cart:4200,begin_checkout:1800,payment_redirect:1400,payment_success:960,payment_fail:26},by_tenant:zero?[]:[{tenant_id:'one',tenant_name:'测试 · 自营商城',shop_status:'active',low_stock:12},{tenant_id:'two',tenant_name:'测试 · 生活百货',shop_status:'apply',low_stock:4},{tenant_id:'three',tenant_name:'测试 · 科技数码',shop_status:'active',low_stock:3}]}}});
 if(path.endsWith('/payouts'))return route.fulfill({json:{payouts:[{id:'p1'},{id:'p2'},{id:'p3'}]}});
 if(path.endsWith('/shops'))return route.fulfill({json:{total:1,shops:[],page:1,page_size:1}});
 if(path.endsWith('/payment-channels'))return route.fulfill({json:{secret_box_configured:true,channels:[{id:'stripe',provider:'stripe',display_name:'Stripe',enabled:true,has_secret:true,currencies:['USD','EUR'],countries:[]},{id:'other',provider:'other',display_name:'备用支付通道',enabled:false,has_secret:false,currencies:[],countries:[]}]}});
 return route.fulfill({json:{}});
});
try {
 await page.goto(`${base}/screen`);await page.getByText('846,328.00',{exact:true}).waitFor();
 await page.getByRole('button',{name:'成交金额',exact:true}).click();assert(await page.getByText('成交金额 · 未换汇合计',{exact:true}).isVisible());
 await page.getByRole('button',{name:'订单数',exact:true}).click();
 await page.getByRole('button',{name:'营业中 2',exact:true}).click();assert.equal(await page.locator('.ms-scroll tbody tr').last().locator('td').first().textContent(),'测试 · 科技数码');
 await page.getByRole('textbox',{name:'查找店铺'}).fill('不存在');await page.getByText('没有符合筛选条件的店铺',{exact:true}).waitFor();
 await page.getByRole('button',{name:'清除筛选',exact:true}).click();
 await page.getByRole('button',{name:'◉ 自动刷新',exact:true}).click();assert.equal(await page.getByRole('button',{name:'○ 已暂停',exact:true}).getAttribute('aria-pressed'),'false');
 await page.getByRole('button',{name:'⛶ 全屏展示',exact:true}).click();await page.waitForFunction(()=>!!document.fullscreenElement);
 assert(await page.evaluate(()=>document.fullscreenElement.scrollHeight<=document.fullscreenElement.clientHeight+1),'fullscreen page must fit');
 await page.screenshot({path:'/tmp/map-admin-screen-desktop.png'});
 await page.getByRole('button',{name:'退出全屏',exact:true}).click();
 await page.setViewportSize({width:1440,height:1000});assert(await page.evaluate(()=>document.querySelector('main').scrollWidth<=document.querySelector('main').clientWidth));
 fail=true;await page.getByRole('button',{name:'↻ 立即刷新',exact:true}).click();await page.getByText('1 项数据源异常',{exact:false}).waitFor();assert.equal(await page.locator('.ms-kpi strong').first().textContent(),'—');
 fail=false;zero=true;await page.getByRole('button',{name:'↻ 立即刷新',exact:true}).click();await page.getByText('暂无店铺记录',{exact:true}).waitFor();assert.equal(await page.locator('.ms-kpi strong').first().textContent(),'0.00');
 await page.evaluate(()=>{const s=JSON.parse(localStorage.getItem('map.console.session'));s.isPlatformAdmin=false;s.accessToken='e30.'+btoa(JSON.stringify({tid:'fixture',role:'member',padm:false,exp:9999999999}))+'.sig';localStorage.setItem('map.console.session',JSON.stringify(s));});
 // The initial script sets a manager session on reload; validate member in a new context.
 const member=await browser.newPage();await member.addInitScript(()=>localStorage.setItem('map.console.session',JSON.stringify({accessToken:'e30.'+btoa(JSON.stringify({tid:'fixture',role:'member',padm:false,exp:9999999999}))+'.sig',refreshToken:'',tenantId:'fixture',role:'member',isPlatformAdmin:false,tenants:[]})));
 let calls=0;await member.route('**/v1/platform/**',async route=>{calls++;await route.fulfill({status:403,json:{detail:'forbidden'}})});await member.goto(`${base}/screen`);await member.getByRole('heading',{name:'无平台管理员权限'}).waitFor();assert.equal(calls,0);await member.close();
 assert.deepEqual(errors,[]);console.log('PASS: Admin full-screen fit, desktop layout, metric switch, status/name filters, refresh pause, failed/zero distinction, recovery, member rejection; local fixtures only.');
} finally {await browser.close();}
