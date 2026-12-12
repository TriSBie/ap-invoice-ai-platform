# Portal image: NestJS BFF + the built React app, served from one origin.
# Build context is apps/ (both projects):  docker build -f portal-bff/Dockerfile apps

FROM node:22-alpine AS web
WORKDIR /web
COPY hitl-react/package.json hitl-react/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY hitl-react/ ./
RUN npm run build

FROM node:22-alpine AS bff
WORKDIR /bff
COPY portal-bff/package.json portal-bff/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY portal-bff/ ./
RUN npm run build && npm prune --omit=dev

FROM node:22-alpine
ENV NODE_ENV=production \
    PORT=3000 \
    STATIC_DIR=/app/public
WORKDIR /app
COPY --from=bff --chown=node:node /bff/package.json ./
COPY --from=bff --chown=node:node /bff/node_modules ./node_modules
COPY --from=bff --chown=node:node /bff/dist ./dist
COPY --from=bff --chown=node:node /bff/config ./config
COPY --from=web --chown=node:node /web/dist ./public
USER node
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD wget -qO- http://127.0.0.1:3000/health > /dev/null || exit 1
CMD ["node", "dist/main.js"]
