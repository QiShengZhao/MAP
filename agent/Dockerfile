# Agent 微服务独立镜像。
#
# 架构（迁移后）：
#   - map_platform/  共享平台内核（config/db/redis/storage/nacos/tracing）
#   - agent/         Agent 实现（runtime · engine · execution · control_plane ·
#                    llm_runtime · platform_services · data · scheduling · packs ·
#                    intelligence）
#   - backend/app/   仅保留 domain ORM 模型 + infra 治理仓库（待后续迁移）
#   - MAPstore/      Commerce Pack（assembly.py 引用，独立部署时可裁剪）
#
# PYTHONPATH=/srv/backend:/srv 使得 app.* / map_platform.* / agent.* 均可导入。
FROM python:3.12-slim

WORKDIR /srv
COPY backend/requirements.txt backend/requirements.txt
COPY agent/requirements.txt agent/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt -r agent/requirements.txt

COPY map_platform map_platform
COPY backend/app backend/app
COPY backend/alembic backend/alembic
COPY backend/alembic.ini backend/alembic.ini
COPY agent agent
COPY MAPstore/__init__.py MAPstore/__init__.py
COPY MAPstore/packs MAPstore/packs

ENV PYTHONPATH=/srv/backend:/srv
ENV PYTHONUNBUFFERED=1

WORKDIR /srv/backend
EXPOSE 8000
CMD ["uvicorn", "agent.main:app", "--host", "0.0.0.0", "--port", "8000"]
