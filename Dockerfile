# syntax=docker/dockerfile:1
# Multi-stage: build the React app, then a slim Python image that serves both
# the API (/api/*) and the built frontend. Works on amd64 and arm64.

FROM node:22-alpine AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=5001 \
    FRONTEND_BUILD_DIR=/app/frontend/build
WORKDIR /app/backend
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./
COPY --from=frontend /app/frontend/build /app/frontend/build
RUN useradd --create-home --uid 10001 chatify && rm -rf .venv tests .env
USER chatify
EXPOSE 5001
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:5001/api/health').status==200 else 1)"
CMD ["gunicorn", "-c", "gunicorn.conf.py", "app:app"]
