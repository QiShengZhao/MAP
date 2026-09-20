"""Contract-only connector packs for Agent integrations (3J7).

Packs contain manifests, capabilities, connector metadata and data-source
allowlists only.  They do not import execution engines, open connections, or
resolve secrets.  Runtime invocation remains the responsibility of the
control-plane runtime and its injected ports.
"""

from .loader import (
    CapabilityRoute,
    ConnectorPack,
    PackLoadError,
    available_pack_ids,
    load_pack,
)

__all__ = [
    "CapabilityRoute",
    "ConnectorPack",
    "PackLoadError",
    "available_pack_ids",
    "load_pack",
]
