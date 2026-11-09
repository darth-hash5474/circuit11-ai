FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AGENTSHELF_DATA_DIR=/data \
    AGENTSHELF_SECURE_COOKIES=1 \
    AGENTSHELF_ENABLE_LIVE_BILLING=0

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

CMD ["uvicorn", "web.main:app", "--host", "0.0.0.0", "--port", "8080"]
