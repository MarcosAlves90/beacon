FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BEACON_HOST=0.0.0.0 \
    BEACON_DB_PATH=/app/data/beacon.db \
    BEACON_DEBUG_DIR=/app/data/beacon-debug

WORKDIR /app

COPY pyproject.toml .
COPY src ./src
RUN useradd --create-home --shell /usr/sbin/nologin beacon \
    && pip install --no-cache-dir .

RUN mkdir -p /app/data && chown beacon:beacon /app/data

USER beacon
EXPOSE 9099

ENTRYPOINT ["python", "-m", "beacon"]
