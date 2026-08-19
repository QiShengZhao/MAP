# Agent 微服务独立镜像。Agent 实现只从 agent/ 进入镜像；平台鉴权、
# 数据模型与基础设施继续复用 backend/app，MAPstore 仅作为 canonical
# 业务依赖树提供给共享平台模块，不通过旧的 backend/app symlink 获取。
FROM python:3.12-slim

WORKDIR /srv
COPY backend/requirements.txt backend/requirements.txt
COPY agent/requirements.txt agent/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt -r agent/requirements.txt

COPY backend backend
COPY agent agent
COPY MAPstore MAPstore

ENV PYTHONPATH=/srv/backend:/srv
ENV PYTHONUNBUFFERED=1

WORKDIR /srv/backend
EXPOSE 8000
CMD ["uvicorn", "agent.main:app", "--host", "0.0.0.0", "--port", "8000"]
