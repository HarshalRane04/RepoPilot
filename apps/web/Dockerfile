FROM node:26-alpine AS base
WORKDIR /app/apps/web
ENV NEXT_TELEMETRY_DISABLED=1
RUN chown node:node /app/apps/web
USER node

FROM base AS development
COPY --chown=node:node apps/web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY --chown=node:node apps/web ./
EXPOSE 3000
CMD ["npm", "run", "dev", "--", "--hostname", "0.0.0.0", "--webpack"]

FROM development AS builder
ENV REPOPILOT_STANDALONE=1
RUN npm run build

FROM base AS runner
ENV NODE_ENV=production HOSTNAME=0.0.0.0 PORT=3000
COPY --from=builder --chown=node:node /app/apps/web/.next/standalone ./
COPY --from=builder --chown=node:node /app/apps/web/.next/static ./.next/static
COPY --from=builder --chown=node:node /app/apps/web/public ./public
EXPOSE 3000
CMD ["node", "server.js"]
