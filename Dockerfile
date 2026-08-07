FROM python:3.12-slim
WORKDIR /srv
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY . .
# 静态资源指纹化：js/css 按内容哈希重命名并改写 HTML 引用，
# 绕过 CDN 按 URL 缓存导致的旧脚本滞留问题
RUN bash backend/scripts/fingerprint_static.sh
# backend/app 与根目录 agent 包都进入 sys.path
ENV PYTHONPATH=/srv/backend:/srv
ENV PYTHONUNBUFFERED=1
WORKDIR /srv/backend
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
