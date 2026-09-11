"""Compatibility re-export - implementation moved to agent.security.mailer."""
from agent.security.mailer import *  # noqa: F401, F403
from agent.security.mailer import (  # noqa: F401
    _remaining,
    _DeadlineSMTPMixin,
    _DeadlineSMTP,
    _DeadlineSMTPSSL,
    _build_msg,
    _send_sync,
)
