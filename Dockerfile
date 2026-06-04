# ── Intelligence API image — deliberately light (no torch/opencv) ────────────
FROM python:3.11-slim AS api

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

COPY app/ ./app/
COPY scripts/ ./scripts/
COPY dashboard/ ./dashboard/
# Layouts + registry + POS + per-store seed events + identity maps (text only;
# no video/images/weights — those stay out of the image and out of git).
COPY data/stores.json data/store_1_layout.json data/store_2_layout.json ./data/
COPY data/pos_transactions.csv ./data/
COPY data/seed_events_store1.jsonl data/seed_events_store2.jsonl ./data/
COPY data/store_1_identity_map.jsonl data/store_2_identity_map.jsonl ./data/
COPY pyproject.toml ./

EXPOSE 8000

# Healthcheck doubles as the compose readiness gate for the loader service.
HEALTHCHECK --interval=5s --timeout=4s --start-period=20s --retries=10 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health').status==200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
