"""Commerce backend package marker for isolated service images.

The standalone Order/ERP release image imports commerce models through
``MAPstore.backend.domain``.  Keep this marker in the image so that import
remains valid when the container only carries the ecommerce package tree.
"""

