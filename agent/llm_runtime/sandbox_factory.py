"""按配置选择沙箱后端。生产强制 k8s/docker（见 config 校验）。"""
from functools import lru_cache

from map_platform.config import settings
from agent.llm_runtime.sandbox_base import SandboxBackend


@lru_cache(maxsize=1)
def get_sandbox_backend() -> SandboxBackend | None:
    if settings.SANDBOX_BACKEND == "docker":
        from agent.llm_runtime.sandbox_docker import DockerSandboxBackend
        return DockerSandboxBackend()
    if settings.SANDBOX_BACKEND == "local":
        from agent.llm_runtime.sandbox_local import LocalSandboxBackend
        return LocalSandboxBackend()
    return None
