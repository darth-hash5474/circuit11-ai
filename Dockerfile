FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --create-home app \
    && mkdir /data \
    && chown app:app /data

COPY --chown=app:app receptionist ./receptionist

USER app
EXPOSE 8080

# --no-access-log: the sign-in link carries a token in its query string.
CMD ["uvicorn", "receptionist.app:make_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--proxy-headers", "--forwarded-allow-ips", "*"]
