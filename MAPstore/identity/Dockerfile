# Commerce identity runs from Commerce-owned source and its own schema history.
FROM python:3.12-slim
WORKDIR /srv
COPY MAPstore/identity/requirements.txt /tmp/identity-requirements.txt
RUN pip install --no-cache-dir -r /tmp/identity-requirements.txt
COPY MAPstore/__init__.py /srv/MAPstore/__init__.py
COPY MAPstore/core/__init__.py MAPstore/core/config.py MAPstore/core/redis_client.py MAPstore/core/mailer.py MAPstore/core/service_credentials.py /srv/MAPstore/core/
COPY MAPstore/identity /srv/MAPstore/identity
ENV PYTHONPATH=/srv PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["uvicorn", "MAPstore.identity.app:app", "--host", "0.0.0.0", "--port", "8000"]
