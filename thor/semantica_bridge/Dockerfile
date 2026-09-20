# Semantica HTTP MCP bridge — wraps semantica's stdio MCP server over HTTP.
#
# Heavy image (~3 GB): semantica pulls torch, faiss, spaCy, transformers.
# Build context is the repo root so docker-compose can reference it.
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc g++ libgomp1 && \
    rm -rf /var/lib/apt/lists/*

# semantica provides the graph/NER/embedding stack; fastapi + uvicorn are
# not declared by semantica itself (its server.py imports them but as an
# optional extra), so install them explicitly.
RUN pip install --no-cache-dir \
    semantica==0.6.8 \
    "fastapi>=0.110" \
    "uvicorn[standard]>=0.29"

WORKDIR /app
COPY thor/semantica_bridge/app.py ./app.py
COPY thor/semantica_bridge/__init__.py ./__init__.py

# Disable progress bars — stdout is JSON-RPC, not a console.
ENV SEMANTICA_DISABLE_PROGRESS=1
ENV SEMANTICA_LOG_LEVEL=INFO

EXPOSE 8000

# Single worker: the bridge holds one in-process graph singleton; multiple
# workers would each load a separate copy and drift.
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
