FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir -r /app/requirements.txt \
    && python -m pip uninstall --yes setuptools pip \
    && mkdir -p /app/data \
    && chown -R 10001:10001 /app

COPY --chown=10001:10001 backend /app/backend

USER 10001:10001

CMD ["python", "-m", "backend.strategy.altcoin_monitor", "--interval-seconds", "300", "--max-symbols", "20", "--min-quote-volume", "5000000"]
