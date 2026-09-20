# Thor Agent 微服务独立镜像（彻底分割后）。
#
# 架构：
#   - thor_platform/  共享平台内核（config/db/redis/storage/nacos/tracing）
#   - thor/           Agent 完整实现（domain · governance · security · risk ·
#                    api · runtime · engine · execution · control_plane ·
#                    llm_runtime · platform_services · data · scheduling ·
#                    packs · intelligence）
#
# Thor Agent 通过控制面（application_id → bindings → connectors）与 X 应用建立
# 联系，不直接导入电商客户端或 MAPstore packs。电商客户端为条件导入
# （try/except），独立运行时自动降级。
#
# PYTHONPATH=/srv 使得 thor_platform.* / thor.* 均可导入。
FROM python:3.12-slim

WORKDIR /srv
COPY thor/requirements-platform.txt thor/requirements-platform.txt
COPY thor/requirements.txt thor/requirements.txt
RUN pip install --no-cache-dir -r thor/requirements-platform.txt -r thor/requirements.txt

COPY thor_platform thor_platform
COPY thor thor

ENV PYTHONPATH=/srv
ENV PYTHONUNBUFFERED=1

WORKDIR /srv
EXPOSE 8000
CMD ["uvicorn", "thor.main:app", "--host", "0.0.0.0", "--port", "8000"]
