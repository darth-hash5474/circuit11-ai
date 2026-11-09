FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CORTEXMODS_DATA_DIR=/data \
    CORTEXMODS_SECURE_COOKIES=1 \
    CORTEXMODS_ENABLE_LIVE_BILLING=0

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --create-home app \
    && mkdir /data \
    && chown app:app /data

COPY --chown=app:app shelf ./shelf
COPY --chown=app:app web ./web

USER app
EXPOSE 8080

# --no-access-log: the app writes its own access log without query strings (they can carry tokens).
CMD ["uvicorn", "web.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--proxy-headers", "--forwarded-allow-ips", "*"]
