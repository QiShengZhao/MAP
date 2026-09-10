FROM python:3.12-slim
WORKDIR /srv
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY . .
# MAPstore 是电商代码与静态产物的 canonical 运行时树；显式保留该目录，
# 让镜像构建不依赖 backend/app 或 services 下的兼容 symlink。
COPY MAPstore MAPstore
# backend/app 与根目录 agent 包都进入 sys.path（指纹脚本依赖 PYTHONPATH）
ENV PYTHONPATH=/srv/backend:/srv
ENV PYTHONUNBUFFERED=1
# 静态资源指纹化：js/css 按内容哈希重命名并改写 HTML 引用，
# 绕过 CDN 按 URL 缓存导致的旧脚本滞留问题
RUN sed -i 's/\r$//' backend/scripts/fingerprint_static.sh && bash backend/scripts/fingerprint_static.sh
WORKDIR /srv/backend
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
