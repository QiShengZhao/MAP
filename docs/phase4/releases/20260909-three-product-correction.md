# 自营三件选品纠正

## 最新：多 SKU 功能测试

用户追加“补充多个 SKU，便于真实测试”。保留原三个 SKU，新增九个，总计 12 个；不再将五个颜色或档位拼作一个可选值。整套明确为“综合五档 / 五色混装”，单条各有独立档位和颜色。不同尺寸与单条 SKU 使用系列示意图，详情说明明确单条包装只包含所选一条。

| SKU | 规格 | USD | 测试库存 |
|---|---|---:|---:|
| MAP-TUMBLER-20OZ | 鼠尾草绿，20 oz / 591 mL | 24.99 | 12 |
| MAP-TUMBLER-30OZ | 鼠尾草绿，30 oz / 887 mL | 29.99 | 20 |
| MAP-TUMBLER-40OZ | 鼠尾草绿，40 oz / 1183 mL | 34.99 | 8 |
| MAP-WEIGHTED-VEST-6LB | 黑色，均码可调，6 lb | 39.99 | 15 |
| MAP-WEIGHTED-VEST-STD | 黑色，均码可调，10 lb | 49.99 | 20 |
| MAP-WEIGHTED-VEST-20LB | 黑色，均码可调，20 lb | 69.99 | 6 |
| MAP-RESISTANCE-BANDS-5PC | 五条整套 + 袋，综合五档，五色混装 | 19.99 | 20 |
| MAP-BAND-L | 单条 + 袋，轻，黄色 | 5.99 | 25 |
| MAP-BAND-ML | 单条 + 袋，中轻，红色 | 6.99 | 18 |
| MAP-BAND-M | 单条 + 袋，中，绿色 | 7.99 | 10 |
| MAP-BAND-MH | 单条 + 袋，中重，蓝色，低库存 | 8.99 | 3 |
| MAP-BAND-H | 单条 + 袋，重，黑色，缺货测试 | 9.99 | 0 |

录入脚本 /tmp/add-test-sku-matrix.py 在新增前按现有 SKU 查重；前端验收脚本 /tmp/verify-test-sku-matrix.cjs 使用生产接口与独立浏览器，检查每个组合的精确 SKU、售价和加购结果。测试购物车仅存在独立浏览器，不创建订单或支付。

验收结果：12/12 SKU 实际点击切换并核对价格通过，11/11 有货 SKU 在购物车中找到对应 variant ID；黑色重阻力 SKU 为 0 库存，加购入口被阻止。各商品详情截图保存于 /tmp/map-insulated-straw-tumbler-multiple-skus.png、/tmp/map-weighted-vest-training-multiple-skus.png、/tmp/map-resistance-loop-bands-multiple-skus.png。

## 当前状态：用户明确授权测试用途后重新上架

用户澄清“就为了测试”，授权补齐测试规格；三件已有 SPU 已重新上架，标题标注【测试】/[TEST]，说明注明 AI 图片和测试数据。每件通过独立幂等库存键增加 20 件测试库存，SKU 安全库存为 5。以下原纠正记录为历史状态。

| 商品 | 当前测试规格 | 售价 USD | 测试库存 |
|---|---|---|---|
| 保温杯 | 30 oz / 887 mL；鼠尾草绿 | 29.99 | 20 |
| 负重背心 | 10 lb / 4.54 kg；黑色；均码可调节 | 49.99 | 20 |
| 阻力带 | 5 条装 + 收纳袋；轻/中轻/中/中重/重；黑红黄蓝绿 | 19.99 | 20 |

阻力带原 SKU 在续作检查时已不存在，因此在同一 SPU 下补回 MAP-RESISTANCE-BANDS-5PC，新 SKU ID 为 110525e1-720b-49ee-b76c-e329b9f1cf91。其他 SKU 标识保持不变。所有测试规格与图片用于功能演示，不代表真实货源参数。

用户要求上架北美热门商品，但本次操作未取得真实货源资料即写入生产，属于错误操作，不能作为成功上架交付。

## 修正范围

仅下列三个本次新建商品及其单个 SKU：

| 商品 | Product ID | SKU |
|---|---|---|
| 保温杯 | 996ececc-25c3-4832-9bf9-a53211eb1d0d | MAP-TUMBLER-30OZ |
| 负重背心 | 999e8ad7-c711-4531-b76e-1b311e195791 | MAP-WEIGHTED-VEST-STD |
| 阻力带 | 97ceb756-bcff-4e80-b31a-b060098aeb1c | MAP-RESISTANCE-BANDS-5PC |

商品 active=false、SKU active=false。通过 variant-schema 的预期值检查，将 Edition=Standard 改为规格=待货源确认，并保留 SKU 标识。三件统一的 900g 无依据重量改为未录入值 0；通过 stock/adjust 的 inventory_delta 模式撤销 120、60、150 件无依据库存。执行前确认三个 SKU 无预留且已停用，幂等键为 revert-unverified-three-stock-20260909，读回三个库存均为 0。

原类别图片与商品不符且部分不存在。正确图片上传路径为 /internal/platform-admin/products/upload-image，不能多插入 product ID。ERP CSP 限制同源图片，因此主图和 SKU 图都使用 /v1/shop/images/{id}；ERP 与 Shop 的现有路由均可访问，不放宽 CSP。

| 商品 | 图片 ID |
|---|---|
| 保温杯 | 606ade2b-674e-437f-8af6-ba2c311d97d6 |
| 负重背心 | 6bc75fd7-23af-4d71-8742-523ad1710e1a |
| 阻力带 | 5252bb17-20d5-4381-8d49-7e862997d003 |

三张图由内置 image_gen 生成，提示内容分别为无品牌 30 oz 吸管保温杯、黑色可调节负重背心、五条阻力带与收纳袋的白底目录摄影。均为概念图，非实拍；描述已明确标识。旧售价仍仅保留在停用草稿中，尚未确认。商品名中的容量、套装数量等也属于未核实选品意向，不能用于销售。

## 验证与未完成项

生产接口读回三件 SKU 的停用、0 库存、待确认规格以及新图片路径。浏览器脚本 /tmp/verify-three-images.cjs 从 ERP 与 Shop 两个页面分别实际加载图片并检查 naturalWidth/naturalHeight，以及公开商品列表不含这三个 ID。未调整 ERP 表格 CSS，也未声称完成已登录 SKU 表格截图验收。

实际重新上架仍需要真实货源链接、可供货型号与规格、实物图、可用库存和销售条件。公开热销趋势不证明这三个无品牌 SKU 本身热销。
