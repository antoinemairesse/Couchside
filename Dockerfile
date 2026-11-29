# Couchside: the web app (built here) served by the API, in one image.
FROM node:22-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund --loglevel=error
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    COUCHSIDE_DATA_DIR=/data COUCHSIDE_WEB_DIR=/app/web \
    FORWARDED_ALLOW_IPS=*
WORKDIR /app
COPY api/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY api/couchside ./couchside
COPY --from=web /web/dist ./web
RUN mkdir -p /data && chown 1000:1000 /data
USER 1000:1000
VOLUME /data
EXPOSE 8484
HEALTHCHECK --interval=60s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8484/api/health', timeout=3)"
CMD ["uvicorn", "couchside.main:app", "--host", "0.0.0.0", "--port", "8484", "--proxy-headers"]
