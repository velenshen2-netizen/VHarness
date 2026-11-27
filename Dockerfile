# Multi-stage: build the web UI, then run the server (which serves the UI and spawns agent subprocesses).
FROM node:22-slim AS web
WORKDIR /web
COPY web/package*.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server/ server/
COPY plugins/ plugins/
COPY --from=web /web/dist web/dist
RUN useradd -m vh && mkdir -p data && chown -R vh /app
USER vh
ENV VH_HOST=0.0.0.0
EXPOSE 8000
CMD ["python", "-m", "server"]
