"""Dedicated T11 launcher target for the isolated real-service Catalog mesh.

The shared platform mesh owns the service wiring; this named entry point keeps
T11 startup independent from the category-mapping acceptance command.
"""
from platform_category_mapping_local_harness import main


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
