// Isolated browser contract: all network requests are intercepted test fixtures.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {chromium} = require(process.env.MAP_PLAYWRIGHT_MODULE || 'playwright');
const root = path.resolve(__dirname,'../../static/erp');
const token = `e30.${Buffer.from(JSON.stringify({sub:'test-user',tid:'test-store',role:'owner',exp:Math.floor(Date.now()/1000)+3600})).toString('base64url')}.test`;
const tenant={id:'test-store',name:'测试商城',role:'owner',commerce_kind:'self_operated'};
const session={accessToken:token,refreshToken:'',tenantId:tenant.id,role:'owner',isPlatformAdmin:false,tenants:[tenant]};
const products=['A','B','C'].map((id,i)=>({id,name:`Fixture ${id}`,category_id:'cat',price_cents:1999,currency:'USD',stock:20,reserved_stock:0,safety_stock:5,default_safety_stock:5,active:true,image_url:'/image.png',variant_count:1,active_variant_count:1,in_stock_variant_count:1,variant_stock:20,low_stock:i===0,stock_source:'sku',storefront_ready:true,sale_policy:{kind:'physical',markets:['US']},certifications:[],edit_version:'version-1',option_names:['Size'],names:{zh:'旧名'},descriptions:{},description:'Fixture',weight_g:100}));
const variants=[{id:'sku-A',sku:'SKU-A-LONG-PRODUCT-RESISTANCE-BANDS-5PC',options:{Size:'单条装 + 收纳袋 / 中重 / 黑色 / 超长规格测试'},price_cents:1999,stock:20,safety_stock:5,reserved_stock:0,image_url:'/image.png',active:true,weight_g:100}];
(async()=>{
 const browser=await chromium.launch({headless:true,channel:'chrome'});
 const context=await browser.newContext({viewport:{width:1600,height:1000}});
 const requests=[], errors=[];
 await context.addInitScript(s=>localStorage.setItem('map.erp.session',JSON.stringify(s)),session);
 await context.route('**/*',async route=>{
  const req=route.request(),u=new URL(req.url()),p=u.pathname;
  const json=body=>route.fulfill({contentType:'application/json',body:JSON.stringify(body)});
  if(p==='/v1/auth/erp-session')return json({access_token:token,refresh_token:'',account_type:'self_operated',tenants:[tenant]});
  if(p==='/v1/erp/products'&&req.method()==='GET') {const items=products.filter(x=>!u.searchParams.get('keyword')||x.name.includes(u.searchParams.get('keyword')));return json({items,total:items.length,page:1});}
  if(p==='/v1/erp/products/A'&&req.method()==='GET')return json({product:products[0],variants,images:[],channels:[]});
  if(p==='/v1/erp/suppliers'){assert.equal(u.searchParams.get('page_size'),'100');return json({suppliers:[],total:0});}
  if(p==='/v1/erp/categories')return json({categories:[{id:'cat',name:'测试分类'}]});
  if(p==='/v1/erp/inventory/snapshot')return json({warehouse_id:'wh',qty:20,locked_qty:0,available:20});
  if(p==='/v1/erp/variants/sku-A/image'){assert.equal(u.searchParams.get('draft'),'true');requests.push('draft-image');return json({url:'/draft.png'});}
  if(p==='/v1/erp/products/A'&&req.method()==='PUT'){requests.push(req.postDataJSON());return json({ok:true});}
  if(p.startsWith('/v1/'))return json({items:[],total:0,warehouses:[],products:[],variants:[]});
  if(p==='/image.png'||p==='/draft.png')return route.fulfill({contentType:'image/png',body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aH1sAAAAASUVORK5CYII=','base64')});
  const file=p.startsWith('/erp/assets/')?path.join(root,p.slice('/erp/'.length)):path.join(root,'index.html');
  return route.fulfill({contentType:file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':'text/html',body:fs.readFileSync(file)});
 });
 try {
  const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
  await page.goto('https://erp.metaflowing.com/erp/stock?tab=products');
  await page.getByText('Fixture A',{exact:true}).waitFor();
  assert.equal(await page.getByRole('columnheader').count(),7);
  await page.getByRole('button',{name:'展开经营明细'}).click();
  assert.equal(await page.getByRole('columnheader').count(),15);
  await page.getByRole('button',{name:'收起经营明细'}).click();
  await page.getByRole('row').filter({hasText:'Fixture A'}).getByRole('checkbox').check();
  await page.getByText('已选 1 件',{exact:true}).waitFor();
  await page.getByPlaceholder('搜索商品名…').fill('Fixture B');
  await page.getByText('Fixture B',{exact:true}).waitFor();
  assert.equal(await page.getByText('已选 1 件',{exact:true}).count(),0);
  assert.equal(await page.getByRole('checkbox',{name:'选择当前页全部商品'}).isChecked(),false);
  await page.getByRole('button',{name:'重置',exact:true}).click();
  assert.equal(await page.getByRole('searchbox',{name:'搜索商品名'}).inputValue(),'');
  await page.getByText('Fixture A',{exact:true}).waitFor();
  await page.setViewportSize({width:1024,height:720});
  assert.ok(await page.getByRole('table').evaluate(table=>table.scrollWidth <= table.parentElement.clientWidth),'default columns must fit the desktop viewport');
  await page.getByRole('button',{name:'新建 SPU',exact:true}).click();
  await page.getByRole('dialog',{name:'新建商品'}).waitFor();
  await page.keyboard.press('Escape');
  await page.getByRole('dialog').waitFor({state:'detached'});
  assert.ok(await page.getByRole('button',{name:'新建 SPU',exact:true}).evaluate(el=>el===document.activeElement));
  await page.setViewportSize({width:1600,height:1000});
  await page.getByRole('row').filter({hasText:'Fixture A'}).getByRole('button',{name:'管理 SPU / SKU'}).click();
  await page.getByRole('button',{name:'销售与交付',exact:true}).click();
  await page.getByPlaceholder('US,DE,GB').fill('US,CA');
  let dialogs=0;page.on('dialog',async d=>{dialogs++;await d.dismiss();});
  await page.getByRole('button',{name:'返回商品列表',exact:true}).click();
  assert.equal(dialogs,1);assert(page.url().includes('product_id=A'));
  await page.getByRole('tab',{name:'商品与 SKU'}).focus();
  await page.keyboard.press('ArrowRight');
  assert.equal(dialogs,2);assert(page.url().includes('product_id=A'));
  await page.getByRole('button',{name:'取消修改',exact:true}).click();
  assert.equal(await page.getByPlaceholder('US,DE,GB').inputValue(),'US');
  await page.getByRole('button',{name:/SKU 规格/}).click();
  await page.getByRole('row').filter({hasText:'SKU-A'}).getByRole('button',{name:'编辑',exact:true}).click();
  const file=page.locator('label').filter({hasText:'上传规格图'}).locator('input[type=file]');
  await file.setInputFiles({name:'new.png',mimeType:'image/png',buffer:Buffer.from('test')});
  await page.getByText('图片已暂存，保存 SKU 后生效；取消不改变原图',{exact:true}).waitFor();
  await page.getByRole('button',{name:'取消',exact:true}).click();
  assert.deepEqual(requests,['draft-image']);
  await page.getByRole('tab',{name:'库存管理',exact:true}).click();
  await page.locator('select').filter({has:page.locator('option[value="A"]')}).selectOption('A');
  await page.getByLabel('SKU 规格',{exact:true}).selectOption('sku-A');
  const bounds=await page.locator('fieldset').first().evaluate(field=>{
    const box=field.getBoundingClientRect();return {right:box.right,controls:Array.from(field.querySelectorAll('input,select,button')).map(el=>({tag:el.tagName,right:el.getBoundingClientRect().right}))};
  });
  assert(bounds.controls.every(el=>el.right<=bounds.right+1),JSON.stringify(bounds));
  assert.deepEqual(errors,[]);
  console.log('PASS: filtered batch selection, supplier pagination, sale draft leave guard/cancel, staged SKU image cancel, no page errors');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
