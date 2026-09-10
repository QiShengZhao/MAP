const fs=require('node:fs'),assert=require('node:assert/strict');
const path=require('node:path'),{createHash}=require('node:crypto');
const {chromium}=require(process.env.MAP_PLAYWRIGHT_MODULE);
const input=process.argv[2],output=process.argv[3];
const sessions=JSON.parse(fs.readFileSync(input,'utf8')),tokens=[sessions.erp.accessToken],pending=[];
(async()=>{
 const browser=await chromium.launch({headless:true,channel:'chrome'});
 const context=await browser.newContext({viewport:{width:1600,height:1100}});
 await context.addInitScript(s=>localStorage.setItem('map.erp.session',JSON.stringify(s)),sessions.erp);
 const writes=[],blockedTelemetry=[];
 await context.route('**/v1/**',route=>{
  const req=route.request();
  if(new URL(req.url()).pathname==='/v1/erp/analytics/track'){blockedTelemetry.push('/v1/erp/analytics/track');return route.fulfill({contentType:'application/json',body:'{"ok":true}'});}
  if(!['GET','HEAD','OPTIONS'].includes(req.method())&&!req.url().endsWith('/v1/auth/erp-session')){writes.push(new URL(req.url()).pathname);return route.abort();}
  return route.continue();
 });
 const page=await context.newPage(),errors=[],failures=[];
 page.on('pageerror',e=>errors.push(e.message));
 page.on('response',r=>{
  if(r.url().includes('/v1/')&&r.status()>=400)failures.push({path:new URL(r.url()).pathname,status:r.status()});
  if(r.url().endsWith('/v1/auth/erp-session')&&r.ok())pending.push(r.json().then(x=>{if(x.access_token)tokens.push(x.access_token);if(x.refresh_token)tokens.push(x.refresh_token);}));
 });
 try{
  await page.goto('https://erp.metaflowing.com/erp/stock?tab=products',{waitUntil:'networkidle',timeout:60000});
  await page.getByRole('button',{name:'管理 SPU / SKU'}).first().waitFor({timeout:30000});
  const token=await page.evaluate(()=>JSON.parse(localStorage.getItem('map.erp.session')).accessToken);
  const get=async path=>{const r=await page.request.get('https://erp.metaflowing.com'+path,{headers:{Authorization:`Bearer ${token}`}});assert.equal(r.status(),200,path);return r.json();};
  const list=await get('/v1/erp/products?page_size=100');
  const staticRoot=path.resolve(__dirname,'../../../../MAPstore/static/erp'),assetChecks=[];
  for(const name of ['index.html',...fs.readdirSync(path.join(staticRoot,'assets')).map(n=>'assets/'+n)]){
   const url='https://erp.metaflowing.com/erp/'+(name==='index.html'?'stock?tab=products':name);
   const response=await page.request.get(url,{maxRetries:2});assert.equal(response.status(),200,name);
   const hash=data=>createHash('sha256').update(data).digest('hex');
   const actual=hash(await response.body());assert.equal(actual,hash(fs.readFileSync(path.join(staticRoot,name))),name);
   assetChecks.push({path:name,sha256:actual});
  }
  fs.writeFileSync(output+'/public-assets.json',JSON.stringify({passed:true,checks:assetChecks},null,2));
  const ids=['996ececc-25c3-4832-9bf9-a53211eb1d0d','999e8ad7-c711-4531-b76e-1b311e195791','97ceb756-bcff-4e80-b31a-b060098aeb1c'];
  const checks=[];
  for(const id of ids){
   const item=list.items.find(p=>p.id===id);assert(item);
   const d=await get(`/v1/erp/products/${id}`),active=d.variants.filter(v=>v.active);
   assert.equal(d.product.edit_version.length,64);
   assert.equal(item.in_stock_variant_count,active.filter(v=>v.stock>0).length);
   assert.equal(item.low_stock,active.some(v=>v.stock<=v.safety_stock));
   assert.equal(item.min_price_cents,Math.min(...active.map(v=>v.price_cents||d.product.price_cents)));
   assert.equal(item.max_price_cents,Math.max(...active.map(v=>v.price_cents||d.product.price_cents)));
   const s=await get(`/v1/erp/inventory/snapshot?product_id=${id}&variant_id=${active[0].id}`);
   assert.equal(s.qty-s.locked_qty,s.available);
   checks.push({id,skuCount:d.variants.length,inStock:item.in_stock_variant_count,lowStock:item.low_stock,priceRange:[item.min_price_cents,item.max_price_cents],snapshot:true});
  }
  await get('/v1/erp/suppliers?page_size=100');
  await page.screenshot({path:output+'/products.png'});
  const first=list.items[0],second=list.items[1];
  await page.getByRole('row').filter({hasText:first.name}).getByRole('checkbox').check();
  await page.getByPlaceholder('搜索商品名…').fill(second.name);
  await page.getByRole('row').filter({hasText:second.name}).waitFor();
  assert.equal(await page.getByText('已选 1 件',{exact:true}).count(),0);
  await page.getByPlaceholder('搜索商品名…').fill('');
  await page.getByRole('row').filter({hasText:first.name}).getByRole('button',{name:'管理 SPU / SKU'}).click();
  await page.getByRole('button',{name:/SKU 规格/}).click();
  await page.getByRole('table').waitFor();
  await page.waitForFunction(()=>Array.from(document.images).filter(i=>i.offsetWidth>0).every(i=>i.complete));
  assert(await page.evaluate(()=>Array.from(document.images).filter(i=>i.offsetWidth>0).every(i=>i.naturalWidth>0)),'Visible SKU images must load');
  await page.screenshot({path:output+'/skus.png'});
  await page.getByRole('button',{name:'销售与交付',exact:true}).click();
  const country=page.getByPlaceholder('US,DE,GB'),previous=await country.inputValue();
  await country.fill(previous==='US'?'US,CA':'US');
  let dialogs=0;page.on('dialog',async d=>{dialogs++;await d.dismiss();});
  await page.getByRole('button',{name:'返回商品列表',exact:true}).click();assert.equal(dialogs,1);
  await page.getByRole('button',{name:'取消修改',exact:true}).click();assert.equal(await country.inputValue(),previous);
  await page.screenshot({path:output+'/sale-rules.png'});
  await page.getByRole('tab',{name:'库存管理',exact:true}).click();
  await page.locator('select').filter({has:page.locator(`option[value="${first.id}"]`)}).selectOption(first.id);
  const detail=await get(`/v1/erp/products/${first.id}`);
  await page.getByLabel('SKU 规格',{exact:true}).selectOption(detail.variants[0].id);
  await page.getByText(/实存 \d+ · 占用 \d+ · 可用 \d+/).waitFor();
  assert(await page.locator('fieldset').first().evaluate(field=>{
   const box=field.getBoundingClientRect();return Array.from(field.querySelectorAll('input,select,button')).every(el=>el.getBoundingClientRect().right<=box.right+1);
  }),'Inventory controls must stay inside the form');
  await page.screenshot({path:output+'/inventory.png'});
  assert.deepEqual(errors,[]);assert.deepEqual(failures,[]);assert.deepEqual(writes,[]);
  fs.writeFileSync(output+'/production.json',JSON.stringify({passed:true,checks,filteredSelection:true,saleDraftGuard:true,inventorySelector:true,inventoryBounds:true,skuImagesLoaded:true,pageErrors:errors,apiFailures:failures,businessWrites:writes,blockedTelemetry},null,2));
  console.log('PASS: production product/SKU metrics, price ranges, stock snapshots, supplier API, batch selection and sale draft guard; zero business writes');
 }finally{await Promise.allSettled(pending);fs.writeFileSync(input+'.revoke',JSON.stringify(tokens),{mode:0o600});await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
