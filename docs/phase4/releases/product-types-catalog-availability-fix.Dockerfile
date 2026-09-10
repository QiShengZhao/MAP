# Build from the repository root, preserving the verified release image.
FROM sha256:843274c0fb8716e63a9219dc1fd069ad67bb4b28dc7da1caed6f3ae049e85836
COPY MAPstore/services/shop_catalog/api.py /srv/backend/MAPstore/services/shop_catalog/api.py
