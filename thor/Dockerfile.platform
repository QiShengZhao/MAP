FROM python:3.12-slim
WORKDIR /srv
COPY thor/requirements-platform.txt thor/requirements-platform.txt
RUN pip install --no-cache-dir -r thor/requirements-platform.txt
COPY . .
# MAPstore 是电商代码与静态产物的 canonical 运行时树；显式保留该目录，
# 让镜像构建不依赖 thor/platform 或 services 下的兼容 symlink。
COPY MAPstore MAPstore
# thor 包（Platform API + Agent + 数据中台）进入 sys.path
ENV PYTHONPATH=/srv/thor:/srv
ENV PYTHONUNBUFFERED=1
# 静态资源指纹化：js/css 按内容哈希重命名并改写 HTML 引用，
# 绕过 CDN 按 URL 缓存导致的旧脚本滞留问题
RUN sed -i 's/\r$//' thor/scripts/fingerprint_static.sh && bash thor/scripts/fingerprint_static.sh
WORKDIR /srv
CMD ["uvicorn", "thor.platform.main:app", "--host", "0.0.0.0", "--port", "8000"]
