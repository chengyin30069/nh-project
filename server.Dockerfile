FROM node:22.22.0-alpine3.23 AS frontend-build

WORKDIR /app/frontend
RUN npm install --global pnpm@10.30.3
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend ./
RUN pnpm check && pnpm build

FROM alpine:3.23

RUN apk add --no-cache \
    aria2 \
    bash \
    ca-certificates \
    procps \
    py3-yaml \
    python3 \
    wget

WORKDIR /app

COPY server ./server
COPY --from=frontend-build /app/frontend/dist ./frontend/dist
COPY logo.png ./logo.png
COPY nh2_requireCfToken.sh ./nh2_requireCfToken.sh
RUN chmod 755 /app/nh2_requireCfToken.sh

EXPOSE 8765 8766

ENTRYPOINT ["python3", "/app/server/nh_server.py"]
CMD ["--config", "/app/config.yaml"]
