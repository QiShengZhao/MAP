import fs from 'node:fs';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require=createRequire(import.meta.url);
const {chromium}=require(process.env.MAP_PLAYWRIGHT_MODULE||'playwright');
const input=process.argv[2], output=process.argv[3];
assert(input&&output);
const sessions=JSON.parse(fs.readFileSync(input,'utf8'));
const tokens=Object.values(sessions).map(s=>s.accessToken);
const pending=[];const checks=[];
const browser=await chromium.launch({headless:true,...(process.env.SCREEN_UI_CHROME?{executablePath:process.env.SCREEN_UI_CHROME}:{})});
try {
 for(const app of ['admin','erp']) {
  const context=await browser.newContext({viewport:{width:1920,height:1080}});
  await context.addInitScript(({app,session})=>localStorage.setItem(app==='admin'?'map.console.session':'map.erp.session',JSON.stringify(session)),{app,session:sessions[app]});
  const page=await context.newPage();const errors=[];const failures=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{
   if(r.url().includes('/v1/')&&r.status()>=400)failures.push({path:new URL(r.url()).pathname,status:r.status()});
   if(r.url().endsWith('/v1/auth/erp-session')&&r.ok())pending.push(r.json().then(body=>{if(body.access_token)tokens.push(body.access_token);if(body.refresh_token)tokens.push(body.refresh_token);}));
  });
  await page.goto(`https://${app}.metaflowing.com/${app}/screen`,{waitUntil:'networkidle',timeout:60000});
  await page.getByRole('heading',{name:app==='admin'?'全商城经营指挥中心':'经营指挥中心',exact:true}).waitFor({timeout:45000});
  await page.getByText('数据已同步',{exact:false}).waitFor({timeout:45000});
  await page.getByRole('button',{name:'⛶ 全屏展示',exact:true}).click();await page.waitForFunction(()=>!!document.fullscreenElement);
  assert.equal(await page.locator(app==='admin'?'.ms-kpi strong':'.os-kpi strong').count(),4);
  assert.equal(await page.locator(app==='admin'?'.ms-kpi strong':'.os-kpi strong').filter({hasText:'—'}).count(),0,'All main real-data metrics must be available');
  await page.screenshot({path:`${output}/${app}-production.png`});
  await page.getByRole('button',{name:'退出全屏',exact:true}).click();
  if(app==='erp'){await page.getByRole('button',{name:'近 30 日',exact:true}).click();await page.waitForFunction(()=>document.querySelectorAll('.os-details tbody tr').length===30);}
  else {await page.getByRole('button',{name:'成交金额',exact:true}).click();await page.getByText('成交金额 · 未换汇合计',{exact:true}).waitFor();}
  await page.getByRole('button',{name:'◉ 自动刷新',exact:true}).click();
  await page.getByRole('button',{name:'↻ 立即刷新',exact:true}).click();await page.getByText('数据已同步',{exact:false}).waitFor({timeout:45000});
  assert.deepEqual(errors,[]);assert.deepEqual(failures,[]);
  checks.push({app,url:`https://${app}.metaflowing.com/${app}/screen`,realApi:true,fullscreen:true,refresh:true,metricOrPeriodSwitch:true,pageErrors:errors,apiFailures:failures});
  await Promise.all(pending);await context.close();
 }
 fs.writeFileSync(`${output}/browser-production.json`,JSON.stringify({passed:true,checks},null,2));
 console.log('PASS: both production screens, actual APIs, main metrics, fullscreen, refresh and trend controls; no page/API errors.');
} finally {
 await Promise.allSettled(pending);
 fs.writeFileSync(input+'.revoke',JSON.stringify(tokens),{mode:0o600});
 await browser.close();
}
