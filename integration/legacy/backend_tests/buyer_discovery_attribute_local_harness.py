"""Dedicated T09 real-service launcher target."""
from platform_category_mapping_local_harness import main


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
