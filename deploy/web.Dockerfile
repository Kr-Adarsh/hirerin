FROM node:24-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY frontend/package*.json ./
RUN npm ci
COPY frontend ./
ARG BACKEND_URL=http://api:8100
ARG WEB_BUILD_NODE_OPTIONS=--max-old-space-size=1536
ENV BACKEND_URL=$BACKEND_URL NODE_OPTIONS=$WEB_BUILD_NODE_OPTIONS
RUN npm run build

FROM node:24-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
COPY --from=build --chown=node:node /app/.next/standalone ./
USER node
EXPOSE 3000
CMD ["node", "server.js"]
