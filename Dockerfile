# syntax=docker/dockerfile:1.7
# Production image for Cloud Run. Built and pushed by .github/workflows/deploy.yml.
FROM python:3.14-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PORT=8080

# poppler-utils: pdftocairo (vector figure import)
# potrace, librsvg2-bin: vector upscaling in upscaler.py
RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils potrace librsvg2-bin \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# CPU-only torch wheels (pulled in by docling-ibm-models and upscaler.py) avoid
# several GB of CUDA libraries.
COPY requirements.txt .
RUN pip install --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.txt

# Chromium and its system libraries for Playwright (PDF rendering, auto-fit measurement).
RUN playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

COPY . .

RUN useradd --system --uid 10001 --home-dir /app app \
    && mkdir -p /app/sources /app/cache \
    && chown -R app /app/sources /app/cache
USER app

EXPOSE 8080
# Cloud Run terminates TLS; trust its X-Forwarded-* headers so the app sees https.
CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port ${PORT} --log-level ${LOG_LEVEL:-info} --proxy-headers --forwarded-allow-ips='*' --timeout-graceful-shutdown 10"]
