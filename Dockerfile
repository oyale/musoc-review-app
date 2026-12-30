FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN groupadd --system --gid 10001 musoc \
    && useradd --system --uid 10001 --gid musoc --home-dir /app --shell /usr/sbin/nologin musoc

COPY server.py storage.py exchange.py ods.py validate_data.py schemas.json /app/
COPY static /app/static
COPY seed /app/seed

RUN mkdir -p /data && chown -R musoc:musoc /app /data

USER musoc

EXPOSE 8765
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; port = os.environ.get('PORT', '8765'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=3)"]

ENTRYPOINT ["python", "/app/server.py"]
CMD ["--host", "0.0.0.0", "--db", "/data/review.db", "--seed-dir", "/app/seed", "--pdf", "/app/seed/sources/programa-web-MUSOC2027.pdf"]
