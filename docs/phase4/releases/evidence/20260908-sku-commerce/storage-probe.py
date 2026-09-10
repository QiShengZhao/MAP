import asyncio,base64,io,json
import httpx
from starlette.datastructures import UploadFile,Headers
from MAPstore.services.shop_erp.api import _put_image,ProductCreate
from app.infra.object_storage import object_storage
async def main():
    assert ProductCreate.model_fields['payment_provider'].default=='stripe'
    data=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aH1sAAAAASUVORK5CYII=')
    key,url=await _put_image(UploadFile(io.BytesIO(data),filename='release-check.png',headers=Headers({'content-type':'image/png'})))
    try:
        assert await object_storage.get(key)==data
        async with httpx.AsyncClient(timeout=20) as client:
            response=await client.get('https://shop.metaflowing.com'+url)
            assert response.status_code==200,(response.status_code,response.text[:100])
            assert response.content==data
        print(json.dumps({'actual_minio_upload':True,'public_image_readback':True,'bytes':len(data),'new_product_provider':'stripe'}))
    finally:
        await object_storage.delete(key)
        print('temporary image removed; no catalog row created')
asyncio.run(main())
