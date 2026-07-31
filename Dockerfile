FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BEACON_HOST=0.0.0.0 \
    BEACON_DB_PATH=/app/data/beacon.db \
    BEACON_DEBUG_DIR=/app/data/beacon-debug

WORKDIR /app

COPY pyproject.toml ./
COPY requirements/runtime.lock.txt ./requirements/runtime.lock.txt
COPY src ./src
RUN useradd --create-home --shell /usr/sbin/nologin beacon \
    && python -m pip install --no-cache-dir -r requirements/runtime.lock.txt \
    && python -m pip install --no-cache-dir --no-deps . \
    && mkdir -p /app/data \
    && chown beacon:beacon /app/data

USER beacon
EXPOSE 9099

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9099/healthz', timeout=2).read()"]

ENTRYPOINT ["python", "-m", "beacon"]
