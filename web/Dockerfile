# syntax=docker/dockerfile:1
# Targets: dev (hot reload) and prod (small standalone server, non-root).
# The image contains NO environment-specific values: Sentry DSN etc. are read at runtime,
# so the exact same image can run in staging and production.

FROM node:20-alpine AS base
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1

FROM base AS deps
# No wildcard on purpose: the build FAILS here if package-lock.json is missing.
COPY package.json package-lock.json ./
# `npm ci` installs exactly what the lock file says and errors if it disagrees with package.json.
RUN npm ci

FROM deps AS dev
COPY . .
ENV WATCHPACK_POLLING=true
EXPOSE 3000
CMD ["npm", "run", "dev"]

FROM deps AS builder
COPY . .
RUN npm run build

FROM base AS prod
ENV NODE_ENV=production \
    PORT=3000 \
    HOSTNAME=0.0.0.0
RUN addgroup -S -g 10001 app && adduser -S -u 10001 -G app app
COPY --from=builder --chown=app:app /app/.next/standalone ./
COPY --from=builder --chown=app:app /app/.next/static ./.next/static
COPY --from=builder --chown=app:app /app/public ./public
USER app
EXPOSE 3000
CMD ["node", "server.js"]
