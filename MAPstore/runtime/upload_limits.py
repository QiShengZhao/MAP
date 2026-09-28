"""Bound multipart delivery uploads without raising limits on unrelated APIs."""
import re
from MAPstore.core.config import settings
from starlette.responses import JSONResponse


class DeliveryBodyLimitMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        delivery = re.fullmatch(r'/v1/erp/products/[^/]+/(delivery-file|compliance-files)', scope.get('path', ''))
        limit = 10 * 1024 * 1024 + 65536 if delivery else settings.MAX_BODY_BYTES
        headers = dict(scope.get('headers', []))
        try:
            length = int(headers.get(b'content-length', b'0'))
        except ValueError:
            return await JSONResponse({'detail':'invalid content length'},400)(scope,receive,send)
        if length < 0 or length > limit:
            return await JSONResponse({'detail':'payload too large'},413)(scope,receive,send)
        seen = 0
        async def bounded_receive():
            nonlocal seen
            message = await receive()
            seen += len(message.get('body', b''))
            if seen > limit:
                from starlette.exceptions import HTTPException
                raise HTTPException(413, 'payload too large')
            return message
        await self.app(scope, bounded_receive, send)
