FROM python:3.12-slim
WORKDIR /srv
RUN pip install --no-cache-dir fastapi==0.115.12 httpx==0.28.1 uvicorn==0.34.2
COPY MAPstore/__init__.py /srv/MAPstore/__init__.py
COPY MAPstore/gateway /srv/MAPstore/gateway
ENV PYTHONPATH=/srv PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["uvicorn", "MAPstore.gateway.app:app", "--host", "0.0.0.0", "--port", "8000"]
