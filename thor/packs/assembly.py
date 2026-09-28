"""Thor's local tool registry; application tools arrive through connectors.

Commerce pack declarations remain available to historical simulators, but a
production Thor process never imports Commerce ERP execution code or opens an
ERP database session. Commerce exposes its live read tools via MCP; other
applications register their own connectors with the control plane.
"""
from __future__ import annotations

from thor.engine.contracts import DomainPack
from thor.engine.registry import Handler, ToolRegistry
from thor.packs.platform import tools as platform_tools


def _platform_handlers() -> dict[str, Handler]:
    from thor.runtime.tools import ToolRegistry as LegacyRegistry

    out: dict[str, Handler] = {}
    for legacy_name, unified_name in platform_tools.LEGACY_NAME_MAP.items():
        tool = LegacyRegistry._tools.get(legacy_name)  # noqa: SLF001
        if tool is not None:
            out[unified_name] = tool.handler
    return out


def build_unified_registry(*, bind_platform_handlers: bool = False,
                           bind_erp_handlers: bool = False,
                           extra_packs: tuple[DomainPack, ...] = ()) -> ToolRegistry:
    """Build the historical metadata registry without in-process ERP execution."""
    if bind_erp_handlers:
        raise ValueError(
            "ERP execution belongs to Commerce; register a scoped MCP connector")
    registry = ToolRegistry()
    registry.register_pack(
        platform_tools.build_pack(),
        _platform_handlers() if bind_platform_handlers else {})
    for pack in extra_packs:
        registry.register_pack(pack)
    return registry


def build_production_registry() -> ToolRegistry:
    """Seal only Thor-owned tools; app tools are discovered per application."""
    registry = ToolRegistry()
    registry.register_pack(platform_tools.build_pack(), _platform_handlers())
    return registry.seal()


def legacy_name_map(*, extra_aliases: dict[str, str] | None = None) -> dict[str, str]:
    """Historical aliases for replay, not a production execution registry."""
    base = dict(platform_tools.LEGACY_NAME_MAP)
    if extra_aliases:
        base.update(extra_aliases)
    return base
