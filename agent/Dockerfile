# Agent 微服务独立镜像（彻底分割后）。
#
# 架构：
#   - map_platform/  共享平台内核（config/db/redis/storage/nacos/tracing）
#   - agent/         Agent 完整实现（domain · governance · security · risk ·
#                    api · runtime · engine · execution · control_plane ·
#                    llm_runtime · platform_services · data · scheduling ·
#                    packs · intelligence）
#
# Agent 通过控制面（application_id → bindings → connectors）与 X 应用建立
# 联系，不直接导入电商客户端或 MAPstore packs。电商客户端为条件导入
# （try/except），独立运行时自动降级。
#
# PYTHONPATH=/srv 使得 map_platform.* / agent.* 均可导入。
# 不包含 backend/app/、MAPstore/、backend/alembic/ — Agent 独立运行不需要。
FROM python:3.12-slim

WORKDIR /srv
COPY backend/requirements.txt backend/requirements.txt
COPY agent/requirements.txt agent/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt -r agent/requirements.txt

COPY map_platform map_platform
COPY agent agent

ENV PYTHONPATH=/srv
ENV PYTHONUNBUFFERED=1

WORKDIR /srv
EXPOSE 8000
CMD ["uvicorn", "agent.main:app", "--host", "0.0.0.0", "--port", "8000"]
