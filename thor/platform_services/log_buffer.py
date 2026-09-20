"""进程内环形日志缓冲：供平台运维「日志管理」读取最近日志。"""
from __future__ import annotations

import collections
import logging
import time
from typing import Any

_BUFFER: collections.deque[dict[str, Any]] = collections.deque(maxlen=1000)


class RingBufferHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            _BUFFER.append({
                "ts": record.created,
                "level": record.levelname,
                "logger": record.name,
                "message": self.format(record),
            })
        except Exception:
            pass


def install_log_buffer(level: int = logging.INFO) -> None:
    """挂载到 root logger（幂等：避免重复挂载）。"""
    root = logging.getLogger()
    if any(isinstance(h, RingBufferHandler) for h in root.handlers):
        return
    handler = RingBufferHandler()
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(handler)


def recent_logs(
    level: str | None = None,
    query: str = "",
    limit: int = 200,
) -> list[dict[str, Any]]:
    """按级别 / 文本过滤，返回最近的日志（新→旧）。"""
    wanted = (level or "").upper()
    needle = (query or "").lower()
    out: list[dict[str, Any]] = []
    for item in reversed(_BUFFER):
        if wanted and item["level"].upper() != wanted:
            continue
        if needle and needle not in item["message"].lower() and \
                needle not in item["logger"].lower():
            continue
        out.append(item)
        if len(out) >= limit:
            break
    return out
