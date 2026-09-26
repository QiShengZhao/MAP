"""Thor control-plane registration environment contract."""


def validate_agent_environment(service_env: str, agent_env: str) -> str:
    """Fail before serving runs if registration and execution environments diverge."""
    if agent_env not in {"sim", "prod"}:
        raise ValueError("THOR_AGENT_ENV must be 'sim' or 'prod'")
    if service_env == "production" and agent_env != "prod":
        raise ValueError("THOR_AGENT_ENV must be 'prod' when ENV=production")
    return agent_env
