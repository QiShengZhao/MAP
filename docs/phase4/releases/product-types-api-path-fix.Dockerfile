# Build with the repository root as context. The base is the verified API image
# from the b475af37 product-type release; only its package layout is corrected.
FROM sha256:666abe93d39f85cbe9767cc73b2eef2ad3f134ecc15ec9515411813b2ad67c56
COPY MAPstore/runtime/upload_limits.py /srv/MAPstore/runtime/upload_limits.py
